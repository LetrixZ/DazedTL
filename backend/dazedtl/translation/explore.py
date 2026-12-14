"""Persistent Unity Mono explore sessions for Assistant-led playtesting.

A session copies the game (screen-proof rules), installs the copy-only
probe, snapshots external saves, and launches a detached keeper
(game_launch.live_tour) that keeps the game open on a hidden desktop while
the agent drives it one command at a time through files in the session
directory. Successful steps accumulate into the project's replay tour
(`.dazedtl/screen-proof/explore-tour.json`) and notes into
`explore-notes.md` as they happen, so an interrupted session keeps what it
learned. Ending a session stops the keeper and restores the saves.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from dazedtl import system
from dazedtl.game_launch._saves import SaveGuard

from . import launch_check, screen_proof, screen_proof_drivers

ALLOWED_COMMANDS = (
    "snapshot",
    "shot",
    "click",
    "choose",
    "advance",
    "set",
    "key",
    "wheel",
    "wait",
    "click_xy",
    "lists",
)
READY_TIMEOUT_SECONDS = 90.0


def _explore_root(workspace: str | Path) -> Path:
    return Path(workspace) / "screen-proof" / "explore"


def _session_dir(workspace: str | Path, session_id: str) -> Path:
    if not session_id or not session_id.replace("-", "").isalnum():
        raise ValueError(f"bad explore session id: {session_id!r}")
    root = _explore_root(workspace).resolve()
    folder = (root / session_id).resolve()
    if folder.parent != root:
        raise ValueError(f"bad explore session id: {session_id!r}")
    return folder


def _lines(path: Path) -> list[str]:
    if not path.is_file():
        return []
    return system.read_text(path).splitlines()


def _append_line(path: Path, line: str) -> None:
    text = system.read_text(path) if path.is_file() else ""
    system.write_text(path, text + line + "\n")


def _load_record(workspace: str | Path, session_id: str) -> dict[str, Any]:
    folder = _session_dir(workspace, session_id)
    record_file = folder / "session.json"
    if not record_file.is_file():
        raise ValueError(f"no explore session {session_id!r}")
    record = json.loads(system.read_text(record_file))
    if not isinstance(record, dict):
        raise ValueError(f"corrupt explore session {session_id!r}")
    return record


def _save_record(record: dict[str, Any]) -> None:
    system.write_json(Path(record["session_dir"]) / "session.json", record)


def _heartbeat(session_dir: Path) -> dict[str, Any]:
    path = session_dir / "heartbeat.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(system.read_text(path))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _artifacts(source: str | Path) -> tuple[Path, Path]:
    folder = Path(source) / ".dazedtl" / "screen-proof"
    return folder / "explore-tour.json", folder / "explore-notes.md"


def _kill_keeper(pid: Any) -> None:
    if not isinstance(pid, int) or pid <= 0:
        return
    if os.name == "nt":
        system.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        system.run(
            ["kill", "-KILL", f"-{pid}"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def begin(
    workspace: str | Path,
    project_id: str,
    source: str | Path,
    executable: str | None = None,
    *,
    paths: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Copy *source*, install the probe, and start its explore keeper."""
    source_path = Path(source)
    prog_rel = launch_check.choose(source_path, executable)
    detected = screen_proof_drivers.detect_copy_engine(source_path, prog_rel)
    if detected not in ("unity-mono", "unity-il2cpp"):
        raise ValueError(
            f"explore sessions support Unity Mono or IL2CPP copies only (detected: {detected!r})."
        )
    info = screen_proof.begin(
        workspace, project_id, source_path, "build", prog_rel, paths
    )
    copy_root = Path(info["path"])
    inst = screen_proof_drivers.install_copy_driver(
        copy_root, prog_rel, engine=detected
    )
    if not inst["installed"]:
        raise RuntimeError(f"explore probe install failed: {inst['why']}")
    saves = screen_proof_drivers.detect_save_targets(copy_root, detected, prog_rel)
    run_id = secrets.token_hex(6)
    backup_dir = SaveGuard.snapshot(
        workspace,
        project_id,
        run_id,
        paths=saves.get("paths") or [],
        registry_keys=saves.get("registry") or [],
    )
    session_id = secrets.token_hex(6)
    session_dir = _explore_root(workspace) / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    probe_dir = copy_root / "screen-proof"
    tour_path, notes_path = _artifacts(source_path)
    tour_path.parent.mkdir(parents=True, exist_ok=True)
    system.write_text(tour_path, "[]\n")
    if notes_path.is_file():
        _append_line(notes_path, f"\n## Explore session {session_id}")
    else:
        system.write_text(
            notes_path, f"# Play notes\n\n## Explore session {session_id}\n"
        )
    record: dict[str, Any] = {
        "session_id": session_id,
        "session_dir": str(session_dir),
        "source": str(source_path),
        "copy_root": str(copy_root),
        "exe": prog_rel,
        "probe_dir": str(probe_dir),
        "backup_dir": str(backup_dir),
        "keeper_pid": None,
        "mechanism": (inst.get("info") or {}).get("mechanism"),
        "state": "starting",
        "created_at": time.time(),
    }
    _save_record(record)
    backend_dir = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(backend_dir) + (os.pathsep + existing if existing else "")
    keeper = system.popen(
        [
            sys.executable,
            "-I",
            str(backend_dir / "dazedtl" / "game_launch" / "_session_main.py"),
            str(copy_root / prog_rel),
            str(copy_root),
            str(session_dir),
            str(probe_dir),
        ],
        env=env,
        group=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    record["keeper_pid"] = keeper.pid
    _save_record(record)
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    ready = False
    while time.monotonic() < deadline:
        if keeper.poll() is not None:
            break
        if (
            _heartbeat(session_dir).get("state") == "running"
            and (probe_dir / "probe-info.txt").is_file()
        ):
            ready = True
            break
        time.sleep(0.25)
    if not ready:
        _kill_keeper(keeper.pid)
        try:
            SaveGuard.restore(backup_dir)
        except OSError, RuntimeError, ValueError:
            pass
        record["state"] = "failed"
        _save_record(record)
        raise RuntimeError("explore keeper did not start (no probe heartbeat).")
    record["state"] = "running"
    _save_record(record)
    result = status(workspace, session_id)
    result["mechanism"] = record.get("mechanism")
    return result


def _labels_for(probe_dir: str | Path, snapshot_id: str) -> list[dict[str, str]]:
    path = Path(probe_dir) / "labels.tsv"
    if not snapshot_id or not path.is_file():
        return []
    lines = system.read_text(path).splitlines()
    if not lines:
        return []
    columns = lines[0].split("\t")
    rows: list[dict[str, str]] = []
    for line in lines[1:]:
        parts = line.split("\t")
        if not parts or parts[0] != snapshot_id:
            continue
        row = dict(zip(columns, parts, strict=False))
        kept = {
            key: row[key]
            for key in ("box", "x", "y", "width", "height", "truncated")
            if row.get(key)
        }
        kept["text"] = row.get("text", "")
        rows.append(kept)
        if len(rows) >= 200:
            break
    return rows


def _controls_for(probe_dir: str | Path, snapshot_id: str) -> list[dict[str, str]]:
    """Settable controls (input fields, toggles) the probe saw on that screen."""
    path = Path(probe_dir) / "controls.tsv"
    if not snapshot_id or not path.is_file():
        return []
    rows: list[dict[str, str]] = []
    for line in system.read_text(path).splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) < 5 or parts[0] != snapshot_id:
            continue
        rows.append(
            {
                "kind": parts[1],
                "path": parts[2],
                "value": parts[3],
                "active": parts[4],
            }
        )
        if len(rows) >= 100:
            break
    return rows


