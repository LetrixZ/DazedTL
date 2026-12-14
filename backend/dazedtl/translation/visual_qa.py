"""Hybrid Visual QA for non-MV/MZ Assistant-led projects.

Owns ``.dazedtl/visual-qa/report.json`` and ``.dazedtl/visual-qa/captures/``
(already ignored by Git via ``GAME_TOOL_GITIGNORE_BLOCK``). Combines
``screen_proof`` isolated copies, ``SaveGuard`` external-save snapshots,
``game_launch.tour`` interactive input, optional CDP or copy-only Godot 4 /
Unity Mono probes, automated ``measure.analyze_capture`` checks, and assistant
vision findings.
"""

from __future__ import annotations

import contextlib
import hashlib
import secrets
import shutil
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from dazedtl import system
from dazedtl.storage import exclusive

from . import launch_check, screen_proof, screen_proof_drivers
from .files import RECORD_LIMIT, bound, project_path, read_json, unchanged

ACTION = "visual_qa_tour"
LABEL = "Visual QA"
FOLDER = ".dazedtl/visual-qa"
RECORD = FOLDER + "/report.json"
CAPTURES = FOLDER + "/captures"
LOCK = ".dazedtl/visual-qa.lock"
VERSION = 1
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
CAPTURE_LIMIT = 20_000_000

VALID_KINDS = ("overflow", "overlap", "untranslated", "layout")
VALID_SEVERITIES = ("blocking", "minor")
VALID_FIXES = ("text-qa", "injection", "plugin-files", "game")
VALID_STATUSES = ("open", "fixed", "wontfix")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _empty() -> dict[str, Any]:
    return {
        "version": VERSION,
        "updated_at": None,
        "build": {},
        "isolation": "skipped",
        "hook": "none",
        "screens": [],
        "findings": [],
        "gaps": [],
    }


def _read(root: Path) -> tuple[dict[str, Any], bool]:
    """Return ``(report_dict, unreadable)``."""
    path = Path(root) / RECORD
    if not path.is_file():
        return _empty(), False
    try:
        data = read_json(path, limit=RECORD_LIMIT)
    except OSError, ValueError:
        return _empty(), True
    if not isinstance(data, dict) or data.get("version") != VERSION:
        return _empty(), True
    return data, False


@contextlib.contextmanager
def _changing(root: Path):
    lock = project_path(root, LOCK, exists=False)
    with exclusive(lock):
        data, unreadable = _read(root)
        if unreadable:
            data = _empty()
        yield data
        data["updated_at"] = _now()
        system.write_json(project_path(root, RECORD, exists=False), data)


def _is_current(
    root: Path, saved_build: dict[str, Any], paths: list[str] | tuple[str, ...]
) -> bool:
    if not isinstance(saved_build, dict):
        return False
    saved_files = saved_build.get("files")
    if not isinstance(saved_files, dict):
        return False
    if set(saved_files) != set(dict.fromkeys(paths)):
        return False
    if not saved_files:
        return True
    return unchanged(root, saved_files)


