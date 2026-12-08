"""Pure-Python GNU Gettext (.po / .mo) parser and writer.

Supports Godot, Ren'Py, Unreal, RPG Maker, and C++ engines that store
localized strings in ``.po`` text catalogs or compiled binary ``.mo`` files
(both little-endian ``0x950412DE`` and big-endian ``0xDE120495``).

Subcommands:
    inspect <file.po|file.mo> [--out <entries.json>]
    patch-po <in.po> --translations <tl.json> --out <out.po>
    compile <in.po> <out.mo>
    patch-mo <in.mo> --translations <tl.json> --out <out.mo>
"""

from __future__ import annotations

import argparse
import io
import json
import os
import struct
import sys
import tempfile
from pathlib import Path
from typing import Any

MO_MAGIC_LE = 0x950412DE
MO_MAGIC_BE = 0xDE120495


def _ensure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "buffer") and getattr(sys.stdout, "encoding", "").lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "buffer") and getattr(sys.stderr, "encoding", "").lower() != "utf-8":
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


def _unquote_po(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    out: list[str] = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            mapping = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"'}
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _quote_po(text: str) -> str:
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\t", "\\t")
        .replace("\r", "\\r")
    )
    if "\n" not in escaped:
        return f'"{escaped}"'
    lines = escaped.split("\n")
    parts = ['""']
    for idx, line in enumerate(lines):
        suffix = "\\n" if idx < len(lines) - 1 else ""
        if line or suffix:
            parts.append(f'"{line}{suffix}"')
    return "\n".join(parts)


def parse_po(text: str) -> list[dict[str, str]]:
    """Parse ``.po`` text into a list of ``{msgctxt, msgid, msgstr}`` entries."""
    entries: list[dict[str, str]] = []
    cur: dict[str, list[str]] = {}
    active_key: str | None = None

    def _flush() -> None:
        nonlocal cur, active_key
        if "msgid" in cur:
            entries.append(
                {
                    "msgctxt": "".join(cur.get("msgctxt", [])),
                    "msgid": "".join(cur.get("msgid", [])),
                    "msgstr": "".join(cur.get("msgstr", [])),
                }
            )
        cur = {}
        active_key = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            _flush()
            continue
        if line.startswith("#"):
            continue
        if line.startswith("msgctxt "):
            active_key = "msgctxt"
            cur.setdefault(active_key, []).append(_unquote_po(line[8:]))
        elif line.startswith("msgid "):
            if "msgid" in cur:
                _flush()
            active_key = "msgid"
            cur.setdefault(active_key, []).append(_unquote_po(line[6:]))
        elif line.startswith("msgstr "):
            active_key = "msgstr"
            cur.setdefault(active_key, []).append(_unquote_po(line[7:]))
        elif line.startswith('"') and active_key:
            cur.setdefault(active_key, []).append(_unquote_po(line))
    _flush()
    return entries


def update_po(text: str, translations: dict[str, str]) -> str:
    """Replace ``msgstr`` values in ``.po`` entries matched by ``msgid`` (or ``msgctxt\\x04msgid``)."""
    entries = parse_po(text)
    blocks: list[str] = []
    for entry in entries:
        key = f"{entry['msgctxt']}\x04{entry['msgid']}" if entry["msgctxt"] else entry["msgid"]
        msgstr = translations.get(key, translations.get(entry["msgid"], entry["msgstr"]))
        lines: list[str] = []
        if entry["msgctxt"]:
            lines.append(f"msgctxt {_quote_po(entry['msgctxt'])}")
        lines.append(f"msgid {_quote_po(entry['msgid'])}")
        lines.append(f"msgstr {_quote_po(msgstr)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def parse_mo(data: bytes) -> list[dict[str, str]]:
    """Parse a binary GNU ``.mo`` catalog into ``{msgctxt, msgid, msgstr}`` entries."""
    if len(data) < 28:
        raise ValueError("MO file too small.")
    magic_le = struct.unpack_from("<I", data, 0)[0]
    if magic_le == MO_MAGIC_LE:
        endian = "<"
    elif struct.unpack_from(">I", data, 0)[0] == MO_MAGIC_LE:
        endian = ">"
    else:
        raise ValueError(f"Unsupported MO magic: {magic_le:08x}")

    _rev, count, orig_off, trans_off = struct.unpack_from(f"{endian}IIII", data, 4)
    entries: list[dict[str, str]] = []
    for i in range(count):
        olen, ooff = struct.unpack_from(f"{endian}II", data, orig_off + i * 8)
        tlen, toff = struct.unpack_from(f"{endian}II", data, trans_off + i * 8)
        raw_id = data[ooff : ooff + olen].decode("utf-8", "replace")
        raw_str = data[toff : toff + tlen].decode("utf-8", "replace")
        if "\x04" in raw_id:
            ctx, msgid = raw_id.split("\x04", 1)
        else:
            ctx, msgid = "", raw_id
        entries.append({"msgctxt": ctx, "msgid": msgid, "msgstr": raw_str})
    return entries


def build_mo(entries: list[dict[str, str]]) -> bytes:
    """Serialize ``{msgctxt, msgid, msgstr}`` entries into a little-endian ``.mo`` catalog."""
    pairs: list[tuple[bytes, bytes]] = []
    for entry in entries:
        msgid = entry.get("msgid", "")
        msgctxt = entry.get("msgctxt", "")
        msgstr = entry.get("msgstr", "")
        key = f"{msgctxt}\x04{msgid}" if msgctxt else msgid
        pairs.append((key.encode("utf-8"), msgstr.encode("utf-8")))
    pairs.sort(key=lambda pair: pair[0])

    count = len(pairs)
    header_size = 28
    orig_table_off = header_size
    trans_table_off = orig_table_off + count * 8
    data_off = trans_table_off + count * 8

    orig_table = bytearray()
    trans_table = bytearray()
    ids_blob = bytearray()
    strs_blob = bytearray()

    cur_id = data_off
    for k_bytes, _ in pairs:
        orig_table += struct.pack("<II", len(k_bytes), cur_id)
        ids_blob += k_bytes + b"\x00"
        cur_id += len(k_bytes) + 1

    cur_str = cur_id
    for _, v_bytes in pairs:
        trans_table += struct.pack("<II", len(v_bytes), cur_str)
        strs_blob += v_bytes + b"\x00"
        cur_str += len(v_bytes) + 1

    header = struct.pack("<IIIIIII", MO_MAGIC_LE, 0, count, orig_table_off, trans_table_off, 0, 0)
    return bytes(header + orig_table + trans_table + ids_blob + strs_blob)


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_bytes(payload)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _load_translations(path: Path) -> dict[str, str]:
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}
    if isinstance(raw, list):
        out: dict[str, str] = {}
        for row in raw:
            if isinstance(row, dict) and isinstance(row.get("source"), str) and isinstance(row.get("target"), str):
                out[row["source"]] = row["target"]
        return out
    raise ValueError("Translations JSON must be an object or a list of {source, target} objects.")