def _tour_step_for(cmd: dict[str, Any], resp: dict[str, Any]) -> dict[str, Any] | None:
    do = str(cmd.get("do", ""))
    if do in ("snapshot", "shot"):
        sid = resp.get("snapshot_id")
        return {"do": "shot", "id": sid} if sid else None
    if do in ("click", "choose"):
        if cmd.get("path"):
            return {"do": "probe_click", "path": cmd["path"]}
        return {"do": "probe_click", "text": cmd.get("text", "")}
    if do == "advance":
        return {"do": "probe_advance"}
    if do == "set":
        return {
            "do": "probe_set",
            "path": cmd.get("path", ""),
            "value": cmd.get("value", ""),
        }
    if do == "key":
        step: dict[str, Any] = {"do": "key", "key": cmd.get("key", "")}
        for key in ("times", "delay_ms"):
            if key in cmd:
                step[key] = cmd[key]
        return step
    if do == "click_xy":
        return {
            "do": "probe_click_at",
            "x": cmd.get("x", 0.5),
            "y": cmd.get("y", 0.5),
        }
    if do == "wheel":
        return {
            "do": "probe_scroll",
            "x": cmd.get("x", 0.5),
            "y": cmd.get("y", 0.5),
            "notches": cmd.get("notches", 1),
        }
    if do == "wait" and not cmd.get("text_contains") and not cmd.get("path_contains"):
        return {"do": "wait", "ms": cmd.get("ms", 0)}
    return None


def _succeeded(resp: dict[str, Any]) -> bool:
    if resp.get("error"):
        return False
    action = resp.get("action")
    if isinstance(action, dict) and action.get("status") not in (None, "ok"):
        return False
    return resp.get("wait_ok", True) is not False


def _append_tour_step(
    record: dict[str, Any], cmd: dict[str, Any], resp: dict[str, Any]
) -> None:
    step = _tour_step_for(cmd, resp)
    if step is None:
        return
    tour_path, _notes = _artifacts(record["source"])
    steps: list[Any] = []
    if tour_path.is_file():
        try:
            data = json.loads(system.read_text(tour_path))
            if isinstance(data, list):
                steps = data
        except ValueError:
            steps = []
    steps.append(step)
    system.write_json(tour_path, steps)


