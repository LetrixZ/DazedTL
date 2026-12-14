"""Declarative interactive tour schema and platform-agnostic step runner."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from dazedtl import system

STEP_ACTIONS = (
    "wait",
    "shot",
    "click",
    "key",
    "wheel",
    "cdp",
    "probe_click",
    "probe_advance",
)
DEFAULT_TIMEOUT_SECONDS = 180.0
POLL_STEP = 0.1


def _validate_probe_timeout(step: dict[str, Any], idx: int) -> None:
    try:
        timeout_ms = int(step.get("timeout_ms", 30000))
    except TypeError, ValueError:
        raise ValueError(f"Tour step #{idx} timeout_ms must be an integer.") from None
    if not 100 <= timeout_ms <= 120000:
        raise ValueError(f"Tour step #{idx} timeout_ms out of range: {timeout_ms}")


def validate_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate a declarative ``tour.json`` step list (v1)."""
    if not isinstance(steps, list) or not steps:
        raise ValueError("Tour steps must be a non-empty list.")
    validated: list[dict[str, Any]] = []
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            raise ValueError(f"Tour step #{idx} must be an object.")
        do = step.get("do")
        if do not in STEP_ACTIONS:
            raise ValueError(f"Tour step #{idx} has unsupported action {do!r}.")
        if do == "wait":
            ms = int(step.get("ms", 0))
            if ms < 0 or ms > 60_000:
                raise ValueError(f"Tour step #{idx} wait ms out of range: {ms}")
        elif do == "shot":
            sid = step.get("id")
            if not isinstance(sid, str) or not sid.strip():
                raise ValueError(
                    f"Tour step #{idx} shot requires a non-empty string 'id'."
                )
        elif do == "click":
            if "x" not in step or "y" not in step:
                raise ValueError(f"Tour step #{idx} click requires 'x' and 'y'.")
            unit = step.get("unit", "px")
            if unit not in ("px", "ratio"):
                raise ValueError(
                    f"Tour step #{idx} click unit must be 'px' or 'ratio'."
                )
            button = step.get("button", "left")
            if button not in ("left", "right", "middle"):
                raise ValueError(f"Tour step #{idx} click button invalid: {button!r}")
        elif do == "key":
            if not isinstance(step.get("key"), str) or not step["key"].strip():
                raise ValueError(f"Tour step #{idx} key requires a non-empty 'key'.")
        elif do == "wheel":
            if "x" not in step or "y" not in step or "notches" not in step:
                raise ValueError(
                    f"Tour step #{idx} wheel requires 'x', 'y', and 'notches'."
                )
        elif do == "probe_click":
            has_path = isinstance(step.get("path"), str) and bool(step["path"].strip())
            has_text = isinstance(step.get("text"), str) and bool(step["text"].strip())
            if has_path == has_text:
                raise ValueError(
                    f"Tour step #{idx} probe_click requires exactly one of 'path' or 'text'."
                )
            _validate_probe_timeout(step, idx)
        elif do == "probe_advance":
            _validate_probe_timeout(step, idx)
        elif do == "cdp":
            if not isinstance(step.get("expr"), str) or not step["expr"].strip():
                raise ValueError(f"Tour step #{idx} cdp requires a non-empty 'expr'.")
        validated.append(dict(step))
    return validated


def _resolve_xy(step: dict[str, Any], width: int, height: int) -> tuple[int, int]:
    unit = step.get("unit", "px")
    x, y = float(step["x"]), float(step["y"])
    if unit == "ratio":
        return max(0, min(width - 1, round(x * width))), max(
            0, min(height - 1, round(y * height))
        )
    return max(0, min(width - 1, round(x))), max(0, min(height - 1, round(y)))


def _sleep_checked(seconds: float, stopped, deadline: float) -> None:
    end = min(deadline, time.monotonic() + max(0.0, seconds))
    while True:
        if stopped():
            raise InterruptedError("Visual QA tour stopped at your request.")
        now = time.monotonic()
        if now >= deadline:
            raise TimeoutError("Visual QA tour exceeded total timeout.")
        left = end - now
        if left <= 0:
            return
        time.sleep(min(POLL_STEP, left))


