"""Deterministic built-in Unity adapter: scan game text into source units.

The *scan* is the app's own extraction pass over a Unity game's serialized
files (``.assets``/``level*``/bundles), its managed assemblies and its
Texture2Ds. It is deterministic: the same game yields the same units in the
same order on every machine, with no assistant-written extractor in between.
*Investigation* stays Len's work, but only for the residue the scan reports:
census text no unit holds, strings the managed-sink gate set aside,
unreadable or protected files, and PlayMaker state machines.

Mapping to the source-units contract: a unit's scene is one serialized
object, its group the asset file holding it, and its ID the location
``unity:<asset file>|<pathId>|<field path>`` (managed strings:
``managed:<dll>|<context>|<key>``). Speaker and kind come from typetree
evidence only -- sibling speaker/name fields, the object's name, the field
path and the component type -- and stay unknown/null without it. Kind rules:
``m_text``/label/title fields of TMP/UI components are ``ui``; dialogue-like
fields (``dialogue``, ``message``, ``line``, ``content``, ``comment``) are
``dialogue`` with an evidenced speaker, else ``unknown``; ``description``
fields are ``narration``.

Injection writes standalone patches: asset edits in the plan format the
``unity_patch.py`` patcher verifies (read-back checked, Addressables catalog
CRC synced for bundles), managed edits in the ``managed_patch.py`` plan
format (``#US`` heap rebuilt by the dnlib helper). This module owns the scan
and the plans; the verified writers stay the one implementation of patching.

Research note: gate/sink behavior was checked against the reference tool's
observable artifacts (its workspace scan records and worker strings name the
visible text types -- ``UnityEngine.UI.Text``, ``GUIText``,
``TMPro.TextMeshProUGUI`` -- and the PlayMaker ``actionData`` walks). Formats
were matched; no code was copied. Rejected alternatives: a Guided Unity
module (its file machinery fits binary assets poorly), calling the reference
tool's sidecars at runtime (absent or changed on users' machines), and
transliterating its code (brittle, and not ours to ship).
"""

from __future__ import annotations

import gc
import json
import re
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from dazedtl import system
from dazedtl.languages import JAPANESE
from dazedtl.storage import write_json

from . import census
from .files import project_path
from .project import WORK

VERSION = 1
SCAN_VERSION = 1
DEFAULT_OUTPUT = WORK + "/work/unity-units.json"
REPORT_OUTPUT = WORK + "/work/unity-scan.json"
MANAGED_DEFAULT = "Assembly-CSharp.dll"

_ASSET_SUFFIXES = (".assets", ".bundle", ".unity3d", ".aba")
_SKIP_DIRS = frozenset(
    {".git", ".dazedtl", "bepinex", "melonloader", "monobleedingedge", "managed"}
)
# Field path segments whose string values name files or code, not text the
# player reads.
_GATED_SEGMENTS = frozenset({"guid", "m_script", "shader", "m_shader"})
_PATH_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".ogg", ".wav", ".mp3", ".mp4", ".ttf", ".otf",
    ".shader", ".mat", ".prefab", ".unity", ".asset", ".bundle", ".anim",
    ".controller", ".fontsettings",
)  # fmt: skip
# Sinks (direct or through helpers) that put a managed string on screen.
_VISIBLE_SINKS = (
    "set_text",
    "settext",
    "textmeshpro",
    "tmp_text",
    "unityengine.ui.text",
    "unityengine.guitext",
    "guicontent",
    "unityengine.gui.",
)
_LOG_SINKS = (
    "debug::log",
    "debug::logw",
    "string::format",
    "console::writeline",
    "::format",
)
_SPEAKER_KEYS = (
    "speaker", "charactername", "character_name", "nameplate", "displayname",
    "display_name", "speakername", "speaker_name",
)  # fmt: skip
_DIALOGUE_PARTS = (
    "dialogue",
    "message",
    "line",
    "content",
    "comment",
    "script_text",
    "body",
)
_UI_LEAVES = frozenset(
    {"m_text", "text", "title", "label", "caption", "button", "header", "placeholder"}
)
_TOKEN = re.compile(r"<[^<>]+>|\{\d+\}|%[@sd]|%%|\[[^\[\]]+\]")
_ENGINE_ASSEMBLY_PREFIXES = (
    "unityengine.", "unityeditor", "system.", "mscorlib", "netstandard",
    "mono.", "microsoft.", "bepinex", "harmony",
)  # fmt: skip
_MAX_TEXTURES = 2000
_MAX_TEXTURE_PIXELS = 4_000_000