def step(
    workspace: str | Path, session_id: str, command: dict[str, Any]
) -> dict[str, Any]:
    """Send one command to the keeper and return its response with labels."""
    do = str(command.get("do", ""))
    if do not in ALLOWED_COMMANDS:
        raise ValueError(
            f"explore step do must be one of {ALLOWED_COMMANDS}; got {do!r}."
        )
    record = _load_record(workspace, session_id)
    if record.get("state") in ("ended", "failed"):
        raise ValueError(f"explore session {session_id} has ended.")
    session_dir = Path(record["session_dir"])
    commands_file = session_dir / "commands.jsonl"
    responses_file = session_dir / "responses.jsonl"
    seq = len(_lines(commands_file)) + 1
    cmd = {**command, "seq": seq}
    _append_line(commands_file, json.dumps(cmd, ensure_ascii=False))
    timeout_s = min(180.0, int(command.get("timeout_ms", 30000)) / 1000.0 + 60.0)
    deadline = time.monotonic() + timeout_s
    resp: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        for line in _lines(responses_file):
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("seq") == seq:
                resp = obj
        if resp is not None:
            break
        time.sleep(0.1)
    if resp is None:
        return {
            "seq": seq,
            "do": do,
            "error": "explore keeper did not answer in time",
            "heartbeat": _heartbeat(session_dir),
        }
    snapshot_id = resp.get("snapshot_id")
    if isinstance(snapshot_id, str) and snapshot_id:
        resp["labels"] = _labels_for(record.get("probe_dir", ""), snapshot_id)
        resp["controls"] = _controls_for(record.get("probe_dir", ""), snapshot_id)
    shot = resp.get("shot")
    if isinstance(shot, str) and shot:
        resp["shot_path"] = str(session_dir / shot)
    if _succeeded(resp):
        _append_tour_step(record, cmd, resp)
    return resp


def note(workspace: str | Path, session_id: str, text: str) -> dict[str, Any]:
    """Append one play-note line, tagged with the last step taken."""
    record = _load_record(workspace, session_id)
    session_dir = Path(record["session_dir"])
    seq = len(_lines(session_dir / "commands.jsonl"))
    _tour_path, notes_path = _artifacts(record["source"])
    notes_path.parent.mkdir(parents=True, exist_ok=True)
    _append_line(notes_path, f"- after step {seq}: {text}")
    return {"noted": True, "notes_path": str(notes_path), "after_step": seq}


def status(workspace: str | Path, session_id: str) -> dict[str, Any]:
    record = _load_record(workspace, session_id)
    session_dir = Path(record["session_dir"])
    heartbeat = _heartbeat(session_dir)
    age = None
    at = heartbeat.get("at")
    if isinstance(at, (int, float)):
        age = max(0.0, time.time() - float(at))
    tour_path, notes_path = _artifacts(record["source"])
    tour_steps = 0
    if tour_path.is_file():
        try:
            data = json.loads(system.read_text(tour_path))
            if isinstance(data, list):
                tour_steps = len(data)
        except ValueError:
            tour_steps = 0
    return {
        "session_id": session_id,
        "state": record.get("state"),
        "session_dir": str(session_dir),
        "copy_root": record.get("copy_root"),
        "keeper_pid": record.get("keeper_pid"),
        "mechanism": record.get("mechanism"),
        "heartbeat": heartbeat,
        "heartbeat_age_s": age,
        "keeper_alive": bool(
            heartbeat.get("state") == "running" and age is not None and age < 10
        ),
        "commands": len(_lines(session_dir / "commands.jsonl")),
        "tour_steps": tour_steps,
        "tour_path": str(tour_path),
        "notes_path": str(notes_path),
    }


def _wait_stopped(session_dir: Path, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _heartbeat(session_dir).get("state") == "stopped":
            return True
        time.sleep(0.2)
    return False


def end(
    workspace: str | Path, session_id: str, *, force: bool = False
) -> dict[str, Any]:
    """Stop the keeper (force if asked) and restore the saved saves."""
    record = _load_record(workspace, session_id)
    if record.get("state") == "ended":
        return status(workspace, session_id)
    session_dir = Path(record["session_dir"])
    if not force:
        seq = len(_lines(session_dir / "commands.jsonl")) + 1
        _append_line(
            session_dir / "commands.jsonl",
            json.dumps({"seq": seq, "do": "stop"}),
        )
        if not _wait_stopped(session_dir, 20.0):
            raise RuntimeError("explore keeper did not stop; retry end with force.")
    else:
        system.write_text(session_dir / "stop", "stop\n")
        if not _wait_stopped(session_dir, 5.0):
            _kill_keeper(record.get("keeper_pid"))
            time.sleep(1.0)
    restored = False
    backup_dir = record.get("backup_dir")
    if backup_dir:
        try:
            restored = bool(SaveGuard.restore(backup_dir))
        except OSError, RuntimeError, ValueError:
            restored = False
    record["state"] = "ended"
    _save_record(record)
    result = status(workspace, session_id)
    result["saves_restored"] = restored
    return result
