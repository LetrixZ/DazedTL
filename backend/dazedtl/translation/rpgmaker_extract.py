"""Deterministic starter unit extractor for RPG Maker MV/MZ and VX Ace.

Extracts standard database, system, map info, and event text units in play
order using the engine's own block, marker, and scope rules, with exact JSON
pointers so Assistant-led can start from a complete standard baseline without
burning assistant turns writing a boilerplate RPG Maker extractor.
"""

from __future__ import annotations

import json
import os
import re
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import Any, TypeGuard

from util import rpgmaker_blocks as blocks
from util import rpgmaker_bundles, rpgmaker_markers, rpgmaker_scope
from util.project_preparation import rpgmaker_layout

from dazedtl.languages import JAPANESE

from . import census
from .project import WORK

DEFAULT_OUTPUT = WORK + "/work/rpgmaker-units.json"
_PARALLEL_FILES = 16
_PARALLEL_BYTES = 1_048_576
_WORKERS = min(8, os.cpu_count() or 1)
_MAX_POINTERS = 64

_DATABASE_ORDER = (
    "Actors",
    "Classes",
    "Skills",
    "Items",
    "Weapons",
    "Armors",
    "Enemies",
    "States",
    "Tilesets",
)
_MAP_FILE = re.compile(r"^Map(\d+)\.json$", re.IGNORECASE)

_DATABASE_FIELDS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "Actors": (
        ("name", "ui", "names.npc"),
        ("nickname", "ui", "database.actor_title"),
        ("profile", "ui", "database.generic"),
    ),
    "Classes": (("name", "ui", "database.class"),),
    "Skills": (
        ("name", "ui", "database.skill"),
        ("description", "ui", "database.generic"),
        ("message1", "narration", "database.battle_messages"),
        ("message2", "narration", "database.battle_messages"),
    ),
    "Items": (
        ("name", "ui", "database.item"),
        ("description", "ui", "database.generic"),
    ),
    "Weapons": (
        ("name", "ui", "database.weapon"),
        ("description", "ui", "database.generic"),
    ),
    "Armors": (
        ("name", "ui", "database.armor"),
        ("description", "ui", "database.generic"),
    ),
    "Enemies": (("name", "ui", "names.enemy"),),
    "States": (
        ("name", "ui", "database.generic"),
        ("message1", "narration", "database.battle_messages"),
        ("message2", "narration", "database.battle_messages"),
        ("message3", "narration", "database.battle_messages"),
        ("message4", "narration", "database.battle_messages"),
    ),
    "Tilesets": (("name", "ui", "database.generic"),),
}

_SYSTEM_LIST_FIELDS: tuple[tuple[str, str], ...] = (
    ("armorTypes", "database.type_armor"),
    ("weaponTypes", "database.type_weapon"),
    ("equipTypes", "database.type_equipment"),
    ("elements", "database.element"),
    ("skillTypes", "database.ui_term"),
)


def _has_source(text: Any, language: str) -> TypeGuard[str]:
    if not isinstance(text, str) or not text.strip():
        return False
    return bool(census.runs(text, language) or census.marks(text, language))


def _pointer(parts: tuple[Any, ...]) -> str:
    return "/" + "/".join(
        str(part).replace("~", "~0").replace("/", "~1") for part in parts
    )


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit]


def _make_unit(
    uid: str,
    group: str,
    scene: str,
    source: str,
    kind: str,
    rel_file: str,
    pointers: list[str],
    *,
    speaker: str | None = None,
    field: str | None = None,
) -> dict[str, Any]:
    unit: dict[str, Any] = {
        "id": _clip(uid, 240),
        "group": _clip(group, 200),
        "scene": _clip(scene, 200),
        "source": source,
        "kind": kind,
        "speaker": None if kind == "ui" else speaker,
        "location": {"file": rel_file, "pointers": pointers},
    }
    if field is not None:
        unit["field"] = field
    return unit


def _scene_name(stem: str, path: tuple[Any, ...]) -> str:
    if stem.lower().startswith("map") and len(path) >= 4 and path[0] == "events":
        return f"{stem}/event{path[1]}/page{path[3]}"
    if stem == "CommonEvents" and len(path) >= 1:
        return f"CommonEvents/{path[0]}"
    if stem == "Troops" and len(path) >= 3 and path[1] == "pages":
        return f"Troops/{path[0]}/page{path[2]}"
    suffix = "/".join(str(part) for part in path)
    return f"{stem}/{suffix}" if suffix else stem