def _tip(value: str, limit: int) -> str:
    """*value* shortened to *limit* from the middle, keeping its tail."""
    if len(value) <= limit:
        return value
    head = limit // 2
    tail = limit - head - 1
    return value[:head] + "…" + value[-tail:]


def has_source(text: Any, language: str = JAPANESE) -> bool:
    """Whether *text* holds source-language text by the census's own rule."""
    return isinstance(text, str) and bool(
        text.strip() and (census.runs(text, language) or census.marks(text, language))
    )


def gated_reason(field_path: str, text: str) -> str | None:
    """Why a typetree string at *field_path* is not player text, or None."""
    segments = [
        part.split("[")[0].strip().casefold()
        for part in re.split(r"[.\[\]]", field_path)
        if part.strip()
    ]
    if segments and segments[-1] in _GATED_SEGMENTS:
        return "code_or_identifier_field"
    stripped = text.strip()
    if (
        " " not in stripped
        and ("/" in stripped or "\\" in stripped)
        and stripped.casefold().endswith(_PATH_SUFFIXES)
    ):
        return "file_path"
    return None


def walk_strings(node: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Every string of a typetree as ``(field path, text)``, in stored order."""
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from walk_strings(value, f"{path}.{key}" if path else str(key))
    elif isinstance(node, (list, tuple)):
        for index, value in enumerate(node):
            yield from walk_strings(value, f"{path}[{index}]")


def tokens_of(text: str, kind: str | None = None) -> list[str]:
    """The markup/placeholder tokens *text* holds, each once, in order.
    A ui label's bracket span is label text, such as a save slot's,
    not a code: bracket spans are tokens only outside ui units, while
    markup stays protected on labels too."""
    tokens = list(dict.fromkeys(_TOKEN.findall(text)))
    if kind == "ui":
        tokens = [token for token in tokens if not token.startswith("[")]
    return tokens


def _speaker_of(tree: dict[str, Any]) -> str | None:
    """The speaker a typetree evidences through a sibling name field."""
    for key, value in tree.items():
        if (
            isinstance(key, str)
            and key.casefold().replace(" ", "_") in _SPEAKER_KEYS
            and isinstance(value, str)
        ):
            cleaned = value.strip()
            if cleaned and not any(char in cleaned for char in "\r\n\0"):
                return cleaned
    return None


def _kind_of(field_path: str, speaker: str | None) -> str:
    leaf = re.split(r"[.\[\]]", field_path)[-1].casefold()
    if leaf.replace(" ", "_") in _SPEAKER_KEYS or leaf == "m_name":
        return "ui"
    if leaf in ("description", "desc", "narration", "explanation"):
        return "narration"
    if speaker and any(part in field_path.casefold() for part in _DIALOGUE_PARTS):
        return "dialogue"
    if leaf in _UI_LEAVES or leaf.endswith("text") and "m_" in leaf:
        return "ui"
    if any(part in leaf for part in _DIALOGUE_PARTS):
        return "unknown"
    return "unknown"


def _unit(
    asset_file: str,
    path_id: Any,
    field_path: str,
    text: str,
    kind: str,
    speaker: str | None,
) -> dict[str, Any]:
    identity = _tip(f"unity:{asset_file}|{path_id}|{field_path}", 240)
    unit: dict[str, Any] = {
        "id": identity,
        "group": _tip(asset_file, 200),
        "scene": _tip(f"{asset_file}#{path_id}", 200),
        "source": text,
        "kind": kind,
        "speaker": None if kind == "ui" else speaker,
    }
    tokens = [token for token in tokens_of(text, kind) if token in text]
    if tokens:
        unit["tokens"] = tokens
    return unit


def units_from_tree(
    asset_file: str,
    path_id: Any,
    type_name: str,
    tree: Any,
    *,
    language: str = JAPANESE,
) -> list[dict[str, Any]]:
    """The scan units of one serialized object read as a typetree."""
    if type_name == "TextAsset":
        text = tree.get("m_Script") if isinstance(tree, dict) else None
        # A TextAsset is read whole; its name evidences no speaker.
        if isinstance(text, str) and has_source(text, language):
            return [_unit(asset_file, path_id, "m_Script", text, "unknown", None)]
        return []
    if not isinstance(tree, dict):
        return []
    speaker = _speaker_of(tree)
    units = []
    for field_path, text in walk_strings(tree):
        if not has_source(text, language):
            continue
        if gated_reason(field_path, text):
            continue
        if field_path.lstrip(".") == "m_Name":
            kind = "ui"
        else:
            kind = _kind_of(field_path, speaker)
        units.append(_unit(asset_file, path_id, field_path, text, kind, speaker))
    return units


def playmaker_fields(field_path: str, type_name: str = "", name: str = "") -> bool:
    """Whether a field or object belongs to a PlayMaker state machine."""
    lowered = field_path.casefold()
    return (
        "actiondata" in lowered
        or "playmaker" in lowered
        or "playmaker" in type_name.casefold()
        or "playmaker" in name.casefold()
    )


def classify_managed_sink(record: dict[str, Any]) -> tuple[bool, str]:
    """Whether a managed string reaches the screen, and why not if it doesn't."""
    sinks = [
        str(sink).casefold()
        for sink in [
            *(record.get("sinks") or []),
            *(record.get("deepSinks") or []),
        ]
        if isinstance(sink, str)
    ]
    for group in record.get("siteGroups") or []:
        if isinstance(group, dict):
            sinks.extend(
                str(sink).casefold()
                for sink in group.get("sinks") or []
                if isinstance(sink, str)
            )
    if any(marker in sink for sink in sinks for marker in _VISIBLE_SINKS):
        return True, "visible_sink"
    if not sinks:
        return False, "no_sink"
    if all(any(log in sink for log in _LOG_SINKS) for sink in sinks):
        return False, "log_or_format_sink"
    return False, "unresolved_sink"


def managed_units(
    dll_rel: str,
    records: list[dict[str, Any]],
    *,
    language: str = JAPANESE,
    rescue_keys: frozenset[str] = frozenset(),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Visible-sink managed strings as units, the rest as the sink report.

    A record whose ``key`` is in *rescue_keys* is included whatever its sink,
    as ``unknown`` kind: that is the rescue path for a wrongly gated string.
    """
    units = []
    excluded = []
    for record in records:
        text = record.get("text")
        if not isinstance(text, str) or not has_source(text, language):
            continue
        context = str(record.get("context") or "")
        key = str(record.get("key") or text)
        visible, reason = classify_managed_sink(record)
        rescued = key in rescue_keys or text in rescue_keys
        if not visible and not rescued:
            excluded.append(
                {
                    "key": key,
                    "context": context,
                    "reason": reason,
                    "text": text,
                    "sinks": record.get("sinks") or [],
                    "deep_sinks": record.get("deepSinks") or [],
                }
            )
            continue
        kind = "ui" if visible and not rescued else "unknown"
        unit: dict[str, Any] = {
            "id": _tip(f"managed:{dll_rel}|{context}|{key}", 240),
            "group": _tip(dll_rel, 200),
            "scene": _tip(f"{dll_rel}#{context}", 200),
            "source": text,
            "kind": kind,
            "speaker": None,
        }
        tokens = tokens_of(text, kind)
        if tokens:
            unit["tokens"] = tokens
        units.append(unit)
    return units, excluded


def discover(root: Path) -> list[Path]:
    """The game's serialized files, game-relative sorted, skipping tool and
    DazedTL folders. Texture/audio ``.ress`` streams hold no text."""
    root = Path(root)
    found = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part.casefold() in _SKIP_DIRS for part in rel.parts[:-1]):
            continue
        name = path.name.casefold()
        if (
            name.endswith(_ASSET_SUFFIXES)
            or re.fullmatch(r"level\d+", path.stem.casefold())
            or name.startswith("globalgamemanagers")
        ):
            found.append(path)
    return sorted(found, key=lambda p: p.relative_to(root).as_posix().casefold())


def managed_dlls(root: Path) -> list[Path]:
    """The game's own managed assemblies (Mono), never engine assemblies."""
    root = Path(root)
    found = []
    for path in sorted(root.rglob("*.dll")):
        rel = path.relative_to(root)
        if "managed" not in [part.casefold() for part in rel.parts[:-1]]:
            continue
        name = path.stem.casefold()
        if any(name.startswith(prefix) for prefix in _ENGINE_ASSEMBLY_PREFIXES):
            continue
        found.append(path)
    return found


def _tools_dir() -> Path:
    return (
        Path(__file__).resolve().parent.parent
        / "engine"
        / "data"
        / "skills"
        / "game-translation"
        / "tools"
        / "Unity Asset Patcher"
    )


def managed_records(dll: Path) -> list[dict[str, Any]]:
    """A DLL's ``ldstr`` literals with sinks, from the dnlib lister."""
    script = _tools_dir() / "managed_patch.py"
    with system.staging_folder(dll.parent, "dazedtl-unity-list-") as folder:
        out = folder / "literals.json"
        proc = system.run(
            [
                sys.executable,
                str(script),
                "list",
                str(dll),
                "--jp-only",
                "--out",
                str(out),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            raise ValueError(
                (proc.stderr or proc.stdout or "managed lister failed").strip()[:400]
            )
        data = json.loads(out.read_text(encoding="utf-8-sig"))
    return data if isinstance(data, list) else []


def _font_chars(tree: Any) -> set[str]:
    """The characters a font object's character table covers."""
    chars: set[str] = set()
    for _path, text in walk_strings(tree):
        if len(text) == 1:
            chars.add(text)
    for node in _nodes(tree):
        if isinstance(node, dict):
            for key in ("m_Character", "m_Unicode", "m_CharacterCode", "unicode"):
                value = node.get(key)
                if isinstance(value, str) and len(value) == 1:
                    chars.add(value)
                elif isinstance(value, int) and 0 < value < 0x110000:
                    chars.add(chr(value))
    return chars


def _nodes(node: Any) -> Iterator[Any]:
    yield node
    if isinstance(node, dict):
        for value in node.values():
            yield from _nodes(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _nodes(value)


def missing_glyphs(chars: set[str], fonts: dict[str, set[str]]) -> dict[str, list[str]]:
    """Per font, the sorted *chars* its table does not cover."""
    return {
        name: sorted(char for char in chars if char not in covered)
        for name, covered in fonts.items()
    }


def native_census(
    root: Path, files: list[Path] | None = None, *, language: str = JAPANESE
) -> dict[str, Any]:
    """Japanese occurrence counts read from the serialized files themselves.

    Strings sit in these files as UTF-8 (assets) or UTF-16LE (managed
    metadata), so both decodings are counted; this is an occurrence census
    for the residue, never a source of units."""
    root = Path(root)
    entries = []
    total = 0
    for path in files if files is not None else discover(root):
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        counts: Counter[str] = Counter()
        for decoded in (
            raw.decode("utf-8", errors="ignore"),
            raw.decode("utf-16-le", errors="ignore"),
        ):
            counts.update(census.runs(decoded, language))
        runs_total = sum(counts.values())
        total += runs_total
        entries.append(
            {
                "file": path.relative_to(root).as_posix(),
                "runs": runs_total,
                "texts": dict(sorted(counts.items())),
            }
        )
    return {"version": SCAN_VERSION, "total_runs": total, "entries": entries}


def uncovered(
    units: list[dict[str, Any]], native: dict[str, Any]
) -> list[dict[str, Any]]:
    """Census occurrence texts no scan unit holds, with their counts."""
    held: Counter[str] = Counter()
    for unit in units:
        held.update(census.runs(unit["source"]))
    missing = []
    for entry in native.get("entries") or []:
        for text, count in (entry.get("texts") or {}).items():
            left = count - held.get(text, 0)
            if left > 0:
                held[text] = 0
                missing.append({"file": entry["file"], "text": text, "count": left})
    return sorted(missing, key=lambda row: (row["file"], row["text"]))


def remap_units(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> dict[str, Any]:
    """Map old unit IDs to the new scan's: exact ID first, then the same
    asset file and field path with the same source text (a moved pathId).
    Old units with no match are reported, never dropped silently."""
    by_id = {unit["id"]: unit for unit in new}

    def location(unit: dict[str, Any]) -> tuple[str, str, str] | None:
        parts = str(unit["id"]).split("|")
        if len(parts) < 3 or not parts[0].startswith("unity:"):
            return None
        return (parts[0][len("unity:") :], "|".join(parts[2:]), unit["source"])

    by_location: dict[tuple[str, str, str], str] = {}
    for unit in new:
        place = location(unit)
        if place and place not in by_location:
            by_location[place] = unit["id"]
    mapped: dict[str, str] = {}
    unmapped = []
    for unit in old:
        if unit["id"] in by_id and by_id[unit["id"]]["source"] == unit["source"]:
            mapped[unit["id"]] = unit["id"]
            continue
        place = location(unit)
        if place and place in by_location:
            mapped[unit["id"]] = by_location[place]
        else:
            unmapped.append(unit["id"])
    return {"mapped": mapped, "unmapped": unmapped}


def parse_asset_location(unit_id: str) -> tuple[str, int, str]:
    """``(asset file, pathId, field path)`` of an asset unit ID."""
    head, sep, rest = unit_id.partition("|")
    if not sep or not head.startswith("unity:"):
        raise ValueError(f"Not an asset unit ID: {unit_id!r}")
    path_id, sep, field = rest.partition("|")
    if not sep:
        raise ValueError(f"Not an asset unit ID: {unit_id!r}")
    return head[len("unity:") :], int(path_id), field


def asset_patch_plan(
    units: list[dict[str, Any]], translations: dict[str, str]
) -> dict[str, Any]:
    """Standalone asset edits for *translations*, in the patcher's format."""
    edits = []
    for unit in units:
        if unit["id"].startswith("unity:") and unit["id"] in translations:
            asset, path_id, field = parse_asset_location(unit["id"])
            value = translations[unit["id"]]
            edits.append(
                {
                    "assets_file": asset,
                    "path_id": path_id,
                    "field": field,
                    "value": value,
                    "text": value,
                }
            )
    return {"edits": edits}


def managed_patch_plan(
    units: list[dict[str, Any]],
    translations: dict[str, str],
    records_by_dll: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Managed DLL edits ``{dll, source, target, at}`` for *translations*."""
    edits = []
    for unit in units:
        if not unit["id"].startswith("managed:") or unit["id"] not in translations:
            continue
        parts = unit["id"][len("managed:") :].split("|")
        dll_rel = parts[0]
        key = parts[-1]
        source = unit["source"]
        target = translations[unit["id"]]
        at = ""
        for record in records_by_dll.get(dll_rel) or []:
            if (
                str(record.get("key") or record.get("text")) == key
                or record.get("text") == source
            ):
                sites = record.get("sites") or []
                at = ",".join(str(site) for site in sites)
                if not at:
                    at = ",".join(
                        str(group.get("at"))
                        for group in record.get("siteGroups") or []
                        if isinstance(group, dict) and group.get("at")
                    )
                break
        edits.append({"dll": dll_rel, "source": source, "target": target, "at": at})
    return {"edits": edits}


def _texture_record(
    asset_file: str, path_id: Any, name: Any, width: Any, height: Any
) -> dict[str, Any] | None:
    if not isinstance(width, int) or not isinstance(height, int):
        return None
    if width <= 0 or height <= 0 or width * height > _MAX_TEXTURE_PIXELS:
        return None
    return {
        "asset_file": asset_file,
        "path_id": int(path_id),
        "name": str(name or ""),
        "width": width,
        "height": height,
    }


def scan(
    root: Path,
    *,
    language: str = JAPANESE,
    managed: bool = True,
    progress: Any = lambda _message: None,
) -> dict[str, Any]:
    """Scan a Unity game: typetree and TextAsset units, managed units,
    texture inventory, font coverage, PlayMaker and unreadable reports, and
    the native census's uncovered residue. Returns ``{version, units,
    report}``; the report is saved beside the units by the operation."""
    root = Path(root).resolve()
    files = discover(root)
    units: list[dict[str, Any]] = []
    unreadable: list[dict[str, Any]] = []
    playmaker: list[dict[str, Any]] = []
    textures: list[dict[str, Any]] = []
    fonts: dict[str, set[str]] = {}
    typetrees = "unavailable"
    try:
        import UnityPy  # type: ignore[import-not-found]
    except ImportError:
        UnityPy = None  # type: ignore[assignment]
    if UnityPy is None:
        unreadable = [
            {"file": path.relative_to(root).as_posix(), "reason": "unitypy_unavailable"}
            for path in files
        ]
    else:
        tt_gen: Any = None
        try:
            from TypeTreeGeneratorAPI import (
                TypeTreeGenerator,  # type: ignore[import-not-found]
            )

            loader = getattr(TypeTreeGenerator, "load_local_game", None)
            if callable(loader):
                tt_gen = loader(str(root))
                typetrees = "typetreegeneratorapi"
        except Exception:  # noqa: BLE001 - unreadable files are reported, not fatal
            tt_gen = None
        for path in files:
            rel = path.relative_to(root).as_posix()
            progress(f"Scanning {rel}")
            try:
                env = UnityPy.load(str(path))
                if tt_gen is not None:
                    env.typetree_generator = tt_gen
            except Exception as exc:  # noqa: BLE001 - reported in the scan report
                unreadable.append({"file": rel, "reason": type(exc).__name__})
                continue
            objects = sorted(env.objects, key=lambda obj: int(obj.path_id))
            for obj in objects:
                type_name = obj.type.name
                path_id = int(obj.path_id)
                if type_name == "Texture2D" and len(textures) < _MAX_TEXTURES:
                    try:
                        data = obj.read()
                        record = _texture_record(
                            rel,
                            path_id,
                            getattr(data, "m_Name", ""),
                            getattr(data, "m_Width", None),
                            getattr(data, "m_Height", None),
                        )
                    except Exception:  # noqa: BLE001 - unreadable files are reported, not fatal
                        record = None
                    if record:
                        textures.append(record)
                    continue
                if type_name not in ("MonoBehaviour", "TextAsset"):
                    continue
                try:
                    tree = obj.read_typetree()
                except Exception:  # noqa: BLE001 - unreadable files are reported, not fatal
                    unreadable.append(
                        {
                            "file": rel,
                            "path_id": path_id,
                            "reason": "unreadable_typetree",
                        }
                    )
                    continue
                name = tree.get("m_Name") if isinstance(tree, dict) else ""
                if any(
                    playmaker_fields(field, type_name, str(name or ""))
                    for field, _text in walk_strings(tree)
                ) or playmaker_fields("", type_name, str(name or "")):
                    playmaker.append(
                        {"file": rel, "path_id": path_id, "name": str(name or "")}
                    )
                    # PlayMaker dialogue in actionData is residue for now;
                    # plain typetree strings of the object still scan.
                if "font" in type_name.casefold() or (
                    isinstance(tree, dict)
                    and any("character" in str(key).casefold() for key in tree)
                    and any("font" in str(key).casefold() for key in tree)
                ):
                    fonts[str(name or path_id)] = _font_chars(tree)
                units.extend(
                    units_from_tree(rel, path_id, type_name, tree, language=language)
                )
            # UnityPy keeps the file open; release it before the next file
            # (and before any later patch of the same game in this process).
            env = objects = obj = None
            gc.collect()
    sink_report: list[dict[str, Any]] = []
    managed_errors: list[dict[str, Any]] = []
    records_by_dll: dict[str, list[dict[str, Any]]] = {}
    if managed:
        for dll in managed_dlls(root):
            rel = dll.relative_to(root).as_posix()
            try:
                records = managed_records(dll)
            except Exception as exc:  # noqa: BLE001 - reported in the scan report
                managed_errors.append({"dll": rel, "reason": str(exc)[:200]})
                continue
            records_by_dll[rel] = records
            found, excluded = managed_units(rel, records, language=language)
            units.extend(found)
            sink_report.extend({**row, "dll": rel} for row in excluded)
    # Deterministic order regardless of loader object order: asset file,
    # then pathId, then field -- already the scan order for assets; managed
    # units follow their DLL's scan order.
    seen: set[str] = set()
    unique = []
    for unit in units:
        if unit["id"] in seen:
            continue
        seen.add(unit["id"])
        unique.append(unit)
    native = native_census(root, files, language=language)
    chars = {char for unit in unique for char in unit["source"] if ord(char) > 127}
    report = {
        "version": SCAN_VERSION,
        "files": len(files),
        "units": len(unique),
        "textures": textures,
        "texture_count": len(textures),
        "unreadable": unreadable,
        "playmaker": playmaker,
        "sink_report": sink_report,
        "managed_errors": managed_errors,
        "typetrees": typetrees,
        "native_census_runs": native["total_runs"],
        "uncovered": uncovered(unique, native),
        "fonts": {
            name: {
                "covered": len(covered),
                "missing_from_sources": missing_glyphs(chars, {name: covered})[name][
                    :200
                ],
            }
            for name, covered in sorted(fonts.items())
        },
        "source_characters": len(chars),
    }
    return {
        "version": VERSION,
        "units": unique,
        "report": report,
        "native_census": native,
    }


def extract(
    source: str | Path,
    *,
    language: str = JAPANESE,
    managed: bool = True,
    progress: Any = lambda _message: None,
) -> dict[str, Any]:
    """Scan *source* and return its units with the scan report."""
    root = Path(source).resolve()
    if not root.is_dir():
        raise ValueError("Choose the Unity game folder.")
    result = scan(root, language=language, managed=managed, progress=progress)
    if not result["units"] and result["report"]["unreadable"]:
        raise ValueError(
            "No Unity text could be scanned and "
            f"{len(result['report']['unreadable'])} file(s) were unreadable; "
            "see the scan report."
        )
    return result


def write_outputs(
    root: Path, result: dict[str, Any], output: str = DEFAULT_OUTPUT
) -> dict[str, str]:
    """Writes the units and scan report where organize already looks."""
    root = Path(root)
    units_path = project_path(root, output, exists=False)
    report_path = project_path(root, REPORT_OUTPUT, exists=False)
    write_json(units_path, {"version": VERSION, "units": result["units"]})
    write_json(report_path, result["report"])
    return {"output": output, "report": REPORT_OUTPUT}


def inject(
    root: Path, translations: dict[str, str], units: list[dict[str, Any]]
) -> dict[str, Any]:
    """Writes translations into a copy through the verified patchers.

    Asset edits go to ``unity_patch.py patch-text`` and managed edits to
    ``managed_patch.py patch``, both with their read-back verification and
    (for bundles) Addressables CRC sync. Returns what was applied."""
    root = Path(root).resolve()
    applied_assets = 0
    applied_managed = 0
    plan = asset_patch_plan(units, translations)
    if plan["edits"]:
        with system.staging_folder(root.parent, "dazedtl-unity-patch-") as folder:
            plan_path = folder / "asset-plan.json"
            write_json(plan_path, plan)
            proc = system.run(
                [
                    sys.executable,
                    str(_tools_dir() / "unity_patch.py"),
                    "patch-text",
                    str(root),
                    "--plan",
                    str(plan_path),
                    "--in-place",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode != 0:
                raise ValueError(
                    (proc.stderr or proc.stdout or "asset patch failed").strip()[:800]
                )
            applied_assets = len(plan["edits"])
    records_by_dll: dict[str, list[dict[str, Any]]] = {}
    for dll in managed_dlls(root):
        rel = dll.relative_to(root).as_posix()
        try:
            records_by_dll[rel] = managed_records(dll)
        except Exception:  # noqa: BLE001 - unreadable files are reported, not fatal
            records_by_dll[rel] = []
    plan_m = managed_patch_plan(units, translations, records_by_dll)
    if plan_m["edits"]:
        with system.staging_folder(root.parent, "dazedtl-unity-patch-") as folder:
            plan_path = folder / "managed-plan.json"
            write_json(plan_path, plan_m)
            proc = system.run(
                [
                    sys.executable,
                    str(_tools_dir() / "managed_patch.py"),
                    "patch",
                    str(root),
                    "--plan",
                    str(plan_path),
                    "--in-place",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode != 0:
                raise ValueError(
                    (proc.stderr or proc.stdout or "managed patch failed").strip()[:800]
                )
            applied_managed = len(plan_m["edits"])
    return {"assets": applied_assets, "managed": applied_managed}


def main() -> None:
    """The verify-adapter CLI: ``--game/--out`` extracts, ``--translations``
    injects into the named game copy."""
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--game", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--translations", type=Path)
    parser.add_argument("--units", type=Path)
    args = parser.parse_args()
    game = args.game.resolve()
    if args.translations:
        data = json.loads(args.translations.read_text(encoding="utf-8-sig"))
        translations = data.get("translations") if isinstance(data, dict) else None
        if not isinstance(translations, dict):
            raise SystemExit("Expected a JSON object with a 'translations' mapping.")
        units = []
        if args.units and args.units.is_file():
            units = json.loads(args.units.read_text(encoding="utf-8-sig")).get(
                "units", []
            )
        if not units:
            units = extract(game)["units"]
        print(json.dumps(inject(game, translations, units)))
        return
    if not args.out:
        raise SystemExit("--out is required when extracting.")
    result = extract(game)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(
            {"version": VERSION, "units": result["units"]}, ensure_ascii=False, indent=2
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"units": len(result["units"]), "report": result["report"]}))


if __name__ == "__main__":
    main()
