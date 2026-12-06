"""Carries a translation onto a new official release by its data, not its lines.

Git merges formatted JSON line by line, and game data repeats the same lines
in every command, so a command the release inserts can line up against a
translated one and conflict; resolving that by hunk then drops the
translation. Here the old and new releases line up by value instead: whatever
the new release left as it was keeps its translation, and whatever it changed
comes from the release untranslated, to be translated again.

Translations record their source beside the text they changed, under
``_original``. A record keeps those notes for the fields whose translation
carries over; a field whose translation the release changes comes back whole
from the release, so no note names text that is no longer there.

Plugin settings and plugin command arguments hold JSON inside strings, such
as a whole quest list in one value; those merge by the values inside too, so
a release that adds a quest keeps the translation of the quests it left.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Iterable, Mapping
from difflib import SequenceMatcher
from pathlib import PurePosixPath

from util import rpgmaker_bundles
from util.rpgmaker_blocks import NOTES, ROWS

ORIGINAL = "_original"
_MISSING = object()
# The key under which expand() holds a string's JSON, and the original raw
# text when the string was multiline/pretty-printed so untouched entries stay
# byte-identical on collapse().
_NESTED = "\0json"
NESTED_RAW = "\0json_raw"


class _Unsafe(Exception):
    """The translation changed the data's shape, so values cannot line up."""


def expand(value):
    """The value with each string that holds a JSON object or array opened up,
    when writing that JSON back gives the same text (or for multiline JSON
    objects, keeping the original raw text for untouched round-trips);
    collapse() writes it back."""
    if isinstance(value, str):
        if value[:1] in ("[", "{"):
            try:
                inner = json.loads(value)
            except ValueError:
                return value
            if isinstance(inner, (dict, list)):
                if _compact(inner) == value:
                    return {_NESTED: expand(inner)}
                if isinstance(inner, dict) and "\n" in value:
                    return {_NESTED: expand(inner), NESTED_RAW: value}
        return value
    if isinstance(value, dict):
        return {key: expand(item) for key, item in value.items()}
    if isinstance(value, list):
        return [expand(item) for item in value]
    return value


def collapse(value):
    if isinstance(value, dict):
        if _nested(value):
            collapsed = collapse(value[_NESTED])
            raw = value.get(NESTED_RAW)
            if isinstance(raw, str):
                try:
                    if json.loads(raw) == collapsed:
                        return raw
                except ValueError:
                    pass
            return _compact(collapsed)
        return {key: collapse(item) for key, item in value.items()}
    if isinstance(value, list):
        return [collapse(item) for item in value]
    return value


def _compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _nested(value) -> bool:
    return isinstance(value, dict) and _NESTED in value


def merge_value(base, translation, release, *, drop_unsafe: bool = False):
    """The release's value with the translation of everything it left
    unchanged, or None when the translation changed the value's shape."""
    try:
        return collapse(
            _merge(
                expand(base),
                expand(translation),
                expand(release),
                drop_unsafe=drop_unsafe,
            )
        )
    except _Unsafe:
        return None


def merge_json(base: bytes, translated: bytes, official: bytes) -> str | None:
    """The new release with the translation of everything it left unchanged,
    or None when the files cannot merge by value: not JSON, a translation
    that added or removed data, or a release file not in the prepared or
    compact bundle format.

    Prepared game data is formatted one value per line, and the merged file
    keeps that format; compact bundle JSON keeps its single-line format; a file
    an engine keeps in another layout is left to Git's line merge.
    """
    try:
        release = official.decode("utf-8")
        old, translation, new = (
            json.loads(raw.decode("utf-8-sig")) for raw in (base, translated, official)
        )
    except (UnicodeDecodeError, ValueError):
        return None
    stripped = release.rstrip("\n")
    if stripped == _format(new):
        formatter = _format
    elif stripped == _compact(new):
        formatter = _compact
    else:
        return None
    merged = merge_value(old, translation, new)
    if merged is None:
        return None
    return formatter(merged) + release[len(stripped) :]


def _format(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=4)


def _plain(value):
    """A value without translation notes or raw-text metadata, as releases hold it."""
    if isinstance(value, dict):
        return {
            key: _plain(item)
            for key, item in value.items()
            if key not in NOTES and key != NESTED_RAW
        }
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def _merge(old, translation, new, *, drop_unsafe: bool = False):
    try:
        if _nested(translation) != _nested(old):
            # The translation wrote the JSON text another way, so the values
            # inside cannot line up; the text merges as one value.
            return copy.deepcopy(translation if _plain(old) == _plain(new) else new)
        plain_old, plain_translation = _plain(old), _plain(translation)
        if type(plain_translation) is not type(plain_old):
            raise _Unsafe
        if plain_old == _plain(new):
            # The release left it as it was: the translation's stays.
            return copy.deepcopy(translation)
        if plain_translation == plain_old:
            return copy.deepcopy(new)
        if isinstance(old, dict) and isinstance(new, dict):
            return _merge_record(old, translation, new, drop_unsafe=drop_unsafe)
        if isinstance(old, list) and isinstance(new, list):
            return _merge_list(old, translation, new, drop_unsafe=drop_unsafe)
        # A value the release changed is the release's, translated or not.
        return copy.deepcopy(new)
    except _Unsafe:
        if drop_unsafe:
            return copy.deepcopy(new)
        raise


