#!/usr/bin/env python3
"""Artemis Engine toolkit: .pfs (pf6/pf8) archive reader/writer and .ast script extractor/patcher.

Subcommands:
  inspect      Summarise entries in a .pfs archive.
  unpack       Extract files from a pf6 or pf8 .pfs archive (with SHA-1 XOR decryption for pf8).
  pack         Build a pf6 or pf8 .pfs archive from a directory.
  extract-ast  Extract speaker names, dialogue text, and selection choices from .ast Lua tables.
  patch-ast    Apply JSON translations back into .ast files preserving Lua escaping and formatting.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import struct
import sys
from pathlib import Path
from typing import Any

JP_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]")

# Artemis .ast Lua string patterns:
#  - Speaker: name={"アリス"} or name={ja="アリス", ...}
#  - Text/choices inside ja={ ... "セリフ", ... } or select={ "選択肢", ... } or quoted line literals
_QSTR_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
_RE_AST_NAME = re.compile(r"""(\bname\s*=\s*\{[^}\n]*?")((?:[^"\\]|\\.)*)("[^}\n]*\})""")
_RE_AST_TEXT_LINE = re.compile(r'^(\s*)"((?:[^"\\]|\\.)*)"(\s*,?\s*(?:--.*)?)$')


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
# .pfs (pf6 / pf8) archive reader & writer
# ---------------------------------------------------------------------------


def _xor_sha1_cycle(payload: bytes, digest: bytes) -> bytes:
    dlen = len(digest)
    return bytes(b ^ digest[i % dlen] for i, b in enumerate(payload))


def read_pfs_bytes(blob: bytes) -> dict[str, bytes]:
    """Read entries from an Artemis ``pf6`` or ``pf8`` archive into ``{rel_path: payload}``."""
    if len(blob) < 11:
        raise ValueError("PFS archive too small.")
    magic = blob[:3]
    if magic not in {b"pf6", b"pf8"}:
        raise ValueError(f"Unsupported PFS version: {magic!r}")
    index_size = struct.unpack_from("<I", blob, 3)[0]
    index_raw = blob[7 : 7 + index_size]
    if len(index_raw) != index_size:
        raise ValueError("Truncated PFS index.")

    digest = hashlib.sha1(index_raw).digest() if magic == b"pf8" else b""  # noqa: S324
    pos = 0
    count = struct.unpack_from("<I", index_raw, pos)[0]
    pos += 4
    entries: list[tuple[str, int, int]] = []
    for _ in range(count):
        nlen = struct.unpack_from("<I", index_raw, pos)[0]
        pos += 4
        name = index_raw[pos : pos + nlen].decode("utf-8", errors="replace").replace("\\", "/")
        pos += nlen
        _uk, offset, size = struct.unpack_from("<III", index_raw, pos)
        pos += 12
        entries.append((name, offset, size))

    out: dict[str, bytes] = {}
    for name, offset, size in entries:
        raw_chunk = blob[offset : offset + size]
        out[name] = _xor_sha1_cycle(raw_chunk, digest) if digest else raw_chunk
    return out


def pack_pfs_bytes(files: dict[str, bytes], *, version: str = "pf8") -> bytes:
    """Serialize ``{rel_posix_path: payload}`` into an Artemis ``pf6`` or ``pf8`` archive."""
    if version not in {"pf6", "pf8"}:
        raise ValueError(f"Unsupported PFS version: {version!r}")
    ordered = sorted((rel.replace("\\", "/").strip("/"), payload) for rel, payload in files.items() if rel.strip("/"))

    # First pass to measure index_size
    index_len = 4
    encoded_names: list[bytes] = []
    for rel, _ in ordered:
        nbytes = rel.replace("/", "\\").encode("utf-8")
        encoded_names.append(nbytes)
        index_len += 4 + len(nbytes) + 12

    data_start = 7 + index_len
    index_buf = bytearray(struct.pack("<I", len(ordered)))
    cur_off = data_start
    for nbytes, (_, payload) in zip(encoded_names, ordered, strict=True):
        index_buf.extend(struct.pack("<I", len(nbytes)))
        index_buf.extend(nbytes)
        index_buf.extend(struct.pack("<III", 0, cur_off, len(payload)))
        cur_off += len(payload)

    index_raw = bytes(index_buf)
    digest = hashlib.sha1(index_raw).digest() if version == "pf8" else b""  # noqa: S324

    out = bytearray(version.encode("ascii") + struct.pack("<I", len(index_raw)) + index_raw)
    for _, payload in ordered:
        out.extend(_xor_sha1_cycle(payload, digest) if digest else payload)
    return bytes(out)


# ---------------------------------------------------------------------------
# .ast Lua-table scenario script extractor & patcher
# ---------------------------------------------------------------------------


def _unescape_lua(raw: str) -> str:
    return raw.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")


def _escape_lua(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
    )


