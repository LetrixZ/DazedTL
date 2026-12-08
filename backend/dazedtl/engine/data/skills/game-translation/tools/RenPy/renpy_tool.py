#!/usr/bin/env python3
"""Ren'Py toolkit: pure-Python .rpa v2/v3 archive reader/writer, .rpy extractor/patcher, and unrpyc wrapper.

Supports:
  inspect   Summarise .rpa / .rpyc / .rpy files in a Ren'Py game/ directory.
  unpack    Extract all files from an RPA-2.0 or RPA-3.0 archive.
  pack      Build an RPA-3.0 archive from a directory.
  decompile Invoke ``unrpyc`` (external tool) to decompile .rpyc files into .rpy.
  extract   Extract dialogue, menu choices, screen text/tooltips, and string tables from .rpy files.
  patch     Apply translated JSON replacements back into .rpy files preserving indentation/tags.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import os
import pickle
import re
import shutil
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Any

JP_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]")

# Match quoted Ren'Py strings (supports \" and \\ escapes).
_QSTR_RE = r'"((?:[^"\\]|\\.)*)"'
RE_DIALOGUE = re.compile(
    rf"^(\s*)([A-Za-z_][A-Za-z0-9_.]*(?:\s+[A-Za-z_][A-Za-z0-9_.]*)*)?\s*{_QSTR_RE}(.*)$"
)
RE_MENU_CHOICE = re.compile(rf"^(\s*){_QSTR_RE}(\s*(?:if\s+.+)?\s*:\s*(?:#.*)?)$")
RE_SCREEN_KW = re.compile(
    rf"\b(text|textbutton|label|tooltip)\s+(?:_\(\s*)?{_QSTR_RE}(?:\s*\))?"
)
RE_STR_OLD = re.compile(rf"^(\s*)old\s+{_QSTR_RE}\s*$")
RE_STR_NEW = re.compile(rf"^(\s*)new\s+{_QSTR_RE}\s*$")


def _ensure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "buffer") and getattr(sys.stdout, "encoding", "").lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "buffer") and getattr(sys.stderr, "encoding", "").lower() != "utf-8":
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


def _unescape_rpy(raw: str) -> str:
    try:
        val = ast.literal_eval('"' + raw + '"')
        return str(val)
    except Exception:
        return raw.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")


def _escape_rpy(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
    )


def _atomic_write_bytes(dst: Path, payload: bytes) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(payload)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _atomic_write_text(dst: Path, text: str) -> None:
    _atomic_write_bytes(dst, text.encode("utf-8"))


# ---------------------------------------------------------------------------
# RPA-2.0 / RPA-3.0 pure-Python reader & writer
# ---------------------------------------------------------------------------


def parse_rpa_index(blob: bytes) -> dict[str, list[tuple[int, int, bytes]]]:
    """Read an RPA-2.0 or RPA-3.0 index from archive bytes."""
    nl = blob.find(b"\n")
    if nl < 0:
        raise ValueError("Invalid RPA header: missing newline.")
    header = blob[:nl].decode("ascii", errors="replace").strip()
    parts = header.split()
    magic = parts[0]
    if magic == "RPA-3.0":
        if len(parts) < 3:
            raise ValueError(f"Malformed RPA-3.0 header: {header!r}")
        offset = int(parts[1], 16)
        key = int(parts[2], 16)
    elif magic == "RPA-2.0":
        if len(parts) < 2:
            raise ValueError(f"Malformed RPA-2.0 header: {header!r}")
        offset = int(parts[1], 16)
        key = 0
    else:
        raise ValueError(f"Unsupported RPA archive magic: {magic!r}")

    raw_index = zlib.decompress(blob[offset:])
    raw_dict = pickle.loads(raw_index, encoding="latin1")  # noqa: S301
    out: dict[str, list[tuple[int, int, bytes]]] = {}
    for name, entries in raw_dict.items():
        norm = str(name).replace("\\", "/").lstrip("/")
        decoded_entries: list[tuple[int, int, bytes]] = []
        for entry in entries:
            e_off = int(entry[0]) ^ key
            e_len = int(entry[1]) ^ key
            prefix = entry[2] if len(entry) > 2 and entry[2] else b""
            if isinstance(prefix, str):
                prefix = prefix.encode("latin1")
            decoded_entries.append((e_off, e_len, prefix))
        out[norm] = decoded_entries
    return out


def read_rpa_bytes(blob: bytes) -> dict[str, bytes]:
    """Read all files out of an in-memory RPA-2.0 / RPA-3.0 archive."""
    index = parse_rpa_index(blob)
    files: dict[str, bytes] = {}
    for name, parts in index.items():
        chunks = [prefix + blob[off : off + length] for off, length, prefix in parts]
        files[name] = b"".join(chunks)
    return files


def pack_rpa_bytes(files: dict[str, bytes], *, key: int = 0xDEADBEEF) -> bytes:
    """Serialize ``{rel_posix_path: raw_bytes}`` into an RPA-3.0 archive."""
    header_placeholder = f"RPA-3.0 {0:016x} {key:08x}\n".encode("ascii")
    out = bytearray(header_placeholder)
    index: dict[str, list[tuple[int, int, bytes]]] = {}

    for rel in sorted(files):
        clean = rel.replace("\\", "/").strip("/")
        if not clean:
            continue
        payload = files[rel]
        off = len(out)
        out.extend(payload)
        index[clean] = [(off ^ key, len(payload) ^ key, b"")]

    index_offset = len(out)
    compressed_index = zlib.compress(pickle.dumps(index, protocol=2), level=9)
    out.extend(compressed_index)
    real_header = f"RPA-3.0 {index_offset:016x} {key:08x}\n".encode("ascii")
    out[: len(real_header)] = real_header
    return bytes(out)


def safe_unpack_rpa(archive: Path, out_dir: Path) -> int:
    """Extract *archive* into *out_dir* with path-traversal protection."""
    blob = archive.read_bytes()
    files = read_rpa_bytes(blob)
    root = out_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    count = 0
    for rel, payload in files.items():
        dst = (root / rel).resolve()
        if dst != root and root not in dst.parents:
            raise ValueError(f"Refusing path outside output directory: {rel}")
        _atomic_write_bytes(dst, payload)
        count += 1
    return count


# ---------------------------------------------------------------------------
# .rpy extractor & patcher (dialogue, menu choices, screen kwargs, string tables)
# ---------------------------------------------------------------------------


def extract_rpy_text(
    text: str,
    rel_file: str,
    *,
    jp_only: bool = True,
) -> list[dict[str, Any]]:
    """Extract translatable lines from a Ren'Py ``.rpy`` script."""
    units: list[dict[str, Any]] = []
    in_strings_block = False
    strings_indent = -1
    pending_old: tuple[int, str] | None = None
    in_python_block = False
    python_indent = -1

    lines = text.splitlines()
    for line_no, line in enumerate(lines, start=1):
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if not stripped or stripped.startswith("#"):
            continue

        if in_python_block:
            if indent <= python_indent:
                in_python_block = False
            else:
                continue

        if re.match(r"^(init(?:\s+-?\d+)?\s+)?python(?:\s+early)?\s*:", stripped):
            in_python_block = True
            python_indent = indent
            continue

        if re.match(r"^translate\s+\S+\s+strings\s*:\s*(?:#.*)?$", stripped):
            in_strings_block = True
            strings_indent = indent
            pending_old = None
            continue

        if in_strings_block:
            if indent <= strings_indent:
                in_strings_block = False
                pending_old = None
            else:
                m_old = RE_STR_OLD.match(line)
                if m_old:
                    pending_old = (line_no, _unescape_rpy(m_old.group(2)))
                    continue
                m_new = RE_STR_NEW.match(line)
                if m_new and pending_old is not None:
                    old_line, old_val = pending_old
                    new_val = _unescape_rpy(m_new.group(2))
                    pending_old = None
                    src_for_filter = old_val or new_val
                    if not jp_only or JP_RE.search(src_for_filter):
                        units.append(
                            {
                                "id": f"{rel_file}:L{line_no}:string_table",
                                "file": rel_file,
                                "line": line_no,
                                "old_line": old_line,
                                "kind": "string_table",
                                "speaker": None,
                                "old_text": old_val,
                                "text": new_val or old_val,
                            }
                        )
                    continue

        m_choice = RE_MENU_CHOICE.match(line)
        if m_choice and not stripped.startswith(("label ", "screen ", "image ", "define ", "default ")):
            choice_val = _unescape_rpy(m_choice.group(2))
            if not jp_only or JP_RE.search(choice_val):
                units.append(
                    {
                        "id": f"{rel_file}:L{line_no}:choice",
                        "file": rel_file,
                        "line": line_no,
                        "kind": "choice",
                        "speaker": None,
                        "text": choice_val,
                    }
                )
            continue

        kw_hits = list(RE_SCREEN_KW.finditer(line))
        if kw_hits:
            for k_idx, match in enumerate(kw_hits):
                val = _unescape_rpy(match.group(2))
                if not jp_only or JP_RE.search(val):
                    units.append(
                        {
                            "id": f"{rel_file}:L{line_no}:screen:{k_idx}",
                            "file": rel_file,
                            "line": line_no,
                            "kw_index": k_idx,
                            "kind": "screen",
                            "speaker": None,
                            "text": val,
                        }
                    )
            continue

        m_dlg = RE_DIALOGUE.match(line)
        if m_dlg:
            prefix = (m_dlg.group(2) or "").strip()
            # Skip non-dialogue Ren'Py statements that happen to contain a quoted literal
            first_kw = prefix.split()[0] if prefix else ""
            if first_kw in {
                "scene",
                "show",
                "play",
                "queue",
                "stop",
                "jump",
                "call",
                "style",
                "transform",
                "image",
                "define",
                "default",
                "use",
                "add",
                "key",
                "timer",
                "if",
                "elif",
                "while",
                "return",
                "old",
                "new",
            }:
                continue
            dlg_val = _unescape_rpy(m_dlg.group(3))
            if not jp_only or JP_RE.search(dlg_val):
                units.append(
                    {
                        "id": f"{rel_file}:L{line_no}:dialogue",
                        "file": rel_file,
                        "line": line_no,
                        "kind": "dialogue",
                        "speaker": prefix or None,
                        "text": dlg_val,
                    }
                )
    return units


