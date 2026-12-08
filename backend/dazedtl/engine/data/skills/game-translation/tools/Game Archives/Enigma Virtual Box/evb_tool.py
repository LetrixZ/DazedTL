"""Detect and unpack Enigma Virtual Box (EVB) self-contained executables.

Many indie Japanese Unity, Wolf RPG, and RPG Maker releases are wrapped in a
single Enigma Virtual Box ``.exe`` that embeds ``*_Data/`` or ``Data/`` inside
an ``EVB\\0`` payload. Unpacking exposes the inner files for DazedTL's census
and engine tools.

Subcommands:
    detect <exe_path>
    unpack <exe_path> --out <out_dir> [--evbunpack <exe_or_cmd>]
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

EVB_MAGIC = b"EVB\x00"


def _ensure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "buffer") and getattr(sys.stdout, "encoding", "").lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "buffer") and getattr(sys.stderr, "encoding", "").lower() != "utf-8":
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


def find_evb_magic(data: bytes) -> int | None:
    """Return the byte offset of the first ``EVB\\0`` header in *data*, or None."""
    if not data.startswith(b"MZ"):
        return None
    pos = data.find(EVB_MAGIC, 0x40)
    return pos if pos >= 0 else None


def find_evbunpack(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    which = shutil.which("evbunpack")
    if which:
        return which
    raise RuntimeError(
        "evbunpack is required to unpack Enigma Virtual Box archives. "
        "Install it with: pip install evbunpack (see tools/THIRD-PARTY.md)."
    )


def cmd_detect(args: argparse.Namespace) -> int:
    exe_path = Path(args.exe_path).resolve()
    if not exe_path.is_file():
        raise FileNotFoundError(f"Executable not found: {exe_path}")
    offset = find_evb_magic(exe_path.read_bytes())
    payload = {
        "exe": str(exe_path),
        "is_evb": offset is not None,
        "evb_offset": offset,
    }
    print(json.dumps(payload, indent=2))
    return 0


def cmd_unpack(args: argparse.Namespace) -> int:
    exe_path = Path(args.exe_path).resolve()
    out_dir = Path(args.out).resolve()
    if not exe_path.is_file():
        raise FileNotFoundError(f"Executable not found: {exe_path}")
    if find_evb_magic(exe_path.read_bytes()) is None:
        raise ValueError(f"{exe_path.name} does not contain an EVB\\0 header.")
    tool = find_evbunpack(args.evbunpack)
    out_dir.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [tool, str(exe_path), str(out_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"evbunpack failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")
    print(f"Unpacked {exe_path.name} -> {out_dir}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_det = sub.add_parser("detect", help="Check whether an executable contains an EVB\\0 payload")
    p_det.add_argument("exe_path")
    p_unp = sub.add_parser("unpack", help="Unpack an EVB-wrapped executable via evbunpack")
    p_unp.add_argument("exe_path")
    p_unp.add_argument("--out", required=True)
    p_unp.add_argument("--evbunpack", help="Path to evbunpack executable")
    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    if args.command == "detect":
        return cmd_detect(args)
    if args.command == "unpack":
        return cmd_unpack(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