def extract_ast_text(text: str, rel_file: str, *, jp_only: bool = True) -> list[dict[str, Any]]:
    """Extract speaker names, dialogue lines, and menu choices from Artemis ``.ast`` text."""
    units: list[dict[str, Any]] = []
    block_depth = 0
    in_translatable_block = False
    target_depth = 0

    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue

        m_name = _RE_AST_NAME.search(line)
        if m_name:
            speaker = _unescape_lua(m_name.group(2))
            if not jp_only or JP_RE.search(speaker):
                units.append(
                    {
                        "id": f"{rel_file}:L{line_no}:name",
                        "file": rel_file,
                        "line": line_no,
                        "kind": "name",
                        "speaker": None,
                        "text": speaker,
                    }
                )

        if re.match(r"^(?:ja|select|text)\s*=\s*\{", stripped):
            in_translatable_block = True
            target_depth = block_depth + 1
        elif in_translatable_block:
            m_line = _RE_AST_TEXT_LINE.match(line)
            if m_line:
                val = _unescape_lua(m_line.group(2))
                if not jp_only or JP_RE.search(val):
                    units.append(
                        {
                            "id": f"{rel_file}:L{line_no}:line",
                            "file": rel_file,
                            "line": line_no,
                            "kind": "line",
                            "speaker": None,
                            "text": val,
                        }
                    )

        block_depth += stripped.count("{") - stripped.count("}")
        if in_translatable_block and block_depth < target_depth:
            in_translatable_block = False

    return units


def apply_ast_translations(text: str, rel_file: str, translations: dict[str, str]) -> tuple[str, int]:
    """Patch translations keyed by ``extract_ast_text`` IDs back into ``.ast`` text."""
    has_crlf = "\r\n" in text
    lines = text.splitlines()
    replaced = 0
    prefix = f"{rel_file}:L"

    for uid, en in translations.items():
        if not uid.startswith(prefix):
            continue
        parts = uid[len(prefix) :].split(":")
        try:
            idx = int(parts[0]) - 1
        except ValueError:
            continue
        if idx < 0 or idx >= len(lines):
            continue
        kind = parts[1]
        line = lines[idx]
        esc = _escape_lua(en)
        if kind == "name":
            m_name = _RE_AST_NAME.search(line)
            if m_name:
                lines[idx] = line[: m_name.start()] + f"{m_name.group(1)}{esc}{m_name.group(3)}" + line[m_name.end() :]
                replaced += 1
        elif kind == "line":
            m_line = _RE_AST_TEXT_LINE.match(line)
            if m_line:
                lines[idx] = f'{m_line.group(1)}"{esc}"{m_line.group(3)}'
                replaced += 1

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
    entries = read_pfs_bytes(Path(args.archive).read_bytes())
    print(json.dumps({"file": args.archive, "entries": len(entries), "names": sorted(entries)[:30]}, ensure_ascii=False, indent=2))
    return 0


def _cmd_unpack(args: argparse.Namespace) -> int:
    entries = read_pfs_bytes(Path(args.archive).read_bytes())
    root = Path(args.output).resolve()
    root.mkdir(parents=True, exist_ok=True)
    for rel, payload in entries.items():
        dst = (root / rel.lstrip("/")).resolve()
        if dst != root and root not in dst.parents:
            raise ValueError(f"Refusing path outside output directory: {rel}")
        _atomic_write_bytes(dst, payload)
    print(f"Extracted {len(entries)} files -> {root}")
    return 0


def _cmd_pack(args: argparse.Namespace) -> int:
    src = Path(args.input_dir).resolve()
    files = {p.relative_to(src).as_posix(): p.read_bytes() for p in src.rglob("*") if p.is_file()}
    _atomic_write_bytes(Path(args.output), pack_pfs_bytes(files, version=args.version))
    print(f"Packed {len(files)} files into {args.output} ({args.version})")
    return 0


def _cmd_extract_ast(args: argparse.Namespace) -> int:
    root = Path(args.ast_dir).resolve()
    files = [root] if root.is_file() else sorted(root.rglob("*.ast"))
    base = root.parent if root.is_file() else root
    units: list[dict[str, Any]] = []
    for path in files:
        rel = path.relative_to(base).as_posix()
        units.extend(extract_ast_text(path.read_text(encoding="utf-8-sig"), rel, jp_only=not args.all_strings))
    _atomic_write_bytes(Path(args.output), (json.dumps(units, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    print(f"Extracted {len(units)} .ast units to {args.output}")
    return 0


def _cmd_patch_ast(args: argparse.Namespace) -> int:
    root = Path(args.ast_dir).resolve()
    files = [root] if root.is_file() else sorted(root.rglob("*.ast"))
    base = root.parent if root.is_file() else root
    translations = _load_translations(Path(args.translations))
    total = 0
    for path in files:
        rel = path.relative_to(base).as_posix()
        patched, cnt = apply_ast_translations(path.read_text(encoding="utf-8-sig"), rel, translations)
        if cnt:
            _atomic_write_bytes(path, patched.encode("utf-8"))
            total += cnt
    print(f"Applied {total} .ast replacements under {root}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Artemis Engine .pfs / .ast translation helper.")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("inspect")
    sp.add_argument("archive")
    sp.set_defaults(func=_cmd_inspect)

    sp = sub.add_parser("unpack")
    sp.add_argument("archive")
    sp.add_argument("output")
    sp.set_defaults(func=_cmd_unpack)

    sp = sub.add_parser("pack")
    sp.add_argument("input_dir")
    sp.add_argument("output")
    sp.add_argument("--version", choices=("pf6", "pf8"), default="pf8")
    sp.set_defaults(func=_cmd_pack)

    sp = sub.add_parser("extract-ast")
    sp.add_argument("ast_dir")
    sp.add_argument("output")
    sp.add_argument("--all", dest="all_strings", action="store_true")
    sp.set_defaults(func=_cmd_extract_ast)

    sp = sub.add_parser("patch-ast")
    sp.add_argument("ast_dir")
    sp.add_argument("translations")
    sp.set_defaults(func=_cmd_patch_ast)
    return p


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
