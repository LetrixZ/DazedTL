"""Explore keeper entry point, run as its own detached process by
translation.explore.begin as a script path (python -I ignores PYTHONPATH,
so this file puts the backend folder on sys.path itself):
_session_main.py EXE ROOT SESSION_DIR PROBE_DIR. The game runs on a hidden
desktop owned by this process, so ending the keeper ends the game."""

from __future__ import annotations

import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 4:
        print("usage: _session_main EXE ROOT SESSION_DIR PROBE_DIR", file=sys.stderr)
        return 2
    from dazedtl.game_launch import live_tour

    exe, root, session_dir, probe_dir = args
    try:
        result = live_tour(
            exe,
            root,
            session_dir,
            probe_dir=probe_dir,
            progress=lambda message: print(message, flush=True),
        )
    except Exception:
        try:
            Path(session_dir, "keeper-error.txt").write_text(
                traceback.format_exc(), encoding="utf-8"
            )
        except OSError:
            pass
        raise
    print(f"explore keeper finished: {result.get('outcome')}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
