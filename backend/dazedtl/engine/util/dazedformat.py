"""Bundled JSON formatter (dazedformat).

Normalises all .json files in a directory tree by round-tripping them
through json.load / json.dump with indent=4, which ensures consistent
formatting before importing into files/.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import json
import os
from pathlib import Path
from typing import Callable

_PARALLEL_FILES = 16
_PARALLEL_BYTES = 1_048_576
_WORKERS = min(8, os.cpu_count() or 1)


def _format_one(fp: Path) -> tuple[Path, str | None]:
    """Format a single JSON file in-place, returning (path, error_or_none)."""
    try:
        original = fp.read_bytes()
        data = json.loads(original.decode("utf-8-sig"))
        pretty = json.dumps(data, indent=4, ensure_ascii=False).encode("utf-8")
        # Compare and write bytes: universal-newline reads hide CRLF,
        # and platform text writes can reintroduce it on Windows.
        if pretty != original:
            fp.write_bytes(pretty)
        return fp, None
    except Exception as exc:
        return fp, f"Error in {fp}: {exc}"


def format_json_files(
    directory: str | Path,
    log: Callable[[str], None] | None = None,
) -> tuple[int, list[str]]:
    """Format every .json file found under *directory* in-place.

    Files are written as UTF-8 with LF on every platform, like translated JSON
    and fitting output, and a file that is already formatted but has CRLF or CR
    endings is rewritten too, so Apply never shows whole-file line-ending diffs.

    Returns (formatted_count, error_list).
    """
    directory = Path(directory)
    paths = sorted(
        Path(root) / name
        for root, _, files in os.walk(directory)
        for name in files
        if name.lower().endswith(".json")
    )
    if not paths:
        return 0, []

    total_bytes = 0
    if len(paths) >= _PARALLEL_FILES:
        for fp in paths:
            try:
                total_bytes += fp.stat().st_size
            except OSError:
                pass
            if total_bytes >= _PARALLEL_BYTES:
                break

    results: list[tuple[Path, str | None]]
    if len(paths) >= _PARALLEL_FILES and total_bytes >= _PARALLEL_BYTES:
        try:
            with ProcessPoolExecutor(max_workers=_WORKERS) as pool:
                results = list(pool.map(_format_one, paths))
        except (OSError, PermissionError):
            with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
                results = list(pool.map(_format_one, paths))
    else:
        results = [_format_one(fp) for fp in paths]

    formatted = 0
    errors: list[str] = []
    for fp, error in results:
        if error is None:
            formatted += 1
            if log:
                log(f"  Formatted: {fp.relative_to(directory)}")
        else:
            errors.append(error)
            if log:
                log(f"  ⚠  {error}")

    return formatted, errors
