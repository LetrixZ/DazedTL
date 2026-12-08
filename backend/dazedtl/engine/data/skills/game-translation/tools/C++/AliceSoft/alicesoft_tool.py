#!/usr/bin/env python3
"""AliceSoft (System 3.x/4.x) toolkit: pure-Python .ald archive and .ain string-table helper.

Subcommands:
  inspect      Inspect an .ald archive or .ain bytecode container.
  unpack-ald   Extract all entries from a .ald archive.
  pack-ald     Pack a directory into a 256-byte sector-aligned .ald archive.
  extract-ain  Extract STR0 / MSG0 strings from an unencrypted or zlib (AI2) .ain file.
  patch-ain    Apply JSON translations back into STR0 / MSG0 tables of an .ain file.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import struct
import sys
import zlib
from pathlib import Path
from typing import Any

JP_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]")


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
# .ald archive reader & writer (256-byte sector links + 3-byte LE table)
# ---------------------------------------------------------------------------


def _read_u24_le(blob: bytes, pos: int) -> int:
    return blob[pos] | (blob[pos + 1] << 8) | (blob[pos + 2] << 16)


def _pack_u24_le(val: int) -> bytes:
    return bytes((val & 0xFF, (val >> 8) & 0xFF, (val >> 16) & 0xFF))


def read_ald_bytes(blob: bytes, *, encoding: str = "cp932") -> dict[str, bytes]:
    """Read entries from an AliceSoft ``.ald`` archive into ``{filename: payload}``."""
    if len(blob) < 256:
        raise ValueError("ALD file smaller than one 256-byte sector.")
    first_sector = _read_u24_le(blob, 0)
    if first_sector == 0:
        return {}
    table_limit = first_sector * 256
    sectors: list[int] = []
    pos = 0
    while pos + 3 <= min(table_limit, len(blob)):
        sec = _read_u24_le(blob, pos)
        if sec == 0:
            break
        sectors.append(sec)
        pos += 3

    out: dict[str, bytes] = {}
    for sec in sectors:
        off = sec * 256
        if off + 16 > len(blob):
            break
        hdr_size, file_size = struct.unpack_from("<II", blob, off)
        if hdr_size < 16 or off + hdr_size + file_size > len(blob):
            raise ValueError(f"Corrupt ALD entry header at sector {sec}")
        raw_name = blob[off + 16 : off + hdr_size].split(b"\x00", 1)[0]
        name = raw_name.decode(encoding, errors="replace")
        out[name] = blob[off + hdr_size : off + hdr_size + file_size]
    return out


def pack_ald_bytes(files: dict[str, bytes], *, encoding: str = "cp932") -> bytes:
    """Serialize ``{filename: payload}`` into an AliceSoft ``.ald`` archive."""
    names = sorted(files)
    # Table holds 3 bytes per entry + 3 zero terminator bytes, padded to 256-byte sectors.
    table_bytes_len = (len(names) + 1) * 3
    table_sectors = max(1, (table_bytes_len + 255) // 256)

    sector_table = bytearray(table_sectors * 256)
    body = bytearray()
    cur_sector = table_sectors

    for idx, name in enumerate(names):
        payload = files[name]
        name_bytes = name.encode(encoding, errors="replace") + b"\x00"
        hdr_size = max(32, ((16 + len(name_bytes) + 15) // 16) * 16)
        hdr = bytearray(hdr_size)
        struct.pack_into("<IIII", hdr, 0, hdr_size, len(payload), 0, 0)
        hdr[16 : 16 + len(name_bytes)] = name_bytes

        sector_table[idx * 3 : idx * 3 + 3] = _pack_u24_le(cur_sector)
        total = hdr_size + len(payload)
        pad = (256 - (total % 256)) % 256
        body.extend(hdr)
        body.extend(payload)
        body.extend(b"\x00" * pad)
        cur_sector += (total + pad) // 256

    return bytes(sector_table + body)


# ---------------------------------------------------------------------------
# .ain chunk container (VERS / AI2 zlib wrapper / STR0 / MSG0)
# ---------------------------------------------------------------------------


def unwrap_ain_bytes(blob: bytes) -> tuple[bytes, bool]:
    """Unwrap an optional ``AI2\\0`` zlib container, returning ``(raw_chunks, was_ai2)``."""
    if blob.startswith(b"AI2\x00") and len(blob) >= 16:
        _uncomp_size = struct.unpack_from("<I", blob, 8)[0]
        raw = zlib.decompress(blob[12:])
        return raw, True
    if blob.startswith(b"VERS"):
        return blob, False
    if blob.startswith(b"AINI"):
        raise ValueError(
            "Encrypted AINI header detected; decrypt the .ain with AliceTools (`ain edit` / key-derived dump) first."
        )
    raise ValueError(f"Unrecognized .ain header: {blob[:4]!r}")


def wrap_ai2_bytes(raw: bytes) -> bytes:
    comp = zlib.compress(raw, level=9)
    return b"AI2\x00" + struct.pack("<II", 0, len(raw)) + comp


def _find_section_bounds(raw: bytes) -> list[tuple[str, int, int]]:
    """Locate 4-byte ASCII section headers across an unencrypted .ain byte stream."""
    # Standard Sys4 sections appear sequentially after VERS [u32 version]
    known_tags = {
        b"VERS", b"KEYC", b"CODE", b"FUNC", b"GLOB", b"GSET", b"STRT", b"FUNC_NEW",
        b"STR0", b"MSG0", b"MSG1", b"MAIN", b"MSGF", b"HLL0", b"SWI0", b"GVER",
        b"SLBL", b"OBJG", b"ENUM", b"FNAM", b"OJMP", b"DELG",
    }
    tags_pattern = b"|".join(re.escape(t) for t in known_tags)
    hits = [(m.group(0).decode("ascii"), m.start()) for m in re.finditer(tags_pattern, raw)]
    # Only keep aligned hits starting at 0 ("VERS") where section offsets monotonically increase
    filtered: list[tuple[str, int]] = []
    for tag, pos in hits:
        if pos == 0 or (filtered and tag != "VERS"):
            filtered.append((tag, pos))
    out: list[tuple[str, int, int]] = []
    for i, (tag, start) in enumerate(filtered):
        end = filtered[i + 1][1] if i + 1 < len(filtered) else len(raw)
        out.append((tag, start, end))
    return out


def _parse_cstr_table(section_bytes: bytes) -> list[str]:
    """Decode ``[TAG(4), count(u32), cstr * count]``."""
    count = struct.unpack_from("<I", section_bytes, 4)[0]
    pos = 8
    out: list[str] = []
    for _ in range(count):
        nul = section_bytes.find(b"\x00", pos)
        if nul < 0:
            raise ValueError("Truncated null-terminated string in .ain table")
        out.append(section_bytes[pos:nul].decode("cp932", errors="replace"))
        pos = nul + 1
    return out


def _build_cstr_table(tag: str, strings: list[str], *, encoding: str = "cp932") -> bytes:
    out = bytearray(tag.encode("ascii") + struct.pack("<I", len(strings)))
    for text in strings:
        out.extend(text.encode(encoding, errors="replace") + b"\x00")
    return bytes(out)


def extract_ain_strings(blob: bytes, *, jp_only: bool = True) -> list[dict[str, Any]]:
    """Extract strings from ``STR0`` and ``MSG0`` sections of an ``.ain`` file."""
    raw, _ = unwrap_ain_bytes(blob)
    units: list[dict[str, Any]] = []
    for tag, start, end in _find_section_bounds(raw):
        if tag not in {"STR0", "MSG0"}:
            continue
        items = _parse_cstr_table(raw[start:end])
        for idx, text in enumerate(items):
            if jp_only and not JP_RE.search(text):
                continue
            units.append({"id": f"{tag}:{idx}", "section": tag, "index": idx, "text": text})
    return units


def patch_ain_bytes(blob: bytes, translations: dict[str, str], *, encoding: str = "cp932") -> tuple[bytes, int]:
    """Patch ``STR0`` / ``MSG0`` entries inside an ``.ain`` file (unencrypted or AI2-compressed)."""
    raw, was_ai2 = unwrap_ain_bytes(blob)
    sections = _find_section_bounds(raw)
    rebuilt = bytearray()
    replaced = 0

    for tag, start, end in sections:
        chunk = raw[start:end]
        if tag in {"STR0", "MSG0"}:
            items = _parse_cstr_table(chunk)
            changed = False
            for idx in range(len(items)):
                uid = f"{tag}:{idx}"
                if uid in translations:
                    items[idx] = translations[uid]
                    changed = True
                    replaced += 1
            rebuilt.extend(_build_cstr_table(tag, items, encoding=encoding) if changed else chunk)
        else:
            rebuilt.extend(chunk)

    if was_ai2:
        raw_bytes = bytes(rebuilt)
        return wrap_ai2_bytes(raw_bytes), replaced
    return bytes(rebuilt), replaced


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
    target = Path(args.target).resolve()
    blob = target.read_bytes()
    if target.suffix.lower() == ".ald":
        entries = read_ald_bytes(blob)
        info = {"file": target.name, "format": "ALD", "entries": len(entries), "names": sorted(entries)[:30]}
    else:
        raw, was_ai2 = unwrap_ain_bytes(blob)
        sections = [(tag, end - start) for tag, start, end in _find_section_bounds(raw)]
        info = {"file": target.name, "format": "AIN-AI2" if was_ai2 else "AIN", "sections": sections}
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def _cmd_unpack_ald(args: argparse.Namespace) -> int:
    entries = read_ald_bytes(Path(args.archive).read_bytes())
    root = Path(args.output).resolve()
    root.mkdir(parents=True, exist_ok=True)
    for name, payload in entries.items():
        clean = name.replace("\\", "/").lstrip("/")
        dst = (root / clean).resolve()
        if dst != root and root not in dst.parents:
            raise ValueError(f"Refusing path outside output directory: {name}")
        _atomic_write_bytes(dst, payload)
    print(f"Extracted {len(entries)} ALD files -> {root}")
    return 0


def _cmd_pack_ald(args: argparse.Namespace) -> int:
    src = Path(args.input_dir).resolve()
    files = {p.name: p.read_bytes() for p in sorted(src.iterdir()) if p.is_file()}
    _atomic_write_bytes(Path(args.output), pack_ald_bytes(files))
    print(f"Packed {len(files)} files into {args.output}")
    return 0


def _cmd_extract_ain(args: argparse.Namespace) -> int:
    units = extract_ain_strings(Path(args.ain).read_bytes(), jp_only=not args.all_strings)
    _atomic_write_bytes(Path(args.output), (json.dumps(units, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    print(f"Extracted {len(units)} .ain strings to {args.output}")
    return 0


def _cmd_patch_ain(args: argparse.Namespace) -> int:
    ain_path = Path(args.ain)
    patched, replaced = patch_ain_bytes(ain_path.read_bytes(), _load_translations(Path(args.translations)))
    _atomic_write_bytes(ain_path, patched)
    print(f"Patched {replaced} strings in {ain_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="AliceSoft .ald / .ain translation helper.")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("inspect")
    sp.add_argument("target")
    sp.set_defaults(func=_cmd_inspect)

    sp = sub.add_parser("unpack-ald")
    sp.add_argument("archive")
    sp.add_argument("output")
    sp.set_defaults(func=_cmd_unpack_ald)

    sp = sub.add_parser("pack-ald")
    sp.add_argument("input_dir")
    sp.add_argument("output")
    sp.set_defaults(func=_cmd_pack_ald)

    sp = sub.add_parser("extract-ain")
    sp.add_argument("ain")
    sp.add_argument("output")
    sp.add_argument("--all", dest="all_strings", action="store_true")
    sp.set_defaults(func=_cmd_extract_ain)

    sp = sub.add_parser("patch-ain")
    sp.add_argument("ain")
    sp.add_argument("translations")
    sp.set_defaults(func=_cmd_patch_ain)
    return p


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