def _merge_record(old, translation, new, *, drop_unsafe: bool = False):
    if translation.keys() - NOTES - {NESTED_RAW} != old.keys() - NOTES - {NESTED_RAW}:
        raise _Unsafe
    merged = {
        key: (
            copy.deepcopy(value)
            if key == NESTED_RAW
            else _merge(old[key], translation[key], value, drop_unsafe=drop_unsafe)
            if key in old
            else copy.deepcopy(value)
        )
        for key, value in new.items()
        if key not in NOTES
    }
    notes = translation.get(ORIGINAL, _MISSING)
    if notes is _MISSING:
        return merged
    translated = [
        key
        for key in old
        if key not in NOTES and key != NESTED_RAW and _plain(translation[key]) != _plain(old[key])
    ]
    dropped = {
        key
        for key in translated
        if key not in merged or _plain(merged[key]) != _plain(translation[key])
    }
    for key in dropped:
        if key in new:
            merged[key] = copy.deepcopy(new[key])
    if not dropped:
        merged[ORIGINAL] = copy.deepcopy(notes)
        if ROWS in translation:
            merged[ROWS] = translation[ROWS]
    elif isinstance(notes, dict):
        # Notes keyed by field keep the fields whose translation carried over.
        kept = {key: copy.deepcopy(value) for key, value in notes.items() if key not in dropped}
        if kept:
            merged[ORIGINAL] = kept
    return merged


def _key(item) -> str:
    return json.dumps(_plain(item), ensure_ascii=False, sort_keys=True)


def _merge_list(old, translation, new, *, drop_unsafe: bool = False):
    if len(translation) != len(old):
        raise _Unsafe
    matcher = SequenceMatcher(None, [_key(item) for item in old], [_key(item) for item in new])
    merged = []
    for operation, start, end, new_start, new_end in matcher.get_opcodes():
        if operation == "equal":
            merged.extend(copy.deepcopy(translation[index]) for index in range(start, end))
        elif operation == "replace" and end - start == new_end - new_start:
            # Entries changed in place, such as a command whose text changed.
            merged.extend(
                _merge(
                    old[start + offset],
                    translation[start + offset],
                    new[new_start + offset],
                    drop_unsafe=drop_unsafe,
                )
                for offset in range(end - start)
            )
        else:
            # Entries the release inserted, removed or regrouped are its own.
            merged.extend(copy.deepcopy(new[index]) for index in range(new_start, new_end))
    return merged


def bundle_source_map(
    path: str,
    official_doc: object,
    base_files: Mapping[str, tuple[str, str]],
    translated_files: Mapping[str, tuple[str, str]],
    official_files: Mapping[str, tuple[str, str]],
) -> dict[str, str]:
    """Map keys in a newly added data bundle to removed standalone files."""
    if not rpgmaker_bundles.is_data_bundle(path) or not isinstance(official_doc, dict):
        return {}
    bundle_dir = PurePosixPath(path).parent
    removed_by_name: dict[str, str] = {}
    for candidate in base_files:
        if candidate in translated_files and candidate not in official_files:
            cand_path = PurePosixPath(candidate)
            if cand_path.parent == bundle_dir:
                removed_by_name[cand_path.name.casefold()] = candidate
    if not removed_by_name:
        return {}
    matched: dict[str, str] = {}
    for key in official_doc:
        if not isinstance(key, str):
            continue
        target_name = rpgmaker_bundles.bundle_entry_filename(path, key)
        if target_name is None:
            continue
        src_path = removed_by_name.get(target_name.casefold())
        if src_path is not None:
            matched[key] = src_path
    return matched


def merge_bundle_from_removed(
    path: str,
    official_bytes: bytes,
    base_files: Mapping[str, tuple[str, str]],
    translated_files: Mapping[str, tuple[str, str]],
    official_files: Mapping[str, tuple[str, str]],
    read_blobs: Callable[[Iterable[str]], Mapping[str, bytes]],
) -> bytes | None:
    """Carry translations from removed standalone JSON files into a new bundle."""
    if not rpgmaker_bundles.is_data_bundle(path):
        return None
    try:
        release = official_bytes.decode("utf-8")
        official_doc = json.loads(release.lstrip("\ufeff"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(official_doc, dict):
        return None

    matched = bundle_source_map(path, official_doc, base_files, translated_files, official_files)
    changed_keys = {
        key: src_path
        for key, src_path in matched.items()
        if base_files[src_path][1] != translated_files[src_path][1]
    }
    if not changed_keys:
        return None

    needed_oids = {
        oid
        for src_path in changed_keys.values()
        for oid in (base_files[src_path][1], translated_files[src_path][1])
    }
    blobs = read_blobs(needed_oids)
    is_map = rpgmaker_bundles.is_map_bundle(path)
    merged_bundle = dict(official_doc)
    any_carried = False

    for key, src_path in changed_keys.items():
        base_raw = blobs.get(base_files[src_path][1])
        tr_raw = blobs.get(translated_files[src_path][1])
        if base_raw is None or tr_raw is None:
            continue
        try:
            base_doc = json.loads(base_raw.decode("utf-8-sig"))
            tr_doc = json.loads(tr_raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            continue
        official_entry = official_doc[key]
        if is_map:
            off_doc = rpgmaker_bundles.parse_map_bundle_entry(official_entry)
            if off_doc is None:
                continue
            merged_doc = merge_value(base_doc, tr_doc, off_doc, drop_unsafe=True)
            if merged_doc is not None and merged_doc != off_doc:
                merged_bundle[key] = _compact(merged_doc)
                any_carried = True
        else:
            merged_val = merge_value(base_doc, tr_doc, official_entry, drop_unsafe=True)
            if merged_val is not None and merged_val != official_entry:
                merged_bundle[key] = merged_val
                any_carried = True

    if not any_carried:
        return None
    stripped = release.rstrip("\n")
    formatter = _format if stripped == _format(official_doc) else _compact
    return (formatter(merged_bundle) + release[len(stripped) :]).encode("utf-8")
