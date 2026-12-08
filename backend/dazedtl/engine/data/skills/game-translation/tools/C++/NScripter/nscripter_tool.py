#!/usr/bin/env python3
"""NScripter / ONScripter toolkit: .sar/.nsa archive reader/writer, nscript.dat XOR codec, and 0.txt script patcher.

Subcommands:
  decode-dat  XOR-0x84 decode ``nscript.dat`` to readable script text (default cp932).
  encode-dat  XOR-0x84 encode script text back into ``nscript.dat``.
  unpack      Unpack a ``.sar`` or stored ``.nsa`` archive.
  pack-sar    Pack a directory into a ``.sar`` archive.
  pack-nsa    Pack a directory into an uncompressed ``.nsa`` archive.
  extract     Extract dialogue lines and ``select`` menu choices from ``0.txt`` / ``*.txt`` scripts.
  patch       Apply JSON translations back into NScripter script text files.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import struct
import sys
from pathlib import Path
from typing import Any

JP_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]")

_RE_SELECT = re.compile(r"""^(\s*select\s+)(.+)$""", re.IGNORECASE)
_RE_SELECT_PAIR = re.compile(r'"([^"]*)"(\s*,\s*\*[\w@]+)')


def _ensure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "buffer") and getattr(sys.stdout, "encoding", "").lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "buffer") and getattr(sys.stderr, "encoding", "").lower() != "utf-8":
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


def _atomic_write_bytes(dst: Path, payload: bytes) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(payload)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# nscript.dat XOR-0x84 codec & .sar / .nsa archives
# ---------------------------------------------------------------------------


def xor_nscript_dat(blob: bytes) -> bytes:
    """Apply symmetric XOR ``0x84`` used by NScripter ``nscript.dat``."""
    return bytes(b ^ 0x84 for b in blob)


def read_sar_bytes(blob: bytes, *, encoding: str = "cp932") -> dict[str, bytes]:
    if len(blob) < 8:
        raise ValueError("SAR archive too small.")
    count, data_off = struct.unpack_from(">II", blob, 0)
    pos = 8
    entries: list[tuple[str, int, int]] = []
    for _ in range(count):
        nul = blob.find(b"\x00", pos)
        if nul < 0 or nul + 9 > len(blob):
            raise ValueError("Truncated SAR directory entry.")
        name = blob[pos:nul].decode(encoding, errors="replace").replace("\\", "/")
        rel_off, size = struct.unpack_from(">II", blob, nul + 1)
        pos = nul + 9
        entries.append((name, data_off + rel_off, size))
    return {name: blob[off : off + size] for name, off, size in entries}


def pack_sar_bytes(files: dict[str, bytes], *, encoding: str = "cp932") -> bytes:
    ordered = sorted((k.replace("\\", "/").strip("/"), v) for k, v in files.items() if k.strip("/"))
    names_enc = [rel.replace("/", "\\").encode(encoding, errors="replace") + b"\x00" for rel, _ in ordered]
    dir_size = sum(len(nb) + 8 for nb in names_enc)
    data_off = 8 + dir_size

    out = bytearray(struct.pack(">II", len(ordered), data_off))
    rel_off = 0
    for nb, (_, payload) in zip(names_enc, ordered, strict=True):
        out.extend(nb)
        out.extend(struct.pack(">II", rel_off, len(payload)))
        rel_off += len(payload)
    for _, payload in ordered:
        out.extend(payload)
    return bytes(out)


def read_nsa_bytes(blob: bytes, *, encoding: str = "cp932") -> dict[str, bytes]:
    """Read stored (compression mode 0) entries from an ``.nsa`` archive."""
    if len(blob) < 6:
        raise ValueError("NSA archive too small.")
    count, data_off = struct.unpack_from(">HI", blob, 0)
    pos = 6
    entries: list[tuple[str, int, int, int, int]] = []
    for _ in range(count):
        nul = blob.find(b"\x00", pos)
        if nul < 0 or nul + 14 > len(blob):
            raise ValueError("Truncated NSA directory entry.")
        name = blob[pos:nul].decode(encoding, errors="replace").replace("\\", "/")
        comp_flag, rel_off, comp_size, orig_size = struct.unpack_from(">BIII", blob, nul + 1)
        pos = nul + 14
        entries.append((name, comp_flag, data_off + rel_off, comp_size, orig_size))

    out: dict[str, bytes] = {}
    for name, comp_flag, off, comp_size, _orig_size in entries:
        if comp_flag != 0:
            raise ValueError(
                f"NSA entry {name!r} uses compression flag {comp_flag} (SPB/LZSS/NBZ); "
                "extract with external `nsadec` before repacking stored entries."
            )
        out[name] = blob[off : off + comp_size]
    return out


def pack_nsa_bytes(files: dict[str, bytes], *, encoding: str = "cp932") -> bytes:
    ordered = sorted((k.replace("\\", "/").strip("/"), v) for k, v in files.items() if k.strip("/"))
    names_enc = [rel.replace("/", "\\").encode(encoding, errors="replace") + b"\x00" for rel, _ in ordered]
    dir_size = sum(len(nb) + 13 for nb in names_enc)
    data_off = 6 + dir_size

    out = bytearray(struct.pack(">HI", len(ordered), data_off))
    rel_off = 0
    for nb, (_, payload) in zip(names_enc, ordered, strict=True):
        out.extend(nb)
        out.extend(struct.pack(">BIII", 0, rel_off, len(payload), len(payload)))
        rel_off += len(payload)
    for _, payload in ordered:
        out.extend(payload)
    return bytes(out)


# ---------------------------------------------------------------------------
# Script (0.txt / *.txt) dialogue + select menu extraction & patching
# ---------------------------------------------------------------------------


def _is_script_command_only(stripped: str) -> bool:
    if stripped.startswith((";", "*", "~", ":")):
        return True
    if not JP_RE.search(stripped):
        return True
    return False


def extract_nscript_text(text: str, rel_file: str, *, jp_only: bool = True) -> list[dict[str, Any]]:
    """Extract dialogue lines and ``select`` menu choices from NScripter scripts."""
    units: list[dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        if not stripped or stripped.startswith((";", "*")):
            continue

        m_sel = _RE_SELECT.match(line)
        if m_sel:
            for c_idx, m_pair in enumerate(_RE_SELECT_PAIR.finditer(m_sel.group(2))):
                choice = m_pair.group(1)
                if not jp_only or JP_RE.search(choice):
                    units.append(
                        {
                            "id": f"{rel_file}:L{line_no}:select:{c_idx}",
                            "file": rel_file,
                            "line": line_no,
                            "choice_index": c_idx,
                            "kind": "select",
                            "text": choice,
                        }
                    )
            continue

        # Ordinary script lines carrying Japanese text outside ASCII command lines
        if jp_only and _is_script_command_only(stripped):
            continue
        # Skip alias/command definitions where JP appears after quotes only when command starts lowercase ASCII without backtick
        if re.match(r"^[a-z_][a-z0-9_]*\s+", stripped) and not stripped.startswith(("`", "text", "mov ")):
            continue
        if not jp_only or JP_RE.search(stripped):
            units.append(
                {
                    "id": f"{rel_file}:L{line_no}:line",
                    "file": rel_file,
                    "line": line_no,
                    "kind": "line",
                    "text": stripped,
                }
            )
    return units


def apply_nscript_translations(text: str, rel_file: str, translations: dict[str, str]) -> tuple[str, int]:
    """Patch translations keyed by ``extract_nscript_text`` IDs back into script text."""
    has_crlf = "\r\n" in text
    lines = text.splitlines()
    replaced = 0

    by_line: dict[int, list[tuple[str, int | None, str]]] = {}
    prefix = f"{rel_file}:L"
    for uid, en in translations.items():
        if not uid.startswith(prefix):
            continue
        parts = uid[len(prefix) :].split(":")
        try:
            line_no = int(parts[0])
        except ValueError:
            continue
        kind = parts[1]
        sub_idx = int(parts[2]) if kind == "select" and len(parts) > 2 else None
        by_line.setdefault(line_no, []).append((kind, sub_idx, en))

    for line_no, patches in by_line.items():
        idx = line_no - 1
        if idx < 0 or idx >= len(lines):
            continue
        line = lines[idx]
        for kind, sub_idx, en in patches:
            if kind == "line":
                indent = line[: len(line) - len(line.lstrip())]
                line = f"{indent}{en}"
                replaced += 1
            elif kind == "select" and sub_idx is not None:
                m_sel = _RE_SELECT.match(line)
                if m_sel:
                    matches = list(_RE_SELECT_PAIR.finditer(m_sel.group(2)))
                    if 0 <= sub_idx < len(matches):
                        m_pair = matches[sub_idx]
                        off = m_sel.start(2)
                        s_start, s_end = off + m_pair.start(1), off + m_pair.end(1)
                        line = line[:s_start] + en + line[s_end:]
                        replaced += 1
        lines[idx] = line

    eol = "\r\n" if has_crlf else "\n"
    trailing = eol if text.endswith(("\n", "\r")) else ""
    return eol.join(lines) + trailing, replaced


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _load_translations(path: Path) -> dict[str, str]:
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    if isinstance(raw, list):
        return {str(item["id"]): str(item["text"]) for item in raw if "id" in item and "text" in item}
    raise ValueError("Translations JSON must be an object or a list of {id, text}.")


def _cmd_decode_dat(args: argparse.Namespace) -> int:
    raw = xor_nscript_dat(Path(args.dat_file).read_bytes())
    text = raw.decode(args.encoding, errors="replace")
    _atomic_write_bytes(Path(args.output), text.encode("utf-8"))
    print(f"Decoded {args.dat_file} -> {args.output}")
    return 0


def _cmd_encode_dat(args: argparse.Namespace) -> int:
    text = Path(args.txt_file).read_text(encoding="utf-8-sig")
    raw = text.encode(args.encoding, errors="replace")
    _atomic_write_bytes(Path(args.output), xor_nscript_dat(raw))
    print(f"Encoded {args.txt_file} -> {args.output}")
    return 0


def _cmd_unpack(args: argparse.Namespace) -> int:
    arc = Path(args.archive)
    blob = arc.read_bytes()
    entries = read_sar_bytes(blob) if arc.suffix.lower() == ".sar" else read_nsa_bytes(blob)
    root = Path(args.output).resolve()
    root.mkdir(parents=True, exist_ok=True)
    for rel, payload in entries.items():
        dst = (root / rel.lstrip("/")).resolve()
        if dst != root and root not in dst.parents:
            raise ValueError(f"Refusing path outside output directory: {rel}")
        _atomic_write_bytes(dst, payload)
    print(f"Extracted {len(entries)} entries -> {root}")
    return 0


def _cmd_pack_sar(args: argparse.Namespace) -> int:
    src = Path(args.input_dir).resolve()
    files = {p.relative_to(src).as_posix(): p.read_bytes() for p in src.rglob("*") if p.is_file()}
    _atomic_write_bytes(Path(args.output), pack_sar_bytes(files))
    print(f"Packed {len(files)} entries into {args.output}")
    return 0


def _cmd_pack_nsa(args: argparse.Namespace) -> int:
    src = Path(args.input_dir).resolve()
    files = {p.relative_to(src).as_posix(): p.read_bytes() for p in src.rglob("*") if p.is_file()}
    _atomic_write_bytes(Path(args.output), pack_nsa_bytes(files))
    print(f"Packed {len(files)} stored entries into {args.output}")
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    root = Path(args.script).resolve()
    files = [root] if root.is_file() else sorted(root.rglob("*.txt"))
    base = root.parent if root.is_file() else root
    units: list[dict[str, Any]] = []
    for path in files:
        rel = path.relative_to(base).as_posix()
        units.extend(
            extract_nscript_text(
                path.read_bytes().decode(args.encoding, errors="replace"),
                rel,
                jp_only=not args.all_strings,
            )
        )
    _atomic_write_bytes(Path(args.output), (json.dumps(units, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    print(f"Extracted {len(units)} NScripter units to {args.output}")
    return 0


def _cmd_patch(args: argparse.Namespace) -> int:
    root = Path(args.script).resolve()
    files = [root] if root.is_file() else sorted(root.rglob("*.txt"))
    base = root.parent if root.is_file() else root
    translations = _load_translations(Path(args.translations))
    total = 0
    for path in files:
        rel = path.relative_to(base).as_posix()
        orig = path.read_bytes().decode(args.encoding, errors="replace")
        patched, cnt = apply_nscript_translations(orig, rel, translations)
        if cnt:
            _atomic_write_bytes(path, patched.encode(args.output_encoding, errors="replace"))
            total += cnt
    print(f"Applied {total} NScripter replacements under {root}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="NScripter / ONScripter translation toolkit.")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("decode-dat")
    sp.add_argument("dat_file")
    sp.add_argument("output")
    sp.add_argument("--encoding", default="cp932")
    sp.set_defaults(func=_cmd_decode_dat)

    sp = sub.add_parser("encode-dat")
    sp.add_argument("txt_file")
    sp.add_argument("output")
    sp.add_argument("--encoding", default="cp932")
    sp.set_defaults(func=_cmd_encode_dat)

    sp = sub.add_parser("unpack")
    sp.add_argument("archive")
    sp.add_argument("output")
    sp.set_defaults(func=_cmd_unpack)

    sp = sub.add_parser("pack-sar")
    sp.add_argument("input_dir")
    sp.add_argument("output")
    sp.set_defaults(func=_cmd_pack_sar)

    sp = sub.add_parser("pack-nsa")
    sp.add_argument("input_dir")
    sp.add_argument("output")
    sp.set_defaults(func=_cmd_pack_nsa)

    sp = sub.add_parser("extract")
    sp.add_argument("script")
    sp.add_argument("output")
    sp.add_argument("--encoding", default="utf-8")
    sp.add_argument("--all", dest="all_strings", action="store_true")
    sp.set_defaults(func=_cmd_extract)

    sp = sub.add_parser("patch")
    sp.add_argument("script")
    sp.add_argument("translations")
    sp.add_argument("--encoding", default="utf-8")
    sp.add_argument("--output-encoding", default="utf-8")
    sp.set_defaults(func=_cmd_patch)
    return p


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