def apply_rpy_translations(
    text: str,
    rel_file: str,
    translations: dict[str, str],
) -> tuple[str, int]:
    """Patch translations keyed by ``extract_rpy_text`` unit IDs into ``.rpy`` text."""
    has_crlf = "\r\n" in text
    lines = text.splitlines()
    replaced = 0

    by_line: dict[int, list[tuple[str, int | None, str]]] = {}
    prefix_key = f"{rel_file}:L"
    for uid, en in translations.items():
        if not uid.startswith(prefix_key):
            continue
        rest = uid[len(prefix_key) :]
        parts = rest.split(":")
        try:
            line_no = int(parts[0])
        except ValueError:
            continue
        kind = parts[1]
        sub_idx = int(parts[2]) if kind == "screen" and len(parts) > 2 else None
        by_line.setdefault(line_no, []).append((kind, sub_idx, en))

    for line_no, patches in by_line.items():
        idx = line_no - 1
        if idx < 0 or idx >= len(lines):
            continue
        line = lines[idx]
        for kind, sub_idx, en in patches:
            escaped = _escape_rpy(en)
            if kind == "string_table":
                m_new = RE_STR_NEW.match(line)
                if m_new:
                    line = f'{m_new.group(1)}new "{escaped}"'
                    replaced += 1
            elif kind == "choice":
                m_c = RE_MENU_CHOICE.match(line)
                if m_c:
                    line = f'{m_c.group(1)}"{escaped}"{m_c.group(3)}'
                    replaced += 1
            elif kind == "dialogue":
                m_d = RE_DIALOGUE.match(line)
                if m_d:
                    spk = f"{m_d.group(2)} " if m_d.group(2) else ""
                    line = f'{m_d.group(1)}{spk}"{escaped}"{m_d.group(4)}'
                    replaced += 1
            elif kind == "screen" and sub_idx is not None:
                matches = list(RE_SCREEN_KW.finditer(line))
                if 0 <= sub_idx < len(matches):
                    m_kw = matches[sub_idx]
                    start, end = m_kw.span(2)
                    line = line[:start] + escaped + line[end:]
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