def _trigger_probe(
    probe_dir: Path,
    shot_id: str,
    timeout: float = 2.0,
    *,
    stopped=lambda: False,
    deadline: float | None = None,
) -> bool:
    """Write ``probe-req.txt`` and wait briefly for an injected probe to ack."""
    probe_dir.mkdir(parents=True, exist_ok=True)
    req = probe_dir / "probe-req.txt"
    ack = probe_dir / "probe-ack.txt"
    system.unlink(ack, missing_ok=True)
    system.write_text(req, shot_id)
    end = time.monotonic() + max(0.0, timeout)
    if deadline is not None:
        end = min(end, deadline)
    while time.monotonic() < end:
        if stopped():
            raise InterruptedError("Visual QA tour stopped at your request.")
        if ack.is_file():
            try:
                if ack.read_text(encoding="utf-8", errors="replace").strip() == shot_id:
                    return True
            except OSError:
                pass
        time.sleep(0.05)
    return False


def _probe_action(
    probe_dir: Path,
    action_id: str,
    verb: str,
    arg: str,
    timeout_s: float,
    stopped,
    deadline: float,
) -> tuple[str, str]:
    probe_dir.mkdir(parents=True, exist_ok=True)
    ack = probe_dir / "action-ack.txt"
    system.unlink(ack, missing_ok=True)
    system.write_text(probe_dir / "action.txt", f"{action_id}\t{verb}\t{arg}")
    end = min(time.monotonic() + timeout_s, deadline)
    while time.monotonic() < end:
        if stopped():
            raise InterruptedError("Visual QA tour stopped at your request.")
        if ack.is_file():
            try:
                parts = (
                    ack.read_text(encoding="utf-8", errors="replace")
                    .strip()
                    .split("\t")
                )
            except OSError:
                parts = []
            if parts and parts[0] == action_id:
                status = parts[1] if len(parts) > 1 else "err"
                return status, "\t".join(parts[2:])
        time.sleep(0.05)
    return "timeout", ""


