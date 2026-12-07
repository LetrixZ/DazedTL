"""Manage and apply persistent ``.dazedtl/data-patches.json`` overrides."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from util import data_patches as store
from util.project_preparation import rpgmaker_layout
from util.qa.apply import _render_json_like

from dazedtl.compatibility.game_write import write_game

from .files import decode_json, project_path

ACTION = "data_patch"


class DataPatches:
    """Project-level access to ``.dazedtl/data-patches.json``."""

    def __init__(self, projects, guided):
        self.projects = projects
        self.guided = guided

    def _root(self, project_id: str) -> tuple[dict[str, Any], Path]:
        record = self.projects.get(project_id)
        return record, Path(record["source"])

    def _folder(self, record: dict[str, Any]) -> Path | None:
        backend_id = record.get("backend_id")
        if not backend_id:
            return None
        return Path(self.guided.backend.workflows.folder(backend_id))

    def list(self, project_id: str) -> dict[str, Any]:
        _record, root = self._root(project_id)
        return {"patches": store.read(root)}

    def set(
        self, project_id: str, patch: dict[str, Any], *, apply: bool = True
    ) -> dict[str, Any]:
        _record, root = self._root(project_id)
        saved = store.upsert(root, patch)
        if not apply:
            return {
                "patch": saved,
                "applied": [],
                "unchanged": [],
                "conflicts": [],
                "files": [],
                "checkpoint": None,
            }
        result = self.apply(project_id, files=[saved["file"]])
        return {"patch": saved, **result}

    def remove(self, project_id: str, id: str) -> dict[str, Any]:
        _record, root = self._root(project_id)
        if not store.remove(root, id):
            raise ValueError(f"No data patch with id {id!r}.")
        return {"patches": store.read(root)}

    def apply(self, project_id: str, files: list[str] | None = None) -> dict[str, Any]:
        record, root = self._root(project_id)
        patches = store.read(root)
        if files is not None:
            wanted_files = set(files)
            patches = [entry for entry in patches if entry["file"] in wanted_files]
        if not patches:
            return {
                "applied": [],
                "unchanged": [],
                "conflicts": [],
                "files": [],
                "checkpoint": None,
            }
        layout = rpgmaker_layout(root)
        if layout is None:
            raise ValueError(
                "Data patches only apply to RPG Maker games with a data folder."
            )
        data_dir = Path(layout["data_path"])
        target_files = sorted({entry["file"] for entry in patches}, key=str.casefold)
        updates: list[tuple[str, bytes]] = []
        applied: list[dict[str, Any]] = []
        unchanged: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        for filename in target_files:
            target = data_dir / filename
            relative = target.relative_to(root).as_posix()
            checked = project_path(root, relative, exists=False)
            if not checked.is_file():
                for entry in patches:
                    if entry["file"] == filename:
                        conflicts.append(
                            {
                                "id": entry["id"],
                                "file": filename,
                                "pointer": entry["pointer"],
                                "reason": "file_missing",
                                "message": (
                                    f"Skipped data patch {entry['id']!r}: "
                                    f"{relative} does not exist."
                                ),
                            }
                        )
                continue
            raw = checked.read_bytes()
            document = decode_json(raw)
            changed, file_applied, file_conflicts = store.apply_to_document(
                document, filename, patches
            )
            for item in file_applied:
                (applied if item["changed"] else unchanged).append(item)
            conflicts.extend(file_conflicts)
            if changed:
                updates.append((relative, _render_json_like(raw, document)))
        checkpoint = None
        if updates:
            with write_game(
                root,
                self._folder(record),
                paths=[relative for relative, _ in updates],
                action=ACTION,
                subject="Data patches",
            ) as game:
                for relative, content in updates:
                    game.put(relative, content)
            checkpoint = game.checkpoint
        return {
            "applied": applied,
            "unchanged": unchanged,
            "conflicts": conflicts,
            "files": [relative for relative, _ in updates],
            "checkpoint": checkpoint,
        }
