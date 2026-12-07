"""Deterministic post-Apply JSON patch overlay for RPG Maker data/*.json files.

Non-text and layout edits (such as picture coordinates, window widths, or event
command parameters) cannot live in Lines' text edits, and direct edits to
``data/*.json`` are overwritten when Apply, Fit text, or a Game update writes
the file again. Storing those overrides in ``.dazedtl/data-patches.json`` lets
every writer re-apply them deterministically after text, fitting, QA, and hand
edits are written, while skipping and reporting any patch whose target path or
expected value no longer matches.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path, PurePosixPath
from typing import Any

from util import system
from util.paths import GAME_METADATA_RELATIVE, GameProjectPathError, game_metadata_dir

_NAME = "data-patches.json"
RELATIVE = f"{GAME_METADATA_RELATIVE.as_posix()}/{_NAME}"
VERSION = 1
_ID_LIMIT = 120

# Cached by path string -> (stamp, validated patch list).
_READ: dict[str, tuple[tuple[int, int, int], list[dict[str, Any]]]] = {}


def _path(root: str | Path, *, create: bool = False) -> Path | None:
    """Return ``.dazedtl/data-patches.json`` for *root*, or None if invalid or a symlink."""
    try:
        folder = game_metadata_dir(root, create=create)
    except (OSError, ValueError, GameProjectPathError):
        return None
    path = folder / _NAME
    if path.is_symlink():
        return None
    return path


def _stamp(path: Path | None) -> tuple[int, int, int] | None:
    try:
        status = path.stat() if path is not None else None
    except OSError:
        status = None
    return (status.st_mtime_ns, status.st_size, status.st_ino) if status else None


def _parts(pointer: str) -> list[str]:
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]


def validate_patch(patch: Any) -> dict[str, Any]:
    """Validate and normalize one patch entry, raising ValueError on invalid input."""
    if not isinstance(patch, dict):
        raise ValueError("Each data patch must be a JSON object.")
    patch_id = patch.get("id")
    if (
        not isinstance(patch_id, str)
        or not patch_id.strip()
        or patch_id != patch_id.strip()
        or len(patch_id) > _ID_LIMIT
        or any(ch in patch_id for ch in "\r\n\x00")
    ):
        raise ValueError(
            f"Data patch id must be a non-empty single-line string of at most {_ID_LIMIT} characters."
        )
    filename = patch.get("file")
    if (
        not isinstance(filename, str)
        or not filename
        or "/" in filename
        or "\\" in filename
        or PurePosixPath(filename).name != filename
        or filename in {".", ".."}
        or not filename.lower().endswith(".json")
    ):
        raise ValueError(
            f"Data patch file must be a data JSON filename (e.g. CommonEvents.json), got {filename!r}."
        )
    pointer = patch.get("pointer")
    if not isinstance(pointer, str) or not pointer.startswith("/") or len(pointer) < 2:
        raise ValueError(
            f"Data patch pointer must be a non-empty JSON pointer starting with '/', got {pointer!r}."
        )
    parts = _parts(pointer)
    if any(part == "_original" for part in parts):
        raise ValueError("Data patch pointer cannot target DazedTL's _original metadata.")
    if "value" not in patch:
        raise ValueError("Data patch must include a 'value' field.")
    try:
        value = json.loads(json.dumps(patch["value"], ensure_ascii=False))
    except (TypeError, ValueError) as exc:
        raise ValueError("Data patch 'value' must be JSON-serializable.") from exc

    normalized: dict[str, Any] = {
        "id": patch_id,
        "file": filename,
        "pointer": pointer,
        "value": value,
    }
    if "expected" in patch:
        try:
            normalized["expected"] = json.loads(
                json.dumps(patch["expected"], ensure_ascii=False)
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("Data patch 'expected' must be JSON-serializable.") from exc
    if "note" in patch and patch["note"] is not None:
        if not isinstance(patch["note"], str):
            raise ValueError("Data patch 'note' must be a string.")
        note = patch["note"].strip()
        if note:
            normalized["note"] = note
    return normalized


def read(root: str | Path) -> list[dict[str, Any]]:
    """Return validated data patches for *root*, or ``[]`` if missing or unreadable."""
    path = _path(root)
    signature = _stamp(path)
    if path is None or signature is None:
        return []
    kept = _READ.get(str(path))
    if kept is not None and kept[0] == signature:
        return [copy.deepcopy(entry) for entry in kept[1]]
    try:
        saved = json.loads(system.read_text(path))
        raw_patches = saved.get("patches", []) if isinstance(saved, dict) and saved.get("version") == VERSION else []
        found: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in raw_patches if isinstance(raw_patches, list) else ():
            try:
                validated = validate_patch(entry)
            except ValueError:
                continue
            if validated["id"] in seen:
                continue
            seen.add(validated["id"])
            found.append(validated)
    except (OSError, ValueError, TypeError):
        found = []
    if len(_READ) > 16:
        _READ.clear()
    _READ[str(path)] = (signature, found)
    return [copy.deepcopy(entry) for entry in found]


def write(root: str | Path, patches: list[dict[str, Any]]) -> None:
    """Replace ``.dazedtl/data-patches.json`` for *root*, removing it when empty."""
    validated: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in patches:
        normalized = validate_patch(entry)
        if normalized["id"] in seen:
            raise ValueError(f"Duplicate data patch id: {normalized['id']!r}.")
        seen.add(normalized["id"])
        validated.append(normalized)
    path = _path(root, create=bool(validated))
    if path is None:
        if validated:
            raise ValueError("The game's DazedTL folder cannot hold data patches.")
        return
    _READ.pop(str(path), None)
    if not validated:
        system.unlink(path, missing_ok=True)
        return
    text = json.dumps({"version": VERSION, "patches": validated}, ensure_ascii=False, indent=2)
    system.write_bytes(path, (text + "\n").encode("utf-8"), mode=0o644)


def upsert(root: str | Path, patch: dict[str, Any]) -> dict[str, Any]:
    """Insert or update a data patch by id in ``.dazedtl/data-patches.json``."""
    normalized = validate_patch(patch)
    existing = read(root)
    updated: list[dict[str, Any]] = []
    replaced = False
    for entry in existing:
        if entry["id"] == normalized["id"]:
            updated.append(normalized)
            replaced = True
        else:
            updated.append(entry)
    if not replaced:
        updated.append(normalized)
    write(root, updated)
    return normalized


def remove(root: str | Path, patch_id: str) -> bool:
    """Remove the data patch with *patch_id*, returning whether one was removed."""
    existing = read(root)
    kept = [entry for entry in existing if entry["id"] != patch_id]
    if len(kept) == len(existing):
        return False
    write(root, kept)
    return True


def _resolve_parent(document: Any, pointer: str) -> tuple[Any, int | str] | None:
    parts = _parts(pointer)
    node = document
    try:
        for part in parts[:-1]:
            if isinstance(node, list):
                index = int(part)
                if index < 0:
                    return None
                node = node[index]
            elif isinstance(node, dict):
                node = node[part]
            else:
                return None
        last = parts[-1]
        if isinstance(node, list):
            index = int(last)
            if not 0 <= index < len(node):
                return None
            return node, index
        if isinstance(node, dict) and last in node:
            return node, last
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return None


def apply_to_document(
    document: Any, filename: str, patches: list[dict[str, Any]]
) -> tuple[bool, list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply matching *patches* for *filename* to *document* in place.

    Returns ``(changed, applied, conflicts)`` where *applied* lists patches
    that changed or already matched their target value, and *conflicts* lists
    patches skipped because their pointer was missing or their ``expected``
    value did not match.
    """
    changed = False
    applied: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for patch in patches:
        if patch["file"] != filename:
            continue
        target = _resolve_parent(document, patch["pointer"])
        if target is None:
            conflicts.append(
                {
                    "id": patch["id"],
                    "file": filename,
                    "pointer": patch["pointer"],
                    "reason": "path_missing",
                    "message": (
                        f"Skipped data patch {patch['id']!r} on {filename} "
                        f"({patch['pointer']}): target path does not exist."
                    ),
                }
            )
            continue
        parent, key = target
        current = parent[key]
        if (
            "expected" in patch
            and current != patch["expected"]
            and current != patch["value"]
        ):
            conflicts.append(
                {
                    "id": patch["id"],
                    "file": filename,
                    "pointer": patch["pointer"],
                    "reason": "expected_mismatch",
                    "expected": patch["expected"],
                    "actual": current,
                    "message": (
                        f"Skipped data patch {patch['id']!r} on {filename} "
                        f"({patch['pointer']}): expected {patch['expected']!r}, "
                        f"found {current!r}."
                    ),
                }
            )
            continue
        if current != patch["value"]:
            parent[key] = copy.deepcopy(patch["value"])
            changed = True
            applied.append({"id": patch["id"], "file": filename, "pointer": patch["pointer"], "changed": True})
        else:
            applied.append({"id": patch["id"], "file": filename, "pointer": patch["pointer"], "changed": False})
    return changed, applied, conflicts


def hold(root: str | Path, filename: str, document: Any) -> tuple[bool, list[dict[str, Any]]]:
    """Apply ``.dazedtl/data-patches.json`` overrides for *filename* to *document* in place."""
    patches = read(root)
    if not patches:
        return False, []
    changed, _applied, conflicts = apply_to_document(document, filename, patches)
    return changed, conflicts
