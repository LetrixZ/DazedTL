"""Shared recognition and entry-mapping rules for bundled RPG Maker data.

Games using bundle plugins (such as Forestia's Inazuma loader) pack standalone
``MapXXX.json`` files into ``MapBundle_*.json`` (keyed by map ID, with each
value a JSON-encoded map string) and custom database ``*.json`` tables into
``bundle_Master.json`` (keyed by table stem).
"""

from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from typing import Any

MAP_BUNDLE_FILE = re.compile(r"^MapBundle_(\d+)\.json$", re.IGNORECASE)
MAP_BUNDLE_INDEX = "mapbundleindex.json"
MASTER_BUNDLE_FILE = re.compile(r"^bundle_[A-Za-z0-9_]+\.json$", re.IGNORECASE)


def _basename(name: str) -> str:
    return PurePosixPath(name.replace("\\", "/")).name


def is_map_bundle(name: str) -> bool:
    """Whether *name* is a ``MapBundle_<n>.json`` file."""
    return bool(MAP_BUNDLE_FILE.match(_basename(name)))


def is_map_bundle_index(name: str) -> bool:
    """Whether *name* is ``MapBundleIndex.json``."""
    return _basename(name).casefold() == MAP_BUNDLE_INDEX


def is_master_bundle(name: str) -> bool:
    """Whether *name* is a ``bundle_<Name>.json`` custom-table bundle."""
    return bool(MASTER_BUNDLE_FILE.match(_basename(name)))


def is_data_bundle(name: str) -> bool:
    """Whether *name* is a map or master data bundle."""
    return is_map_bundle(name) or is_master_bundle(name)


def map_bundle_order(name: str) -> int | None:
    """The numeric suffix of a ``MapBundle_<n>.json`` file, or None."""
    match = MAP_BUNDLE_FILE.match(_basename(name))
    return int(match.group(1)) if match else None


def map_entry_filename(map_id: str) -> str | None:
    """The standalone ``MapXXX.json`` filename for a bundle map key."""
    if not map_id.isdigit():
        return None
    return f"Map{int(map_id):03d}.json"


def map_entry_stem(map_id: str) -> str:
    """The scene/group stem for a bundled map entry."""
    return f"Map{int(map_id):03d}" if map_id.isdigit() else f"Map_{map_id}"


def bundle_entry_filename(bundle_name: str, key: str) -> str | None:
    """The standalone ``*.json`` filename corresponding to *key* in *bundle_name*."""
    if is_map_bundle(bundle_name):
        return map_entry_filename(key)
    if is_master_bundle(bundle_name):
        return f"{key}.json"
    return None


def parse_map_bundle_entry(raw: Any) -> dict[str, Any] | None:
    """Parse one stringified map entry from a ``MapBundle_*.json`` dict."""
    if not isinstance(raw, str) or not raw.lstrip().startswith("{"):
        return None
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None