def _single_line_speaker(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or any(ch in cleaned for ch in "\r\n\0"):
        return None
    return cleaned


def _extract_event_file(
    stem: str,
    rel_file: str,
    doc: Any,
    markers: frozenset[str],
    language: str,
    *,
    pointer_prefix: str = "",
) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    if isinstance(doc, dict) and _has_source(doc.get("displayName"), language):
        units.append(
            _make_unit(
                f"{stem}/displayName",
                stem,
                stem,
                doc["displayName"],
                "ui",
                rel_file,
                [f"{pointer_prefix}/displayName"],
                field="names.location",
            )
        )
    for path, commands in blocks.command_lists(doc):
        scene = _scene_name(stem, path)
        base = f"{pointer_prefix}{_pointer(path)}"
        for block in blocks.blocks(commands):
            if block.kind == blocks.MESSAGE and block.rows:
                speaker = None
                if block.head is not None:
                    params = commands[block.head].get("parameters")
                    if isinstance(params, list) and len(params) > 4:
                        nameplate = params[4]
                        speaker = _single_line_speaker(nameplate)
                        if _has_source(nameplate, language):
                            units.append(
                                _make_unit(
                                    f"{scene}/{block.head}/nameplate",
                                    stem,
                                    scene,
                                    nameplate,
                                    "ui",
                                    rel_file,
                                    [f"{base}/{block.head}/parameters/4"],
                                )
                            )
                for offset in range(0, len(block.rows), _MAX_POINTERS):
                    chunk = block.rows[offset : offset + _MAX_POINTERS]
                    joined = "\n".join(blocks.text(commands[r]) for r in chunk)
                    if _has_source(joined, language):
                        suffix = "" if offset == 0 else f"/{offset}"
                        units.append(
                            _make_unit(
                                f"{scene}/{chunk[0]}{suffix}",
                                stem,
                                scene,
                                joined,
                                "dialogue" if speaker else "unknown",
                                rel_file,
                                [f"{base}/{r}/parameters/0" for r in chunk],
                                speaker=speaker,
                            )
                        )
            elif block.kind == blocks.SCROLL and block.rows:
                for offset in range(0, len(block.rows), _MAX_POINTERS):
                    chunk = block.rows[offset : offset + _MAX_POINTERS]
                    joined = "\n".join(blocks.text(commands[r]) for r in chunk)
                    if _has_source(joined, language):
                        suffix = "" if offset == 0 else f"/{offset}"
                        units.append(
                            _make_unit(
                                f"{scene}/{chunk[0]}{suffix}",
                                stem,
                                scene,
                                joined,
                                "narration",
                                rel_file,
                                [f"{base}/{r}/parameters/0" for r in chunk],
                            )
                        )
            elif block.kind == blocks.CHOICE and block.head is not None:
                params = commands[block.head].get("parameters")
                choices = params[0] if isinstance(params, list) and params else ()
                if isinstance(choices, list):
                    for ci, choice_text in enumerate(choices):
                        if _has_source(choice_text, language):
                            units.append(
                                _make_unit(
                                    f"{scene}/{block.head}/choice/{ci}",
                                    stem,
                                    scene,
                                    choice_text,
                                    "ui",
                                    rel_file,
                                    [f"{base}/{block.head}/parameters/0/{ci}"],
                                )
                            )
            elif (
                block.kind in (blocks.HELP, blocks.COMMENT)
                and block.rows
                and block.shown(markers)
            ):
                for offset in range(0, len(block.rows), _MAX_POINTERS):
                    chunk = block.rows[offset : offset + _MAX_POINTERS]
                    joined = "\n".join(blocks.text(commands[r]) for r in chunk)
                    if _has_source(joined, language):
                        suffix = "" if offset == 0 else f"/{offset}"
                        units.append(
                            _make_unit(
                                f"{scene}/{chunk[0]}/comment{suffix}",
                                stem,
                                scene,
                                joined,
                                "ui",
                                rel_file,
                                [f"{base}/{r}/parameters/0" for r in chunk],
                            )
                        )
        for change in rpgmaker_scope.changes(commands):
            text = commands[change.index]["parameters"][1]
            if _has_source(text, language):
                units.append(
                    _make_unit(
                        f"{scene}/{change.index}/change",
                        stem,
                        scene,
                        text,
                        "ui",
                        rel_file,
                        [f"{base}/{change.index}/parameters/1"],
                    )
                )
    return units


def _extract_database_file(
    stem: str, rel_file: str, doc: Any, language: str
) -> list[dict[str, Any]]:
    if not isinstance(doc, list):
        return []
    fields = _DATABASE_FIELDS[stem]
    units: list[dict[str, Any]] = []
    for index, entry in enumerate(doc):
        if not isinstance(entry, dict):
            continue
        for key, kind, field in fields:
            value = entry.get(key)
            if _has_source(value, language):
                units.append(
                    _make_unit(
                        f"{stem}/{index}/{key}",
                        stem,
                        f"{stem}/{key}",
                        value,
                        kind,
                        rel_file,
                        [f"/{index}/{key}"],
                        field=field,
                    )
                )
    return units


def _extract_system_file(
    rel_file: str, doc: Any, language: str
) -> list[dict[str, Any]]:
    if not isinstance(doc, dict):
        return []
    units: list[dict[str, Any]] = []
    for key, field in (
        ("gameTitle", "database.game_title"),
        ("currencyUnit", "database.ui_term"),
    ):
        value = doc.get(key)
        if _has_source(value, language):
            units.append(
                _make_unit(
                    f"System/{key}",
                    "System",
                    f"System/{key}",
                    value,
                    "ui",
                    rel_file,
                    [f"/{key}"],
                    field=field,
                )
            )
    for key, field in _SYSTEM_LIST_FIELDS:
        items = doc.get(key)
        if isinstance(items, list):
            for index, value in enumerate(items):
                if _has_source(value, language):
                    units.append(
                        _make_unit(
                            f"System/{key}/{index}",
                            "System",
                            f"System/{key}",
                            value,
                            "ui",
                            rel_file,
                            [f"/{key}/{index}"],
                            field=field,
                        )
                    )
    terms = doc.get("terms")
    if isinstance(terms, dict):
        for group_key in ("basic", "commands", "params"):
            items = terms.get(group_key)
            if isinstance(items, list):
                for index, value in enumerate(items):
                    if _has_source(value, language):
                        units.append(
                            _make_unit(
                                f"System/terms/{group_key}/{index}",
                                "System",
                                f"System/terms/{group_key}",
                                value,
                                "ui",
                                rel_file,
                                [f"/terms/{group_key}/{index}"],
                                field="database.ui_term",
                            )
                        )
        messages = terms.get("messages")
        if isinstance(messages, dict):
            for msg_key, value in messages.items():
                if _has_source(value, language):
                    units.append(
                        _make_unit(
                            f"System/terms/messages/{msg_key}",
                            "System",
                            "System/terms/messages",
                            value,
                            "ui",
                            rel_file,
                            [_pointer(("terms", "messages", msg_key))],
                            field="database.battle_messages",
                        )
                    )
    return units


def _extract_map_infos(rel_file: str, doc: Any, language: str) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    if isinstance(doc, list):
        items = ((str(index), entry) for index, entry in enumerate(doc))
    elif isinstance(doc, dict):
        items = doc.items()
    else:
        return units
    for key, entry in items:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if _has_source(name, language):
            units.append(
                _make_unit(
                    f"MapInfos/{key}/name",
                    "MapInfos",
                    "MapInfos",
                    name,
                    "ui",
                    rel_file,
                    [_pointer((key, "name"))],
                    field="names.location",
                )
            )
    return units


def _extract_map_bundle_file(
    rel_file: str,
    doc: Any,
    markers: frozenset[str],
    language: str,
) -> list[dict[str, Any]]:
    if not isinstance(doc, dict):
        return []
    units: list[dict[str, Any]] = []
    ordered_keys = sorted(
        doc,
        key=lambda key: (
            (0, int(key), key)
            if isinstance(key, str) and key.isdigit()
            else (1, 0, str(key))
        ),
    )
    for key in ordered_keys:
        map_doc = rpgmaker_bundles.parse_map_bundle_entry(doc[key])
        if map_doc is None:
            continue
        map_id = str(key)
        units.extend(
            _extract_event_file(
                rpgmaker_bundles.map_entry_stem(map_id),
                rel_file,
                map_doc,
                markers,
                language,
                pointer_prefix=_pointer((map_id,)),
            )
        )
    return units


def extract_file(
    args: tuple[Path, str, str, frozenset[str], str],
) -> list[dict[str, Any]]:
    """Extract standard RPG Maker units from one JSON file."""
    path, rel_file, stem, markers, language = args
    doc = json.loads(path.read_bytes().decode("utf-8-sig"))
    if stem in _DATABASE_FIELDS:
        return _extract_database_file(stem, rel_file, doc, language)
    if stem == "System":
        return _extract_system_file(rel_file, doc, language)
    if stem == "MapInfos":
        return _extract_map_infos(rel_file, doc, language)
    if rpgmaker_bundles.is_map_bundle(path.name):
        return _extract_map_bundle_file(rel_file, doc, markers, language)
    if stem in ("CommonEvents", "Troops") or _MAP_FILE.match(path.name):
        return _extract_event_file(stem, rel_file, doc, markers, language)
    return []


def _ordered_data_files(data_dir: Path) -> list[Path]:
    by_name = {
        path.name.casefold(): path
        for path in data_dir.iterdir()
        if path.is_file() and path.suffix.lower() == ".json"
    }
    ordered: list[Path] = []
    for stem in (*_DATABASE_ORDER, "System", "MapInfos", "CommonEvents", "Troops"):
        found = by_name.pop((stem + ".json").casefold(), None)
        if found is not None:
            ordered.append(found)
    maps: list[tuple[int, str, Path]] = []
    bundles: list[tuple[int, str, Path]] = []
    for path in by_name.values():
        match = _MAP_FILE.match(path.name)
        if match:
            maps.append((int(match.group(1)), path.name, path))
            continue
        order = rpgmaker_bundles.map_bundle_order(path.name)
        if order is not None:
            bundles.append((order, path.name, path))
    maps.sort()
    bundles.sort()
    ordered.extend(path for _, _, path in maps)
    ordered.extend(path for _, _, path in bundles)
    return ordered


def _plugin_markers(layout: dict[str, Any]) -> frozenset[str]:
    plugins_js = layout.get("plugins_js")
    if not plugins_js or not Path(plugins_js).is_file():
        return frozenset()
    text = Path(plugins_js).read_bytes().decode("utf-8-sig", errors="replace")
    mz = (Path(plugins_js).parent / "rmmz_core.js").is_file()
    entries = rpgmaker_markers.read_plugin_list(text, mz)
    return rpgmaker_markers.comment_markers(entries)


def extract(
    source: str | Path,
    *,
    language: str = JAPANESE,
    progress: Any = lambda _message: None,
) -> dict[str, Any]:
    """Extract standard RPG Maker MV/MZ or VX Ace units for *source*."""
    root = Path(source).resolve()
    layout = rpgmaker_layout(root)
    if layout is None:
        raise ValueError(
            "No RPG Maker MV/MZ or VX Ace game was detected; extract_rpgmaker supports RPG Maker games only."
        )
    data_dir = Path(layout["data_path"])
    if not data_dir.is_dir() or not any(data_dir.glob("*.json")):
        message = (
            "Convert the native Ace data to JSON first (operation rpgmaker_prepare), then run extract_rpgmaker."
            if layout["engine"] == "ACE"
            else "No game JSON is available in the detected data folder."
        )
        raise ValueError(message)

    markers = _plugin_markers(layout)
    files = _ordered_data_files(data_dir)
    tasks = [
        (
            path,
            path.relative_to(root).as_posix(),
            path.stem,
            markers,
            language,
        )
        for path in files
    ]

    total_bytes = 0
    if len(tasks) >= _PARALLEL_FILES:
        for path, *_ in tasks:
            try:
                total_bytes += path.stat().st_size
            except OSError:
                pass
            if total_bytes >= _PARALLEL_BYTES:
                break

    progress(f"Extracting standard RPG Maker units from {len(tasks):,} files")
    if len(tasks) >= _PARALLEL_FILES and total_bytes >= _PARALLEL_BYTES:
        try:
            with ProcessPoolExecutor(max_workers=_WORKERS) as pool:
                batches = list(pool.map(extract_file, tasks))
        except OSError, PermissionError:
            with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
                batches = list(pool.map(extract_file, tasks))
    else:
        batches = [extract_file(task) for task in tasks]

    units: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for batch in batches:
        for unit in batch:
            uid = unit["id"]
            if uid in seen_ids:
                suffix = 2
                while f"{_clip(uid, 230)}#{suffix}" in seen_ids:
                    suffix += 1
                uid = f"{_clip(uid, 230)}#{suffix}"
                unit = {**unit, "id": uid}
            seen_ids.add(uid)
            units.append(unit)

    return {
        "version": 1,
        "units": units,
        "engine": layout["engine"],
        "files": len(tasks),
    }
