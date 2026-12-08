"""LiveMaker archive & LSB script bridge over ``pylivemaker`` (lmar / lmlsb / lmpatch).

Provides pure-Python extraction/injection helpers for ``lmlsb`` text CSVs and
invokes ``pylivemaker``'s CLI tools when installed (``pip install pylivemaker``).

Subcommands:
    inspect <game_dir>
    unpack <game_dir> --out <work_dir>
    extract <lsb_dir> --out <units.json>
    patch <lsb_dir> --translations <tl.json> --out <out_dir>
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

JP_RE = re.compile(r"[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]")


def _ensure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "buffer") and getattr(sys.stdout, "encoding", "").lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "buffer") and getattr(sys.stderr, "encoding", "").lower() != "utf-8":
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


def find_livemaker_archives(game_dir: Path) -> dict[str, Any]:
    """Locate LiveMaker ``.exe`` / ``.dat`` / ``.ext`` archives inside *game_dir*."""
    root = game_dir.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Game directory not found: {root}")
    archives = sorted(p.relative_to(root).as_posix() for p in root.glob("*.dat"))
    exes = sorted(p.relative_to(root).as_posix() for p in root.glob("*.exe"))
    ext_files = sorted(p.relative_to(root).as_posix() for p in root.glob("*.ext"))
    return {
        "game_dir": str(root),
        "executables": exes,
        "dat_archives": archives,
        "ext_archives": ext_files,
        "has_lmar": shutil.which("lmar") is not None,
        "has_lmlsb": shutil.which("lmlsb") is not None,
    }


def extract_lmlsb_csv_rows(csv_text: str, source_name: str) -> list[dict[str, Any]]:
    """Extract translatable JP rows from an ``lmlsb extractcsv`` export."""
    units: list[dict[str, Any]] = []
    reader = csv.DictReader(io.StringIO(csv_text))
    for idx, row in enumerate(reader):
        text = row.get("Text") or row.get("text") or row.get("Original") or ""
        if not text or not JP_RE.search(text):
            continue
        row_id = row.get("ID") or row.get("Id") or row.get("Command") or str(idx)
        units.append(
            {
                "id": f"{source_name}#{row_id}@{idx}",
                "file": source_name,
                "row": idx,
                "text": text,
                "speaker": row.get("Name") or row.get("Speaker") or None,
            }
        )
    return units


def apply_lmlsb_csv_rows(csv_text: str, source_name: str, translations: dict[str, str]) -> tuple[str, int]:
    """Apply ``translations`` keyed by ``extract_lmlsb_csv_rows`` IDs back into CSV."""
    buf_in = io.StringIO(csv_text)
    reader = csv.DictReader(buf_in)
    if not reader.fieldnames:
        return csv_text, 0
    fieldnames = list(reader.fieldnames)
    text_col = next((c for c in ("Text", "text", "Original") if c in fieldnames), None)
    if text_col is None:
        return csv_text, 0

    rows = list(reader)
    replaced = 0
    for idx, row in enumerate(rows):
        row_id = row.get("ID") or row.get("Id") or row.get("Command") or str(idx)
        uid = f"{source_name}#{row_id}@{idx}"
        if uid in translations:
            row[text_col] = translations[uid]
            replaced += 1

    buf_out = io.StringIO()
    writer = csv.DictWriter(buf_out, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf_out.getvalue(), replaced


def _require_tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"{name} not found on PATH. Install pylivemaker (pip install pylivemaker).")
    return found


def cmd_inspect(args: argparse.Namespace) -> int:
    print(json.dumps(find_livemaker_archives(Path(args.game_dir)), indent=2))
    return 0


def cmd_unpack(args: argparse.Namespace) -> int:
    lmar = _require_tool("lmar")
    info = find_livemaker_archives(Path(args.game_dir))
    root = Path(info["game_dir"])
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    targets = info["dat_archives"] or info["executables"]
    if not targets:
        raise FileNotFoundError(f"No LiveMaker .dat or .exe archives found in {root}")
    for rel in targets:
        dest = out_dir / Path(rel).stem
        dest.mkdir(parents=True, exist_ok=True)
        res = subprocess.run([lmar, "x", "-o", str(dest), str(root / rel)], capture_output=True, text=True, encoding="utf-8", check=False)
        if res.returncode != 0:
            raise RuntimeError(f"lmar failed on {rel}:\n{res.stdout}\n{res.stderr}")
    print(f"Unpacked {len(targets)} archive(s) -> {out_dir}")
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    lsb_dir = Path(args.lsb_dir).resolve()
    units: list[dict[str, Any]] = []
    for path in sorted(lsb_dir.rglob("*.csv")):
        rel = path.relative_to(lsb_dir).as_posix()
        units.extend(extract_lmlsb_csv_rows(path.read_text(encoding="utf-8-sig"), rel))
    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"version": 1, "units": units}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Extracted {len(units)} LiveMaker unit(s) -> {out_path}")
    return 0


def cmd_patch(args: argparse.Namespace) -> int:
    lsb_dir = Path(args.lsb_dir).resolve()
    out_dir = Path(args.out).resolve()
    tl = json.loads(Path(args.translations).resolve().read_text(encoding="utf-8-sig"))
    if not isinstance(tl, dict):
        raise ValueError("Translations JSON must be {unit_id: translated_text}.")
    total = 0
    for path in sorted(lsb_dir.rglob("*.csv")):
        rel = path.relative_to(lsb_dir).as_posix()
        updated, count = apply_lmlsb_csv_rows(path.read_text(encoding="utf-8-sig"), rel, tl)
        if count:
            dst = out_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(updated, encoding="utf-8")
            total += count
    print(f"Patched {total} LiveMaker CSV row(s) -> {out_dir}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_insp = sub.add_parser("inspect", help="Inspect LiveMaker archives and pylivemaker tools")
    p_insp.add_argument("game_dir")

    p_unp = sub.add_parser("unpack", help="Unpack LiveMaker archives via lmar")
    p_unp.add_argument("game_dir")
    p_unp.add_argument("--out", required=True)

    p_ext = sub.add_parser("extract", help="Extract JP units from lmlsb CSV exports")
    p_ext.add_argument("lsb_dir")
    p_ext.add_argument("--out", required=True)

    p_pat = sub.add_parser("patch", help="Apply translations to lmlsb CSV exports")
    p_pat.add_argument("lsb_dir")
    p_pat.add_argument("--translations", required=True)
    p_pat.add_argument("--out", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    if args.command == "inspect":
        return cmd_inspect(args)
    if args.command == "unpack":
        return cmd_unpack(args)
    if args.command == "extract":
        return cmd_extract(args)
    if args.command == "patch":
        return cmd_patch(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