def _finding_key(finding: dict[str, Any]) -> str:
    raw = "|".join(
        [
            str(finding.get("screen") or ""),
            str(finding.get("source") or ""),
            str(finding.get("kind") or ""),
            str(finding.get("description") or ""),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def status(
    root: str | Path,
    *,
    running: bool = False,
    paths: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Return the ``VisualQaState`` snapshot for *root*."""
    root_path = Path(root)
    exists = (root_path / RECORD).is_file()
    data, unreadable = _read(root_path)
    findings = [f for f in (data.get("findings") or []) if isinstance(f, dict)]
    screens = [s for s in (data.get("screens") or []) if isinstance(s, dict)]
    gaps = [str(g) for g in (data.get("gaps") or []) if isinstance(g, str)]

    current = (
        exists
        and not unreadable
        and _is_current(root_path, data.get("build") or {}, paths)
    )
    open_blocking = sum(
        1
        for f in findings
        if f.get("status", "open") == "open" and f.get("severity") == "blocking"
    )
    open_minor = sum(
        1
        for f in findings
        if f.get("status", "open") == "open" and f.get("severity") != "blocking"
    )
    settled = (
        (not running) and exists and (not unreadable) and current and open_blocking == 0
    )

    return {
        "exists": exists,
        "unreadable": unreadable,
        "running": running,
        "current": current,
        "settled": settled,
        "updatedAt": data.get("updated_at"),
        "isolation": str(data.get("isolation") or "skipped"),
        "hook": str(data.get("hook") or "none"),
        "screens": [
            {
                "id": str(s.get("id") or ""),
                "label": str(s.get("label") or s.get("id") or ""),
                "buildCapture": s.get("build_capture"),
                "originalCapture": s.get("original_capture"),
                "width": int(s.get("width") or 0),
                "height": int(s.get("height") or 0),
                "autoFaults": int(s.get("auto_faults") or 0),
                "reviewed": bool(s.get("reviewed")),
            }
            for s in screens
        ],
        "findings": [
            {
                "id": str(f.get("id") or ""),
                "kind": str(f.get("kind") or "layout"),
                "severity": str(f.get("severity") or "blocking"),
                "screen": str(f.get("screen") or ""),
                "capture": f.get("capture"),
                "description": str(f.get("description") or ""),
                "fix": str(f.get("fix") or "game"),
                "unitIds": [str(u) for u in (f.get("unit_ids") or [])],
                "source": str(f.get("source") or "vision"),
                "status": str(f.get("status") or "open"),
                "resolution": f.get("resolution"),
            }
            for f in findings
        ],
        "gaps": gaps,
        "reportPath": RECORD if exists else None,
        "openBlocking": open_blocking,
        "openMinor": open_minor,
    }


def _safe_capture_name(name: str) -> str:
    if (
        not isinstance(name, str)
        or not name
        or any(c in name for c in ("\0", "\\", "/"))
        or PurePosixPath(name).name != name
        or name in {".", ".."}
    ):
        raise ValueError(f"Invalid capture name: {name!r}")
    return name


def capture_bytes(root: str | Path, name: str) -> bytes:
    """Safely read a PNG capture from ``.dazedtl/visual-qa/captures/``."""
    safe = _safe_capture_name(name)
    path = project_path(Path(root), f"{CAPTURES}/{safe}")
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(f"Capture not found: {safe}")
    if path.stat().st_size > CAPTURE_LIMIT:
        raise ValueError(f"Capture exceeds size limit: {safe}")
    data = system.read_bytes(path)
    if not data.startswith(PNG_MAGIC):
        raise ValueError(f"Capture is not a valid PNG: {safe}")
    return data


def add_finding(
    root: str | Path,
    *,
    screen: str,
    kind: str,
    severity: str,
    fix: str,
    description: str,
    unit_ids: list[str] | tuple[str, ...] = (),
    capture: str | None = None,
    source: str = "vision",
) -> dict[str, Any]:
    """Record a visual QA finding in ``.dazedtl/visual-qa/report.json``."""
    if kind not in VALID_KINDS:
        raise ValueError(f"kind must be one of {VALID_KINDS}, got {kind!r}")
    if severity not in VALID_SEVERITIES:
        raise ValueError(
            f"severity must be one of {VALID_SEVERITIES}, got {severity!r}"
        )
    if fix not in VALID_FIXES:
        raise ValueError(f"fix must be one of {VALID_FIXES}, got {fix!r}")
    if not description.strip():
        raise ValueError("description must be non-empty.")

    entry = {
        "screen": screen.strip(),
        "kind": kind,
        "severity": severity,
        "fix": fix,
        "description": description.strip(),
        "unit_ids": [str(u) for u in unit_ids if str(u).strip()],
        "capture": capture,
        "source": source,
        "status": "open",
        "resolution": None,
    }
    fid = _finding_key(entry)
    entry["id"] = fid

    with _changing(Path(root)) as data:
        existing = data.setdefault("findings", [])
        for idx, item in enumerate(existing):
            if item.get("id") == fid:
                existing[idx] = {**item, **entry, "status": "open", "resolution": None}
                return existing[idx]
        existing.append(entry)
    return entry


def resolve_finding(
    root: str | Path,
    finding_id: str,
    new_status: str,
    resolution: str | None = None,
) -> dict[str, Any]:
    """Resolve an existing finding as ``fixed`` or ``wontfix`` (or reopen)."""
    if new_status not in VALID_STATUSES:
        raise ValueError(f"status must be one of {VALID_STATUSES}, got {new_status!r}")
    with _changing(Path(root)) as data:
        for item in data.get("findings") or []:
            if item.get("id") == finding_id:
                item["status"] = new_status
                if resolution is not None:
                    item["resolution"] = resolution.strip() or None
                return dict(item)
    raise KeyError(f"Visual QA finding not found: {finding_id}")


def mark_reviewed(
    root: str | Path, screen_id: str, reviewed: bool = True
) -> dict[str, Any]:
    with _changing(Path(root)) as data:
        for scr in data.get("screens") or []:
            if scr.get("id") == screen_id:
                scr["reviewed"] = bool(reviewed)
                return dict(scr)
    raise KeyError(f"Visual QA screen not found: {screen_id}")


def report(root: str | Path) -> dict[str, Any]:
    """Return the full stored report alongside computed status."""
    root_path = Path(root)
    data, unreadable = _read(root_path)
    return {"report": data, "unreadable": unreadable, "path": RECORD}


def _reconcile_findings(
    prior: list[dict[str, Any]],
    new_auto: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge newly detected auto-faults with prior findings.

    - Preserves manual/vision findings.
    - Preserves ``wontfix`` decisions across reruns.
    - Auto-marks previously open ``auto:*`` findings as ``fixed`` if they did not recur.
    """
    auto_by_id = {f["id"]: f for f in new_auto}
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()

    for old in prior:
        fid = str(old.get("id") or "")
        if not fid:
            continue
        seen.add(fid)
        src = str(old.get("source") or "vision")
        if fid in auto_by_id:
            if old.get("status") == "wontfix":
                merged.append(old)
            else:
                merged.append({**auto_by_id[fid], "status": "open", "resolution": None})
        elif src.startswith("auto:") and old.get("status") == "open":
            merged.append(
                {**old, "status": "fixed", "resolution": "Resolved on re-run"}
            )
        else:
            merged.append(old)

    for fid, fresh in auto_by_id.items():
        if fid not in seen:
            merged.append(fresh)
    return merged


def _merge_unique(
    explicit: list[str] | tuple[str, ...], detected: list[str] | tuple[str, ...]
) -> list[str]:
    return list(dict.fromkeys([*explicit, *detected]))


def _read_probe_hook_name(output_dir: Path, detected_engine: str | None) -> str:
    info_path = output_dir / "probe-info.txt"
    if info_path.is_file() and not info_path.is_symlink():
        try:
            text = (
                system.read_bytes(info_path).decode("utf-8", errors="replace").strip()
            )
            if text in ("godot", "unity-mono", "unity-il2cpp", "probe"):
                return text
        except OSError:
            pass
    return (
        detected_engine
        if detected_engine in ("godot", "unity-mono", "unity-il2cpp")
        else "probe"
    )


def run_tour(
    workspace: str | Path,
    project_id: str,
    source: str | Path,
    steps: list[dict[str, Any]],
    executable: str | None = None,
    paths: list[str] | tuple[str, ...] = (),
    *,
    original: bool = False,
    cdp: bool = False,
    save_paths: list[str] | tuple[str, ...] = (),
    save_registry: list[str] | tuple[str, ...] = (),
    probe_timeout: float = 2.0,
    stopped=lambda: False,
    progress=lambda _msg: None,
) -> dict[str, Any]:
    """Execute a full Visual QA tour on an isolated copy and update report.json."""
    from dazedtl import game_launch
    from dazedtl.engine.util.visual_qa.cdp import allocate_loopback_port
    from dazedtl.engine.util.visual_qa.measure import analyze_capture, is_blank_capture
    from dazedtl.game_launch._saves import SaveGuard

    source_path = Path(source)
    prog_rel = launch_check.choose(source_path, executable)
    captures_dir = project_path(source_path, CAPTURES, exists=False)
    captures_dir.mkdir(parents=True, exist_ok=True)

    isolated_home = screen_proof._apart(source_path / prog_rel)
    detected_engine = (
        None if cdp else screen_proof_drivers.detect_copy_engine(source_path, prog_rel)
    )
    effective_save_paths = list(save_paths)
    effective_save_registry = list(save_registry)
    gaps: list[str] = []
    if (
        not cdp
        and detected_engine is None
        and screen_proof_drivers.is_il2cpp_unity(source_path)
    ):
        # Named from the first tour, so nobody spends QA rounds chasing
        # what the capture way cannot show on this engine.
        gaps.append(
            "Unity IL2CPP copy-only probe unavailable ("
            + str(screen_proof_drivers.il2cpp_probe_reason(source_path))
            + "); this tour's captures come from the hidden desktop, "
            "which may capture blank, so on-screen fitting may not be "
            "verifiable from them."
        )

    if (
        not cdp
        and not isolated_home
        and detected_engine in ("godot", "unity-mono", "unity-il2cpp")
    ):
        try:
            detected_saves = screen_proof_drivers.detect_save_targets(
                source_path, detected_engine, prog_rel
            )
            effective_save_paths = _merge_unique(
                effective_save_paths, detected_saves.get("paths") or ()
            )
            effective_save_registry = _merge_unique(
                effective_save_registry, detected_saves.get("registry") or ()
            )
        except (OSError, ValueError, RuntimeError, ImportError) as exc:
            gaps.append(f"External save path detection skipped: {exc}")

    isolation = "own-home" if isolated_home else "inside"
    if effective_save_paths or effective_save_registry:
        isolation = "snapshot"

    hook = "cdp" if cdp else "none"
    run_id = secrets.token_hex(6)
    backup_dir: Path | None = None
    before_saves: dict[str, str] = {}
    orig_shots: dict[str, Path] = {}
    orig_labels_by_screen: dict[str, list[dict[str, Any]]] = {}

    try:
        if original:
            orig_backup: Path | None = None
            try:
                if effective_save_paths or effective_save_registry:
                    orig_backup = SaveGuard.snapshot(
                        workspace,
                        project_id,
                        f"{run_id}-orig",
                        paths=effective_save_paths,
                        registry_keys=effective_save_registry,
                    )
                progress("Preparing original copy for comparison")
                orig_info = screen_proof.begin(
                    workspace,
                    project_id,
                    source_path,
                    "original",
                    prog_rel,
                    paths,
                    stopped,
                    progress,
                )
                orig_root = Path(orig_info["path"])
                orig_out = orig_root / "screen-proof"
                orig_engine = (
                    None
                    if cdp
                    else screen_proof_drivers.detect_copy_engine(orig_root, prog_rel)
                )
                if not cdp and orig_engine in ("godot", "unity-mono", "unity-il2cpp"):
                    inst = screen_proof_drivers.install_copy_driver(
                        orig_root, prog_rel, engine=orig_engine
                    )
                    if not inst["installed"]:
                        gaps.append(f"Original copy-only probe skipped: {inst['why']}")
                    elif (inst.get("info") or {}).get("bepinex_failed"):
                        gaps.append(
                            "BepInEx probe unavailable for the original copy, so "
                            "the merged probe ran: "
                            + str(inst["info"]["bepinex_failed"])
                        )
                orig_port = allocate_loopback_port() if cdp else None
                orig_args = (
                    (f"--remote-debugging-port={orig_port}",) if orig_port else ()
                )
                orig_res = game_launch.tour(
                    orig_root / prog_rel,
                    orig_root,
                    steps,
                    orig_out,
                    extra_args=orig_args,
                    cdp_port=orig_port,
                    probe_dir=orig_out,
                    probe_timeout=probe_timeout,
                    stopped=stopped,
                    progress=progress,
                )
                orig_tsv_faults: list[str] = []
                for row in screen_proof._table(orig_out, "labels.tsv", orig_tsv_faults):
                    orig_labels_by_screen.setdefault(
                        str(row.get("screen") or ""), []
                    ).append(row)
                if orig_tsv_faults:
                    gaps.append(
                        f"Original driver TSV malformed ({'; '.join(orig_tsv_faults)}); "
                        "original geometry comparison skipped."
                    )
                for shot in orig_res.get("shots") or []:
                    src_png = Path(shot["path"])
                    if src_png.is_file():
                        dst_name = f"{Path(shot['file']).stem}.original.png"
                        dst_png = captures_dir / dst_name
                        shutil.copy2(src_png, dst_png)
                        orig_shots[shot["id"]] = dst_png
            except (OSError, ValueError, RuntimeError, ConnectionError) as exc:
                gaps.append(f"Original comparison skipped: {exc}")
            finally:
                if orig_backup is not None:
                    with contextlib.suppress(Exception):
                        SaveGuard.restore(orig_backup)

        if effective_save_paths or effective_save_registry:
            progress("Snapshotting declared external saves")
            before_saves = screen_proof_drivers.snapshot_save_states(
                effective_save_paths, effective_save_registry
            )
            backup_dir = SaveGuard.snapshot(
                workspace,
                project_id,
                run_id,
                paths=effective_save_paths,
                registry_keys=effective_save_registry,
            )

        progress("Preparing isolated build copy")
        build_info = screen_proof.begin(
            workspace,
            project_id,
            source_path,
            "build",
            prog_rel,
            paths,
            stopped,
            progress,
        )
        build_root = Path(build_info["path"])
        build_out = build_root / "screen-proof"
        build_engine = (
            None
            if cdp
            else (
                screen_proof_drivers.detect_copy_engine(build_root, prog_rel)
                or detected_engine
            )
        )
        if not cdp and build_engine in ("godot", "unity-mono", "unity-il2cpp"):
            inst = screen_proof_drivers.install_copy_driver(
                build_root, prog_rel, engine=build_engine
            )
            if not inst["installed"]:
                gaps.append(f"Copy-only probe setup failed: {inst['why']}")
            elif (inst.get("info") or {}).get("bepinex_failed"):
                gaps.append(
                    "BepInEx probe unavailable, so the merged probe ran: "
                    + str(inst["info"]["bepinex_failed"])
                )
        cdp_port = allocate_loopback_port() if cdp else None
        extra_args = (f"--remote-debugging-port={cdp_port}",) if cdp_port else ()

        tour_res = game_launch.tour(
            build_root / prog_rel,
            build_root,
            steps,
            build_out,
            extra_args=extra_args,
            cdp_port=cdp_port,
            probe_dir=build_out,
            probe_timeout=probe_timeout,
            stopped=stopped,
            progress=progress,
        )
        if tour_res.get("outcome") != "seen":
            gaps.append(str(tour_res.get("summary") or "Tour did not capture screens."))

        if effective_save_paths or effective_save_registry:
            after_saves = screen_proof_drivers.snapshot_save_states(
                effective_save_paths, effective_save_registry
            )
            if not (build_out / "saves.tsv").is_file():
                screen_proof_drivers.write_saves_tsv(
                    build_out, before_saves, after_saves
                )
            save_faults: list[str] = []
            save_rows = screen_proof._table(build_out, "saves.tsv", save_faults)
            if save_faults:
                gaps.append(f"Malformed saves.tsv ({'; '.join(save_faults)}).")
            elif save_rows:
                proven, changed = screen_proof._proof(
                    save_rows,
                    build_root,
                    allowed_paths=effective_save_paths,
                    allowed_registry=effective_save_registry,
                )
                if not proven and changed:
                    gaps.append(
                        "Undeclared external save writes detected: "
                        + ", ".join(changed)
                    )

        # Read optional hooked labels.tsv emitted by CDP or copy-only probe.
        tsv_faults: list[str] = []
        labels_rows = screen_proof._table(build_out, "labels.tsv", tsv_faults)
        if (build_out / "boxes.tsv").is_file():
            screen_proof._table(build_out, "boxes.tsv", tsv_faults)
        labels_by_screen: dict[str, list[dict[str, Any]]] = {}
        for row in labels_rows:
            labels_by_screen.setdefault(str(row.get("screen") or ""), []).append(row)

        if tsv_faults:
            gaps.append(
                f"Malformed driver TSV ({'; '.join(tsv_faults)}); "
                "degraded to pixel/OCR checks."
            )

        if not cdp:
            probe_meta = tour_res.get("probe") or {}
            timed_out = probe_meta.get("timed_out") or []
            if timed_out:
                names = ", ".join(str(s) for s in timed_out)
                if not labels_rows:
                    gaps.append(
                        f"Probe did not acknowledge ({names}); "
                        "degraded to pixel/OCR checks."
                    )
                else:
                    gaps.append(f"Probe timed out on screen(s): {names}.")
            elif (
                (probe_meta.get("acked") or 0) > 0
                and not labels_rows
                and not tsv_faults
            ):
                gaps.append(
                    "Probe acknowledged tour steps but wrote no labels.tsv rows; "
                    "degraded to pixel/OCR checks."
                )

        for step in tour_res.get("steps") or []:
            if (
                isinstance(step, dict)
                and step.get("do") in ("probe_click", "probe_advance")
                and step.get("error")
            ):
                gaps.append(
                    f"Probe action step {step.get('index')} failed: {step.get('error')}"
                )

        if hook == "none" and labels_rows:
            hook = _read_probe_hook_name(build_out, build_engine)

        screens_out: list[dict[str, Any]] = []
        new_auto_findings: list[dict[str, Any]] = []
        prev_png: Path | None = None
        captured: list[
            tuple[str, str, str, str | None, int, int, list[dict[str, Any]]]
        ] = []

        for shot in tour_res.get("shots") or []:
            sid = str(shot["id"])
            src_png = Path(shot["path"])
            build_cap_name = str(shot["file"])
            dst_png = captures_dir / build_cap_name
            shutil.copy2(src_png, dst_png)

            orig_png = orig_shots.get(sid)
            orig_cap_name = orig_png.name if orig_png and orig_png.is_file() else None
            faults = analyze_capture(
                dst_png,
                original_png=orig_png,
                prev_png=prev_png,
                hook_labels=labels_by_screen.get(sid),
                orig_hook_labels=orig_labels_by_screen.get(sid),
            )
            prev_png = dst_png
            captured.append(
                (
                    sid,
                    str(shot.get("label") or sid),
                    build_cap_name,
                    orig_cap_name,
                    int(shot.get("width") or 0),
                    int(shot.get("height") or 0),
                    faults,
                )
            )

        # A capture way that photographs nothing photographs the original
        # game blank too. That is a coverage gap to name once, not a
        # blocking fault in the game on every screen: no QA round can fix
        # the capture way by correcting the build.
        drop_blank = False
        if captured and all(
            any(fault["source"] == "auto:blank" for fault in faults)
            for _sid, _label, _cap, _orig, _w, _h, faults in captured
        ):
            originals = [path for path in orig_shots.values() if path.is_file()]
            if originals and all(is_blank_capture(path) for path in originals):
                drop_blank = True
                gaps.append(
                    "Every capture is blank, the original game's as well "
                    "as the build's, so on-screen fitting could not be "
                    "verified from this capture way; the blank frames are "
                    "not faults in the game."
                )
            else:
                gaps.append(
                    "Every capture is blank, so on-screen fitting could "
                    "not be verified from this tour."
                )

        for (
            sid,
            label,
            build_cap_name,
            orig_cap_name,
            width,
            height,
            faults,
        ) in captured:
            shown = [
                fault
                for fault in faults
                if not (drop_blank and fault["source"] == "auto:blank")
            ]
            for fault in shown:
                f_entry = {
                    "screen": sid,
                    "capture": build_cap_name,
                    "kind": fault["kind"],
                    "severity": fault["severity"],
                    "fix": fault["fix"],
                    "description": fault["description"],
                    "source": fault["source"],
                    "unit_ids": [],
                    "status": "open",
                    "resolution": None,
                }
                f_entry["id"] = _finding_key(f_entry)
                new_auto_findings.append(f_entry)

            screens_out.append(
                {
                    "id": sid,
                    "label": label,
                    "build_capture": build_cap_name,
                    "original_capture": orig_cap_name,
                    "width": width,
                    "height": height,
                    "auto_faults": len(shown),
                    "reviewed": False,
                }
            )

        with _changing(source_path) as data:
            data["build"] = {"files": bound(source_path, paths)}
            data["isolation"] = isolation
            data["hook"] = hook
            data["screens"] = screens_out
            data["findings"] = _reconcile_findings(
                data.get("findings") or [], new_auto_findings
            )
            data["gaps"] = gaps

        return status(source_path, running=False, paths=paths)
    finally:
        if backup_dir is not None:
            with contextlib.suppress(Exception):
                SaveGuard.restore(backup_dir)
        with contextlib.suppress(Exception):
            screen_proof.end(workspace, project_id, source_path)
