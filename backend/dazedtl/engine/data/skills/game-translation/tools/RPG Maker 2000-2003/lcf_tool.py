#!/usr/bin/env python3
"""RPG Maker 2000 / 2003 (LCF binary) toolkit: .ldb, .lmt, .lmu parser, extractor, and patcher.

Pure-Python implementation supporting LCF BER-compressed varints, 2D array chunks,
1D flat chunks (Terms / System), and event command streams (10110 Show Message,
20110 Show Message Cont., 10140 Show Choice, 10710 Change Actor Name).

Subcommands:
  inspect  Show LCF file type, record chunk IDs, and encoding stats.
  extract  Extract JP (or all) string fields and message event commands to JSON.
  patch    Apply translated JSON back into .ldb / .lmt / .lmu preserving unedited bytes.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

JP_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]")

TEXT_EVENT_CODES = frozenset({10110, 20110, 10140, 10710, 10720, 11110})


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
# LCF BER varint codec & structured chunk helpers
# ---------------------------------------------------------------------------


def decode_ber(data: bytes, pos: int) -> tuple[int, int]:
    """Read an unsigned LCF 7-bit BER varint starting at *pos*."""
    val = 0
    while True:
        if pos >= len(data):
            raise ValueError(f"Truncated LCF BER integer at offset {pos}")
        byte = data[pos]
        pos += 1
        val = (val << 7) | (byte & 0x7F)
        if not (byte & 0x80):
            return val, pos


def encode_ber(val: int) -> bytes:
    """Encode a non-negative integer into LCF 7-bit BER varint bytes."""
    if val < 0:
        raise ValueError(f"LCF BER integer cannot be negative: {val}")
    if val == 0:
        return b"\x00"
    parts: list[int] = []
    while val:
        parts.append(val & 0x7F)
        val >>= 7
    parts.reverse()
    out = bytearray()
    for i, part in enumerate(parts):
        out.append(part | (0x80 if i < len(parts) - 1 else 0))
    return bytes(out)


def read_lcf_header(data: bytes) -> tuple[str, int]:
    sig_len, pos = decode_ber(data, 0)
    sig = data[pos : pos + sig_len].decode("ascii", errors="replace")
    return sig, pos + sig_len


def decode_chunks(data: bytes) -> list[tuple[int, bytes]]:
    """Decode a 0-terminated sequence of ``(chunk_id, payload_bytes)`` pairs."""
    chunks: list[tuple[int, bytes]] = []
    pos = 0
    while pos < len(data):
        cid, pos = decode_ber(data, pos)
        if cid == 0:
            break
        clen, pos = decode_ber(data, pos)
        chunks.append((cid, data[pos : pos + clen]))
        pos += clen
    return chunks


def encode_chunks(chunks: list[tuple[int, bytes]]) -> bytes:
    out = bytearray()
    for cid, payload in chunks:
        out.extend(encode_ber(cid))
        out.extend(encode_ber(len(payload)))
        out.extend(payload)
    out.append(0)
    return bytes(out)


def decode_array_records(data: bytes) -> list[tuple[int, list[tuple[int, bytes]]]]:
    """Decode an LCF indexed array chunk ``[count, (id, chunks, 0)*]``."""
    count, pos = decode_ber(data, 0)
    records: list[tuple[int, list[tuple[int, bytes]]]] = []
    for _ in range(count):
        rec_id, pos = decode_ber(data, pos)
        rec_chunks: list[tuple[int, bytes]] = []
        while pos < len(data):
            cid, pos = decode_ber(data, pos)
            if cid == 0:
                break
            clen, pos = decode_ber(data, pos)
            rec_chunks.append((cid, data[pos : pos + clen]))
            pos += clen
        records.append((rec_id, rec_chunks))
    return records


def encode_array_records(records: list[tuple[int, list[tuple[int, bytes]]]]) -> bytes:
    out = bytearray(encode_ber(len(records)))
    for rec_id, rec_chunks in records:
        out.extend(encode_ber(rec_id))
        out.extend(encode_chunks(rec_chunks))
    return bytes(out)


def parse_event_commands(blob: bytes) -> list[dict[str, Any]]:
    """Parse an LCF EventCommand stream into mutable dictionaries."""
    cmds: list[dict[str, Any]] = []
    pos = 0
    while pos < len(blob):
        code, pos = decode_ber(blob, pos)
        if code == 0 and pos == len(blob):
            # Terminator command
            cmds.append({"code": 0, "indent": 0, "string": b"", "params": [], "terminal": True})
            break
        indent, pos = decode_ber(blob, pos)
        slen, pos = decode_ber(blob, pos)
        sbytes = blob[pos : pos + slen]
        pos += slen
        pcount, pos = decode_ber(blob, pos)
        params: list[int] = []
        for _ in range(pcount):
            pval, pos = decode_ber(blob, pos)
            params.append(pval)
        cmds.append(
            {
                "code": code,
                "indent": indent,
                "string": sbytes,
                "params": params,
                "terminal": False,
            }
        )
    return cmds


def serialize_event_commands(cmds: list[dict[str, Any]]) -> bytes:
    out = bytearray()
    for cmd in cmds:
        if cmd.get("terminal"):
            out.append(0)
            continue
        out.extend(encode_ber(cmd["code"]))
        out.extend(encode_ber(cmd["indent"]))
        sbytes = bytes(cmd["string"])
        out.extend(encode_ber(len(sbytes)))
        out.extend(sbytes)
        params = cmd["params"]
        out.extend(encode_ber(len(params)))
        for pval in params:
            out.extend(encode_ber(pval))
    return bytes(out)


# ---------------------------------------------------------------------------
# String extraction / patching for .ldb, .lmt, .lmu
# ---------------------------------------------------------------------------

# Event command streams inside LCF structures:
# - Ldb CommonEvents (root 25): record chunk 22
# - Ldb Troops (root 18) -> Pages (rec chunk 11) -> Page EventCommands (rec chunk 21)
# - Lmu Events (root 81) -> Pages (rec chunk 5) -> Page EventCommands (rec chunk 52)
# Flat string fields vary by record type, so we only treat text chunks with valid
# decodable strings and also allow targeting explicit command streams vs record fields.
_LDB_ROOT_ARRAYS = frozenset({11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 23, 24, 25, 29, 30, 31})
_LDB_ROOT_CHUNKS = frozenset({21, 22})


def _looks_like_text(raw: bytes, encoding: str, *, jp_only: bool) -> str | None:
    if not raw or b"\x00" in raw:
        return None
    try:
        decoded = raw.decode(encoding)
    except UnicodeDecodeError:
        return None
    if any(ord(ch) < 0x20 and ch not in "\r\n\t" for ch in decoded):
        return None
    if jp_only and not JP_RE.search(decoded):
        return None
    return decoded


def _walk_record_strings(
    chunks: list[tuple[int, bytes]],
    prefix: str,
    rel_file: str,
    encoding: str,
    jp_only: bool,
    event_chunk_ids: set[int],
    nested_array_chunk_ids: dict[int, set[int]],
    out: list[dict[str, Any]],
) -> None:
    for cid, payload in chunks:
        if cid in event_chunk_ids:
            try:
                cmds = parse_event_commands(payload)
            except ValueError:
                continue
            for idx, cmd in enumerate(cmds):
                if cmd["code"] not in TEXT_EVENT_CODES or not cmd["string"]:
                    continue
                txt = _looks_like_text(cmd["string"], encoding, jp_only=jp_only)
                if txt is not None:
                    out.append(
                        {
                            "id": f"{rel_file}:{prefix}/ev#{cid}@{idx}",
                            "file": rel_file,
                            "kind": "event_command",
                            "code": cmd["code"],
                            "text": txt,
                        }
                    )
        elif cid in nested_array_chunk_ids:
            try:
                sub_recs = decode_array_records(payload)
            except ValueError:
                continue
            sub_ev = nested_array_chunk_ids[cid]
            for sub_id, sub_chunks in sub_recs:
                _walk_record_strings(
                    sub_chunks,
                    f"{prefix}/arr#{cid}[{sub_id}]",
                    rel_file,
                    encoding,
                    jp_only,
                    sub_ev,
                    {},
                    out,
                )
        else:
            txt = _looks_like_text(payload, encoding, jp_only=jp_only)
            if txt is not None:
                out.append(
                    {
                        "id": f"{rel_file}:{prefix}/c#{cid}",
                        "file": rel_file,
                        "kind": "field",
                        "chunk_id": cid,
                        "text": txt,
                    }
                )


def _patch_record_strings(
    chunks: list[tuple[int, bytes]],
    prefix: str,
    rel_file: str,
    encoding: str,
    translations: dict[str, str],
    event_chunk_ids: set[int],
    nested_array_chunk_ids: dict[int, set[int]],
) -> tuple[list[tuple[int, bytes]], int]:
    new_chunks: list[tuple[int, bytes]] = []
    replaced = 0
    for cid, payload in chunks:
        if cid in event_chunk_ids:
            try:
                cmds = parse_event_commands(payload)
            except ValueError:
                new_chunks.append((cid, payload))
                continue
            changed = False
            for idx, cmd in enumerate(cmds):
                uid = f"{rel_file}:{prefix}/ev#{cid}@{idx}"
                if uid in translations:
                    cmd["string"] = translations[uid].encode(encoding, errors="replace")
                    changed = True
                    replaced += 1
            new_chunks.append((cid, serialize_event_commands(cmds) if changed else payload))
        elif cid in nested_array_chunk_ids:
            try:
                sub_recs = decode_array_records(payload)
            except ValueError:
                new_chunks.append((cid, payload))
                continue
            sub_ev = nested_array_chunk_ids[cid]
            new_sub: list[tuple[int, list[tuple[int, bytes]]]] = []
            sub_changed = False
            for sub_id, sub_chunks in sub_recs:
                patched_sub, cnt = _patch_record_strings(
                    sub_chunks,
                    f"{prefix}/arr#{cid}[{sub_id}]",
                    rel_file,
                    encoding,
                    translations,
                    sub_ev,
                    {},
                )
                new_sub.append((sub_id, patched_sub))
                if cnt:
                    sub_changed = True
                    replaced += cnt
            new_chunks.append((cid, encode_array_records(new_sub) if sub_changed else payload))
        else:
            uid = f"{rel_file}:{prefix}/c#{cid}"
            if uid in translations:
                new_chunks.append((cid, translations[uid].encode(encoding, errors="replace")))
                replaced += 1
            else:
                new_chunks.append((cid, payload))
    return new_chunks, replaced


def extract_lcf_strings(
    data: bytes,
    rel_file: str,
    *,
    encoding: str = "cp932",
    jp_only: bool = True,
) -> list[dict[str, Any]]:
    """Extract translatable fields and event-command strings from ``.ldb`` / ``.lmt`` / ``.lmu`` bytes."""
    sig, body_off = read_lcf_header(data)
    root_chunks = decode_chunks(data[body_off:])
    units: list[dict[str, Any]] = []

    if sig == "LcfDataBase":
        for rcid, rpayload in root_chunks:
            if rcid in _LDB_ROOT_ARRAYS:
                recs = decode_array_records(rpayload)
                ev_ids = {22} if rcid == 25 else set()
                nested = {11: {21}} if rcid == 18 else {}
                for rec_id, rec_chunks in recs:
                    _walk_record_strings(
                        rec_chunks, f"r#{rcid}[{rec_id}]", rel_file, encoding, jp_only, ev_ids, nested, units
                    )
            elif rcid in _LDB_ROOT_CHUNKS:
                sub = decode_chunks(rpayload)
                _walk_record_strings(sub, f"r#{rcid}", rel_file, encoding, jp_only, set(), {}, units)
    elif sig == "LcfMapUnit":
        for rcid, rpayload in root_chunks:
            if rcid == 81:
                recs = decode_array_records(rpayload)
                for rec_id, rec_chunks in recs:
                    _walk_record_strings(
                        rec_chunks,
                        f"r#{rcid}[{rec_id}]",
                        rel_file,
                        encoding,
                        jp_only,
                        set(),
                        {5: {52}},
                        units,
                    )
    elif sig == "LcfMapTree":
        for rcid, rpayload in root_chunks:
            if rcid == 1:
                # LcfMapTree root chunk 1 is a record array of maps without nested events
                recs = decode_array_records(rpayload)
                for rec_id, rec_chunks in recs:
                    _walk_record_strings(rec_chunks, f"r#{rcid}[{rec_id}]", rel_file, encoding, jp_only, set(), {}, units)
    else:
        raise ValueError(f"Unsupported LCF signature: {sig!r}")
    return units


def patch_lcf_bytes(
    data: bytes,
    rel_file: str,
    translations: dict[str, str],
    *,
    encoding: str = "cp932",
) -> tuple[bytes, int]:
    """Apply translations keyed by ``extract_lcf_strings`` IDs to LCF binary bytes."""
    sig, body_off = read_lcf_header(data)
    root_chunks = decode_chunks(data[body_off:])
    out_root: list[tuple[int, bytes]] = []
    replaced = 0

    for rcid, rpayload in root_chunks:
        if sig == "LcfDataBase" and rcid in _LDB_ROOT_ARRAYS:
            recs = decode_array_records(rpayload)
            ev_ids = {22} if rcid == 25 else set()
            nested = {11: {21}} if rcid == 18 else {}
            new_recs = []
            changed = False
            for rec_id, rec_chunks in recs:
                patched_rec, cnt = _patch_record_strings(
                    rec_chunks, f"r#{rcid}[{rec_id}]", rel_file, encoding, translations, ev_ids, nested
                )
                new_recs.append((rec_id, patched_rec))
                if cnt:
                    changed = True
                    replaced += cnt
            out_root.append((rcid, encode_array_records(new_recs) if changed else rpayload))
        elif sig == "LcfDataBase" and rcid in _LDB_ROOT_CHUNKS:
            sub = decode_chunks(rpayload)
            patched_sub, cnt = _patch_record_strings(sub, f"r#{rcid}", rel_file, encoding, translations, set(), {})
            replaced += cnt
            out_root.append((rcid, encode_chunks(patched_sub) if cnt else rpayload))
        elif sig == "LcfMapUnit" and rcid == 81:
            recs = decode_array_records(rpayload)
            new_recs = []
            changed = False
            for rec_id, rec_chunks in recs:
                patched_rec, cnt = _patch_record_strings(
                    rec_chunks, f"r#{rcid}[{rec_id}]", rel_file, encoding, translations, set(), {5: {52}}
                )
                new_recs.append((rec_id, patched_rec))
                if cnt:
                    changed = True
                    replaced += cnt
            out_root.append((rcid, encode_array_records(new_recs) if changed else rpayload))
        elif sig == "LcfMapTree" and rcid == 1:
            recs = decode_array_records(rpayload)
            new_recs = []
            changed = False
            for rec_id, rec_chunks in recs:
                patched_rec, cnt = _patch_record_strings(
                    rec_chunks, f"r#{rcid}[{rec_id}]", rel_file, encoding, translations, set(), {}
                )
                new_recs.append((rec_id, patched_rec))
                if cnt:
                    changed = True
                    replaced += cnt
            out_root.append((rcid, encode_array_records(new_recs) if changed else rpayload))
        else:
            out_root.append((rcid, rpayload))

    sig_bytes = sig.encode("ascii")
    # Preserve exact non-root suffix/terminator byte behavior cleanly
    rebuilt = encode_ber(len(sig_bytes)) + sig_bytes + encode_chunks(out_root)
    return rebuilt, replaced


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


def _iter_lcf_files(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    out: list[Path] = []
    for ext in ("*.ldb", "*.lmt", "*.lmu"):
        out.extend(sorted(target.glob(ext)))
    return out


def _cmd_inspect(args: argparse.Namespace) -> int:
    files = _iter_lcf_files(Path(args.target).resolve())
    summary = []
    for f in files:
        blob = f.read_bytes()
        sig, body_off = read_lcf_header(blob)
        chunks = decode_chunks(blob[body_off:])
        summary.append({"file": f.name, "signature": sig, "root_chunks": [cid for cid, _ in chunks]})
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    root = Path(args.target).resolve()
    files = _iter_lcf_files(root)
    base = root.parent if root.is_file() else root
    units: list[dict[str, Any]] = []
    for path in files:
        rel = path.relative_to(base).as_posix()
        units.extend(
            extract_lcf_strings(
                path.read_bytes(),
                rel,
                encoding=args.encoding,
                jp_only=not args.all_strings,
            )
        )
    _atomic_write_bytes(Path(args.output), (json.dumps(units, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    print(f"Extracted {len(units)} LCF units to {args.output}")
    return 0


def _cmd_patch(args: argparse.Namespace) -> int:
    root = Path(args.target).resolve()
    files = _iter_lcf_files(root)
    base = root.parent if root.is_file() else root
    translations = _load_translations(Path(args.translations))
    total = 0
    for path in files:
        rel = path.relative_to(base).as_posix()
        patched, count = patch_lcf_bytes(path.read_bytes(), rel, translations, encoding=args.encoding)
        if count:
            _atomic_write_bytes(path, patched)
            total += count
    print(f"Applied {total} LCF replacements under {root}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="RPG Maker 2000/2003 LCF (.ldb/.lmt/.lmu) helper.")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("inspect", help="Inspect LCF signatures and root chunk IDs.")
    sp.add_argument("target")
    sp.set_defaults(func=_cmd_inspect)

    sp = sub.add_parser("extract", help="Extract LCF strings and message event commands to JSON.")
    sp.add_argument("target")
    sp.add_argument("output")
    sp.add_argument("--encoding", default="cp932")
    sp.add_argument("--all", dest="all_strings", action="store_true")
    sp.set_defaults(func=_cmd_extract)

    sp = sub.add_parser("patch", help="Patch translated JSON back into LCF files.")
    sp.add_argument("target")
    sp.add_argument("translations")
    sp.add_argument("--encoding", default="cp932")
    sp.set_defaults(func=_cmd_patch)
    return p


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