def cmd_inspect(args: argparse.Namespace) -> int:
    src = Path(args.file).resolve()
    entries = parse_mo(src.read_bytes()) if src.suffix.lower() == ".mo" else parse_po(src.read_text(encoding="utf-8-sig"))
    payload = json.dumps(entries, indent=2, ensure_ascii=False)
    if args.out:
        out_path = Path(args.out).resolve()
        _atomic_write(out_path, (payload + "\n").encode("utf-8"))
        print(f"Wrote {len(entries)} gettext entries -> {out_path}")
    else:
        print(payload)
    return 0


def cmd_patch_po(args: argparse.Namespace) -> int:
    src = Path(args.in_po).resolve()
    tl = _load_translations(Path(args.translations).resolve())
    updated = update_po(src.read_text(encoding="utf-8-sig"), tl)
    out = Path(args.out).resolve()
    _atomic_write(out, updated.encode("utf-8"))
    print(f"Patched PO catalog -> {out}")
    return 0


def cmd_compile(args: argparse.Namespace) -> int:
    entries = parse_po(Path(args.in_po).resolve().read_text(encoding="utf-8-sig"))
    out = Path(args.out_mo).resolve()
    _atomic_write(out, build_mo(entries))
    print(f"Compiled {len(entries)} entries -> {out}")
    return 0


def cmd_patch_mo(args: argparse.Namespace) -> int:
    entries = parse_mo(Path(args.in_mo).resolve().read_bytes())
    tl = _load_translations(Path(args.translations).resolve())
    for entry in entries:
        key = f"{entry['msgctxt']}\x04{entry['msgid']}" if entry["msgctxt"] else entry["msgid"]
        if key in tl:
            entry["msgstr"] = tl[key]
        elif entry["msgid"] in tl:
            entry["msgstr"] = tl[entry["msgid"]]
    out = Path(args.out).resolve()
    _atomic_write(out, build_mo(entries))
    print(f"Patched MO catalog ({len(entries)} entries) -> {out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_insp = sub.add_parser("inspect", help="Inspect a .po or .mo catalog")
    p_insp.add_argument("file")
    p_insp.add_argument("--out")

    p_ppo = sub.add_parser("patch-po", help="Update msgstr values in a .po file")
    p_ppo.add_argument("in_po")
    p_ppo.add_argument("--translations", required=True)
    p_ppo.add_argument("--out", required=True)

    p_cmp = sub.add_parser("compile", help="Compile .po to binary .mo")
    p_cmp.add_argument("in_po")
    p_cmp.add_argument("out_mo")

    p_pmo = sub.add_parser("patch-mo", help="Patch a binary .mo catalog in place/output")
    p_pmo.add_argument("in_mo")
    p_pmo.add_argument("--translations", required=True)
    p_pmo.add_argument("--out", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    if args.command == "inspect":
        return cmd_inspect(args)
    if args.command == "patch-po":
        return cmd_patch_po(args)
    if args.command == "compile":
        return cmd_compile(args)
    if args.command == "patch-mo":
        return cmd_patch_mo(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