def _cmd_inspect(args: argparse.Namespace) -> int:
    game_dir = Path(args.game_dir).resolve()
    search_root = game_dir / "game" if (game_dir / "game").is_dir() else game_dir
    report = {
        "game_dir": str(game_dir),
        "rpa": sorted(p.relative_to(game_dir).as_posix() for p in search_root.rglob("*.rpa")),
        "rpyc": len(list(search_root.rglob("*.rpyc"))),
        "rpy": sorted(p.relative_to(game_dir).as_posix() for p in search_root.rglob("*.rpy")),
        "has_unrpyc": shutil.which("unrpyc") is not None,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _cmd_unpack(args: argparse.Namespace) -> int:
    count = safe_unpack_rpa(Path(args.archive), Path(args.output))
    print(f"Extracted {count} files from {args.archive} -> {args.output}")
    return 0


def _cmd_pack(args: argparse.Namespace) -> int:
    src = Path(args.input_dir).resolve()
    files = {p.relative_to(src).as_posix(): p.read_bytes() for p in src.rglob("*") if p.is_file()}
    key = int(args.key, 16)
    _atomic_write_bytes(Path(args.output), pack_rpa_bytes(files, key=key))
    print(f"Packed {len(files)} files into {args.output}")
    return 0


def _cmd_decompile(args: argparse.Namespace) -> int:
    exe = shutil.which("unrpyc")
    cmd = [exe] if exe else [sys.executable, "-m", "unrpyc"]
    target = str(Path(args.target).resolve())
    proc = subprocess.run([*cmd, target], capture_output=True, text=True, encoding="utf-8", check=False)
    if proc.returncode != 0:
        sys.stderr.write(
            (proc.stderr or proc.stdout or "")
            + "\nIf unrpyc is not installed, install it into the project venv (tools/THIRD-PARTY.md).\n"
        )
        return proc.returncode or 1
    print(proc.stdout.strip() or f"Decompiled .rpyc files under {target}")
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    root = Path(args.script_dir).resolve()
    units: list[dict[str, Any]] = []
    files = [root] if root.is_file() else sorted(root.rglob("*.rpy"))
    base = root.parent if root.is_file() else root
    for path in files:
        rel = path.relative_to(base).as_posix()
        units.extend(extract_rpy_text(path.read_text(encoding="utf-8-sig"), rel, jp_only=not args.all_strings))
    _atomic_write_text(Path(args.output), json.dumps(units, ensure_ascii=False, indent=2) + "\n")
    print(f"Extracted {len(units)} units to {args.output}")
    return 0


def _cmd_patch(args: argparse.Namespace) -> int:
    root = Path(args.script_dir).resolve()
    translations = _load_translations(Path(args.translations))
    files = [root] if root.is_file() else sorted(root.rglob("*.rpy"))
    base = root.parent if root.is_file() else root
    total = 0
    for path in files:
        rel = path.relative_to(base).as_posix()
        orig = path.read_text(encoding="utf-8-sig")
        patched, count = apply_rpy_translations(orig, rel, translations)
        if count:
            _atomic_write_text(path, patched)
            total += count
    print(f"Applied {total} replacements under {root}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Ren'Py .rpa / .rpy translation helper.")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("inspect", help="Inventory .rpa / .rpyc / .rpy files.")
    sp.add_argument("game_dir")
    sp.set_defaults(func=_cmd_inspect)

    sp = sub.add_parser("unpack", help="Unpack an RPA-2.0 / RPA-3.0 archive.")
    sp.add_argument("archive")
    sp.add_argument("output")
    sp.set_defaults(func=_cmd_unpack)

    sp = sub.add_parser("pack", help="Pack a directory into an RPA-3.0 archive.")
    sp.add_argument("input_dir")
    sp.add_argument("output")
    sp.add_argument("--key", default="DEADBEEF")
    sp.set_defaults(func=_cmd_pack)

    sp = sub.add_parser("decompile", help="Decompile .rpyc files using unrpyc.")
    sp.add_argument("target")
    sp.set_defaults(func=_cmd_decompile)

    sp = sub.add_parser("extract", help="Extract dialogue, choices, screen strings, and tables from .rpy files.")
    sp.add_argument("script_dir")
    sp.add_argument("output")
    sp.add_argument("--all", dest="all_strings", action="store_true")
    sp.set_defaults(func=_cmd_extract)

    sp = sub.add_parser("patch", help="Patch translations into .rpy files.")
    sp.add_argument("script_dir")
    sp.add_argument("translations")
    sp.set_defaults(func=_cmd_patch)
    return p


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