def run_tour(
    desktop: Any,
    window: Any,
    steps: list[dict[str, Any]],
    out_dir: str | Path,
    stopped=lambda: False,
    progress=lambda _msg: None,
    *,
    cdp: Any = None,
    probe_dir: str | Path | None = None,
    probe_timeout: float = 2.0,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Execute validated tour *steps* against *window* on *desktop*."""
    validated = validate_steps(steps)
    out = Path(out_dir)
    captures_dir = out / "captures"
    captures_dir.mkdir(parents=True, exist_ok=True)
    probe_path = Path(probe_dir) if probe_dir else None

    started = time.monotonic()
    deadline = started + timeout
    shots: list[dict[str, Any]] = []
    step_log: list[dict[str, Any]] = []
    probe_requested = 0
    probe_acked = 0
    probe_timed_out: list[str] = []
    probe_actions: dict[str, Any] = {"requested": 0, "acked": 0, "failed": []}

    for idx, step in enumerate(validated):
        if stopped():
            raise InterruptedError("Visual QA tour stopped at your request.")
        if time.monotonic() >= deadline:
            raise TimeoutError("Visual QA tour exceeded total timeout.")

        do = step["do"]
        entry: dict[str, Any] = {
            "index": idx,
            "do": do,
            "at": round(time.monotonic() - started, 2),
        }
        try:
            width, height = desktop.client_rect(window)
            entry["client_size"] = [width, height]
            if do == "wait":
                _sleep_checked(int(step.get("ms", 0)) / 1000.0, stopped, deadline)
            elif do == "click":
                px, py = _resolve_xy(step, width, height)
                desktop.send_click(window, px, py, str(step.get("button", "left")))
                entry["xy"] = [px, py]
                _sleep_checked(
                    int(step.get("settle_ms", 450)) / 1000.0, stopped, deadline
                )
            elif do == "key":
                times = max(1, int(step.get("times", 1)))
                delay_s = int(step.get("delay_ms", 350)) / 1000.0
                for _ in range(times):
                    desktop.send_key(window, str(step["key"]))
                    _sleep_checked(delay_s, stopped, deadline)
            elif do == "wheel":
                px, py = _resolve_xy(step, width, height)
                desktop.send_wheel(window, px, py, int(step["notches"]))
                entry["xy"] = [px, py]
                _sleep_checked(
                    int(step.get("settle_ms", 500)) / 1000.0, stopped, deadline
                )
            elif do in ("probe_click", "probe_advance"):
                if do == "probe_click":
                    verb = "click_path" if step.get("path") else "click_text"
                    arg = str(step.get("path") or step.get("text") or "")
                else:
                    verb, arg = "advance", ""
                action_id = f"step{idx}-{int(time.monotonic() * 1000) % 100000000}"
                timeout_s = int(step.get("timeout_ms", 30000)) / 1000.0
                probe_actions["requested"] += 1
                if probe_path is None:
                    status, detail = "no-probe", ""
                else:
                    status, detail = _probe_action(
                        probe_path, action_id, verb, arg, timeout_s, stopped, deadline
                    )
                entry["probe_action"] = {
                    "id": action_id,
                    "verb": verb,
                    "arg": arg,
                    "status": status,
                    "detail": detail,
                }
                if status == "ok":
                    probe_actions["acked"] += 1
                else:
                    probe_actions["failed"].append(action_id)
                    entry["error"] = f"probe action {verb} {status}" + (
                        f": {detail}" if detail else ""
                    )
                _sleep_checked(
                    int(step.get("settle_ms", 450)) / 1000.0, stopped, deadline
                )
            elif do == "cdp":
                if cdp is not None:
                    entry["cdp_result"] = cdp.evaluate(step["expr"])
                else:
                    entry["skipped"] = "no active CDP connection"
            elif do == "shot":
                shot_id = str(step["id"]).strip()
                label = str(step.get("label") or shot_id)
                progress(f"Capturing {label}")
                img = desktop.capture_client(window)
                if img is None:
                    entry["error"] = "capture_client returned None"
                else:
                    safe_name = (
                        "".join(c if c.isalnum() or c in "-_" else "_" for c in shot_id)
                        + ".png"
                    )
                    png_path = captures_dir / safe_name
                    img.save(png_path, "PNG")
                    shot_info = {
                        "id": shot_id,
                        "label": label,
                        "file": safe_name,
                        "path": str(png_path),
                        "width": img.width,
                        "height": img.height,
                    }
                    shots.append(shot_info)
                    entry["shot"] = safe_name
                if cdp is not None:
                    cdp.collect_screen(shot_id)
                elif probe_path is not None:
                    probe_requested += 1
                    acked = _trigger_probe(
                        probe_path,
                        shot_id,
                        timeout=probe_timeout,
                        stopped=stopped,
                        deadline=deadline,
                    )
                    entry["probe_acked"] = acked
                    if acked:
                        probe_acked += 1
                    else:
                        probe_timed_out.append(shot_id)
        except InterruptedError, TimeoutError:
            raise
        except (OSError, ValueError, RuntimeError, ConnectionError) as exc:
            entry["error"] = str(exc)
        step_log.append(entry)

    if cdp is not None and probe_path is not None:
        cdp.write_tsv(probe_path)

    log_payload: dict[str, Any] = {
        "steps": step_log,
        "shots": shots,
        "duration_seconds": round(time.monotonic() - started, 2),
    }
    if probe_path is not None and cdp is None:
        log_payload["probe"] = {
            "requested": probe_requested,
            "acked": probe_acked,
            "timed_out": probe_timed_out,
        }
    if probe_actions["requested"]:
        log_payload["probe_actions"] = probe_actions
    system.write_text(
        out / "tour-log.json", json.dumps(log_payload, indent=2, ensure_ascii=False)
    )
    return log_payload
