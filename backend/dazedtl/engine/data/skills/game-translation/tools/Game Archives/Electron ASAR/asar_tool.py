"""Pack Electron ASAR archives and extract/patch JSON & Cocos string tables.

Complements ``unpack_asar.py`` (which only extracts) with:
- Pure-Python ASAR packing (``pack``) and in-memory round-trip helpers.
- JSON / Cocos Creator bundle string extraction and in-place/output patching
  using composite ``(relative_file, json_pointer)`` keys so Electron/Cocos
  games can be translated cleanly without corrupting keys or structure.

Subcommands:
    pack <src_dir> <out_asar>
    extract-json <root_dir> --out <units.json>
    patch-json <root_dir> --translations <tl.json> [--out <out_dir>] [--in-place]
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import struct
import sys
import tempfile
from pathlib import Path
from typing import Any

JP_RE = re.compile(r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]")


def _ensure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "buffer") and getattr(sys.stdout, "encoding", "").lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "buffer") and getattr(sys.stderr, "encoding", "").lower() != "utf-8":
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


def pack_asar_bytes(files: dict[str, bytes]) -> bytes:
    """Serialize ``{rel_posix_path: raw_bytes}`` into an Electron ASAR archive."""
    tree: dict[str, Any] = {"files": {}}
    body_chunks: list[bytes] = []
    offset = 0

    for rel in sorted(files):
        clean = rel.replace("\\", "/").strip("/")
        if not clean:
            continue
        payload = files[rel]
        parts = clean.split("/")
        cur = tree["files"]
        for folder in parts[:-1]:
            node = cur.setdefault(folder, {"files": {}})
            cur = node["files"]
        cur[parts[-1]] = {"size": len(payload), "offset": str(offset)}
        body_chunks.append(payload)
        offset += len(payload)

    header_json = json.dumps(tree, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    pad = (4 - (len(header_json) % 4)) % 4
    header_padded = header_json + (b"\x00" * pad)
    header_size = 8 + len(header_padded)
    prefix = struct.pack("<IIII", 4, header_size, header_size - 4, len(header_json))
    return prefix + header_padded + b"".join(body_chunks)


def read_asar_bytes(blob: bytes) -> dict[str, bytes]:
    """Read an Electron ASAR byte buffer into ``{rel_posix_path: raw_bytes}``."""
    if len(blob) < 16:
        raise ValueError("ASAR archive too small.")
    payload_size, header_size = struct.unpack_from("<II", blob, 0)
    if payload_size != 4:
        raise ValueError(f"Unexpected ASAR pickle payload size: {payload_size}")
    json_size = struct.unpack_from("<I", blob, 12)[0]
    header_json = blob[16 : 16 + json_size].decode("utf-8")
    tree = json.loads(header_json)
    data_offset = 8 + header_size

    out: dict[str, bytes] = {}

    def _walk(node: dict[str, Any], prefix: str = "") -> None:
        for name, entry in sorted((node.get("files") or {}).items()):
            rel = f"{prefix}/{name}" if prefix else name
            if "files" in entry:
                _walk(entry, rel)
            elif "offset" in entry and "size" in entry:
                start = data_offset + int(entry["offset"])
                size = int(entry["size"])
                out[rel] = blob[start : start + size]

    _walk(tree)
    return out


def _escape_ptr(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def _unescape_ptr(token: str) -> str:
    return token.replace("~1", "/").replace("~0", "~")


def collect_json_strings(obj: Any, *, jp_only: bool = True, pointer: str = "") -> list[tuple[str, str]]:
    """Collect ``(json_pointer, string_value)`` pairs from parsed JSON."""
    hits: list[tuple[str, str]] = []
    if isinstance(obj, dict):
        for key, val in obj.items():
            hits.extend(collect_json_strings(val, jp_only=jp_only, pointer=f"{pointer}/{_escape_ptr(str(key))}"))
    elif isinstance(obj, list):
        for idx, val in enumerate(obj):
            hits.extend(collect_json_strings(val, jp_only=jp_only, pointer=f"{pointer}/{idx}"))
    elif isinstance(obj, str) and obj:
        if not jp_only or JP_RE.search(obj):
            hits.append((pointer or "/", obj))
    return hits


def set_json_pointer(obj: Any, pointer: str, value: str) -> Any:
    """Replace the string at RFC 6901 *pointer* inside *obj*."""
    if not pointer.startswith("/"):
        raise ValueError(f"Invalid JSON pointer: {pointer!r}")
    parts = [_unescape_ptr(p) for p in pointer[1:].split("/")]
    cur = obj
    for tok in parts[:-1]:
        if isinstance(cur, list):
            cur = cur[int(tok)]
        elif isinstance(cur, dict):
            cur = cur[tok]
        else:
            raise KeyError(f"Cannot traverse {tok!r} in {type(cur).__name__}")
    last = parts[-1]
    if isinstance(cur, list):
        idx = int(last)
        if not isinstance(cur[idx], str):
            raise TypeError(f"Target at {pointer!r} is not a string.")
        cur[idx] = value
    elif isinstance(cur, dict):
        if last not in cur or not isinstance(cur[last], str):
            raise KeyError(f"Target string key missing at {pointer!r}")
        cur[last] = value
    else:
        raise KeyError(f"Cannot assign {pointer!r} in {type(cur).__name__}")
    return obj


def _atomic_write_bytes(dst: Path, data: bytes) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, dst)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def cmd_pack(args: argparse.Namespace) -> int:
    src_dir = Path(args.src_dir).resolve()
    out_asar = Path(args.out_asar).resolve()
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Source directory not found: {src_dir}")
    files = {
        p.relative_to(src_dir).as_posix(): p.read_bytes()
        for p in sorted(src_dir.rglob("*"))
        if p.is_file()
    }
    blob = pack_asar_bytes(files)
    _atomic_write_bytes(out_asar, blob)
    print(f"Packed {len(files)} file(s) ({len(blob):,} bytes) -> {out_asar}")
    return 0


def cmd_extract_json(args: argparse.Namespace) -> int:
    root = Path(args.root_dir).resolve()
    units: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*.json")):
        rel = path.relative_to(root).as_posix()
        try:
            parsed = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        for ptr, text in collect_json_strings(parsed, jp_only=True):
            units.append({"id": f"{rel}#{ptr}", "file": rel, "pointer": ptr, "text": text})
    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"version": 1, "units": units}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Extracted {len(units)} JSON string(s) -> {out_path}")
    return 0


def cmd_patch_json(args: argparse.Namespace) -> int:
    if not args.in_place and not args.out:
        raise ValueError("Specify either --out <dir> or --in-place.")
    root = Path(args.root_dir).resolve()
    tl = json.loads(Path(args.translations).resolve().read_text(encoding="utf-8-sig"))
    by_file: dict[str, list[tuple[str, str]]] = {}
    if isinstance(tl, dict):
        for uid, val in tl.items():
            if "#" in uid and isinstance(val, str):
                rel, ptr = uid.split("#", 1)
                by_file.setdefault(rel, []).append((ptr, val))
    elif isinstance(tl, list):
        for row in tl:
            if isinstance(row, dict) and "file" in row and "pointer" in row and isinstance(row.get("target"), str):
                by_file.setdefault(str(row["file"]), []).append((str(row["pointer"]), row["target"]))
    else:
        raise ValueError("Unsupported translations format.")

    for rel, edits in by_file.items():
        src = root / rel
        if not src.is_file():
            raise FileNotFoundError(f"JSON file not found: {src}")
        parsed = json.loads(src.read_text(encoding="utf-8-sig"))
        for ptr, val in edits:
            set_json_pointer(parsed, ptr, val)
        dst = src if args.in_place else (Path(args.out).resolve() / rel)
        _atomic_write_bytes(dst, json.dumps(parsed, ensure_ascii=False, indent=2).encode("utf-8"))
        print(f"Patched {rel} ({len(edits)} strings) -> {dst}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_pack = sub.add_parser("pack", help="Pack a directory into an Electron .asar archive")
    p_pack.add_argument("src_dir")
    p_pack.add_argument("out_asar")

    p_ext = sub.add_parser("extract-json", help="Extract Japanese JSON strings with RFC 6901 pointers")
    p_ext.add_argument("root_dir")
    p_ext.add_argument("--out", required=True)

    p_pat = sub.add_parser("patch-json", help="Patch JSON strings by file#pointer ID")
    p_pat.add_argument("root_dir")
    p_pat.add_argument("--translations", required=True)
    p_pat.add_argument("--out")
    p_pat.add_argument("--in-place", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    if args.command == "pack":
        return cmd_pack(args)
    if args.command == "extract-json":
        return cmd_extract_json(args)
    if args.command == "patch-json":
        return cmd_patch_json(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
