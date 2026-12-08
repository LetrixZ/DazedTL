#!/usr/bin/env python3
"""Godot dialogue & localization helper: Dialogic (.dtl / .json), Dialogue Manager (.dialogue), and gdre_tools wrapper.

Complements ``unpack_godot_pck.py``, ``pack_godot_pck.py``, ``extract_japanese_texts.py``,
and ``inject_japanese_texts.py`` in this folder.

Subcommands:
  recover   Invoke external ``gdre_tools`` (Godot RE Tools) to decompile/recover a project.
  extract   Extract translatable entries from Dialogic (.dtl/.json) & Dialogue Manager (.dialogue).
  patch     Apply translated JSON entries back into .dtl / .json / .dialogue files.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

JP_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]")

# Dialogic 2 (.dtl): optional speaker "Speaker: text" or narration, optional trailing [if ...]
RE_DTL_CHOICE = re.compile(r"^(\s*-\s+)(.+?)(\s*(?:\[.*\])?\s*)$")
RE_DTL_SPEAKER = re.compile(r"^(\s*)([^:\[\]#\s][^:\[\]]*?)(:\s+)(.+)$")
RE_DTL_EVENT_TEXT = re.compile(r"^(.*\btext\s*=\s*\")((?:[^\"\\]|\\.)*)(\".*)$")

# Dialogue Manager (.dialogue): "Speaker: Line", "- Choice", ignoring metadata/commands
RE_DM_SKIP = re.compile(r"^\s*(?:#|~|=>|if\b|elif\b|else:|while\b|do\b|set\b|using\b|match\b|when\b)")
RE_DM_CHOICE = re.compile(r"^(\s*-\s+)(.+?)(\s*(?:\[(?:if|else)[^\]]*\])?\s*(?:=>\s*\S+)?\s*(?:#.*)?)$")
RE_DM_LINE = re.compile(r"^(\s*)(?:([^:\s][^:]*?)(:\s+))?(.+?)$")


def _ensure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "buffer") and getattr(sys.stdout, "encoding", "").lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "buffer") and getattr(sys.stderr, "encoding", "").lower() != "utf-8":
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


def _atomic_write_text(dst: Path, text: str) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(text.encode("utf-8"))
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Dialogic 2 (.dtl)
# ---------------------------------------------------------------------------


def extract_dtl_text(text: str, rel_file: str, *, jp_only: bool = True) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("["):
            m_ev = RE_DTL_EVENT_TEXT.match(line)
            if m_ev:
                val = m_ev.group(2).replace('\\"', '"').replace("\\n", "\n")
                if not jp_only or JP_RE.search(val):
                    units.append(
                        {
                            "id": f"{rel_file}:L{line_no}:dtl_event",
                            "file": rel_file,
                            "line": line_no,
                            "format": "dtl_event",
                            "speaker": None,
                            "text": val,
                        }
                    )
            continue
        m_ch = RE_DTL_CHOICE.match(line)
        if m_ch:
            val = m_ch.group(2).strip()
            if not jp_only or JP_RE.search(val):
                units.append(
                    {
                        "id": f"{rel_file}:L{line_no}:dtl_choice",
                        "file": rel_file,
                        "line": line_no,
                        "format": "dtl_choice",
                        "speaker": None,
                        "text": val,
                    }
                )
            continue
        m_spk = RE_DTL_SPEAKER.match(line)
        if m_spk:
            speaker, val = m_spk.group(2).strip(), m_spk.group(4)
            if not jp_only or JP_RE.search(val):
                units.append(
                    {
                        "id": f"{rel_file}:L{line_no}:dtl_line",
                        "file": rel_file,
                        "line": line_no,
                        "format": "dtl_line",
                        "speaker": speaker,
                        "text": val,
                    }
                )
            continue
        if not jp_only or JP_RE.search(stripped):
            units.append(
                {
                    "id": f"{rel_file}:L{line_no}:dtl_narration",
                    "file": rel_file,
                    "line": line_no,
                    "format": "dtl_narration",
                    "speaker": None,
                    "text": stripped,
                }
            )
    return units


def apply_dtl_translations(text: str, rel_file: str, translations: dict[str, str]) -> tuple[str, int]:
    has_crlf = "\r\n" in text
    lines = text.splitlines()
    replaced = 0
    prefix = f"{rel_file}:L"
    for uid, en in translations.items():
        if not uid.startswith(prefix):
            continue
        parts = uid[len(prefix) :].split(":")
        try:
            idx = int(parts[0]) - 1
        except ValueError:
            continue
        if idx < 0 or idx >= len(lines):
            continue
        kind = parts[1]
        line = lines[idx]
        if kind == "dtl_event":
            m = RE_DTL_EVENT_TEXT.match(line)
            if m:
                esc = en.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
                lines[idx] = f"{m.group(1)}{esc}{m.group(3)}"
                replaced += 1
        elif kind == "dtl_choice":
            m = RE_DTL_CHOICE.match(line)
            if m:
                lines[idx] = f"{m.group(1)}{en}{m.group(3)}"
                replaced += 1
        elif kind == "dtl_line":
            m = RE_DTL_SPEAKER.match(line)
            if m:
                lines[idx] = f"{m.group(1)}{m.group(2)}{m.group(3)}{en}"
                replaced += 1
        elif kind == "dtl_narration":
            indent = line[: len(line) - len(line.lstrip())]
            lines[idx] = f"{indent}{en}"
            replaced += 1
    eol = "\r\n" if has_crlf else "\n"
    trailing = eol if text.endswith(("\n", "\r")) else ""
    return eol.join(lines) + trailing, replaced


# ---------------------------------------------------------------------------
# Dialogic 1 (.json timelines)
# ---------------------------------------------------------------------------


def extract_dialogic_json(doc: dict[str, Any], rel_file: str, *, jp_only: bool = True) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    for idx, ev in enumerate(doc.get("events") or []):
        if not isinstance(ev, dict):
            continue
        ev_id = str(ev.get("event_id", ""))
        if ev_id == "dialogic_001" and isinstance(ev.get("text"), str):
            val = ev["text"]
            if not jp_only or JP_RE.search(val):
                units.append(
                    {
                        "id": f"{rel_file}#{idx}:text",
                        "file": rel_file,
                        "index": idx,
                        "field": "text",
                        "format": "dialogic_json",
                        "speaker": ev.get("character") or None,
                        "text": val,
                    }
                )
        elif ev_id in {"dialogic_010", "dialogic_011"}:
            for key in ("question", "choice"):
                if isinstance(ev.get(key), str):
                    val = ev[key]
                    if not jp_only or JP_RE.search(val):
                        units.append(
                            {
                                "id": f"{rel_file}#{idx}:{key}",
                                "file": rel_file,
                                "index": idx,
                                "field": key,
                                "format": "dialogic_json",
                                "speaker": None,
                                "text": val,
                            }
                        )
    return units


def apply_dialogic_json(doc: dict[str, Any], rel_file: str, translations: dict[str, str]) -> int:
    events = doc.get("events")
    if not isinstance(events, list):
        return 0
    replaced = 0
    prefix = f"{rel_file}#"
    for uid, en in translations.items():
        if not uid.startswith(prefix):
            continue
        idx_s, field = uid[len(prefix) :].split(":", 1)
        idx = int(idx_s)
        if 0 <= idx < len(events) and isinstance(events[idx], dict) and field in events[idx]:
            events[idx][field] = en
            replaced += 1
    return replaced


# ---------------------------------------------------------------------------
# Dialogue Manager (.dialogue)
# ---------------------------------------------------------------------------


def extract_dialogue_manager(text: str, rel_file: str, *, jp_only: bool = True) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        if not stripped or RE_DM_SKIP.match(line):
            continue
        m_ch = RE_DM_CHOICE.match(line)
        if m_ch:
            val = m_ch.group(2).strip()
            if not jp_only or JP_RE.search(val):
                units.append(
                    {
                        "id": f"{rel_file}:L{line_no}:dm_choice",
                        "file": rel_file,
                        "line": line_no,
                        "format": "dialogue_manager",
                        "speaker": None,
                        "text": val,
                    }
                )
            continue
        m_ln = RE_DM_LINE.match(line)
        if m_ln:
            speaker = m_ln.group(2)
            val = m_ln.group(4)
            if not jp_only or JP_RE.search(val):
                units.append(
                    {
                        "id": f"{rel_file}:L{line_no}:dm_line",
                        "file": rel_file,
                        "line": line_no,
                        "format": "dialogue_manager",
                        "speaker": speaker.strip() if speaker else None,
                        "text": val,
                    }
                )
    return units


def apply_dialogue_manager(text: str, rel_file: str, translations: dict[str, str]) -> tuple[str, int]:
    has_crlf = "\r\n" in text
    lines = text.splitlines()
    replaced = 0
    prefix = f"{rel_file}:L"
    for uid, en in translations.items():
        if not uid.startswith(prefix):
            continue
        parts = uid[len(prefix) :].split(":")
        try:
            idx = int(parts[0]) - 1
        except ValueError:
            continue
        if idx < 0 or idx >= len(lines):
            continue
        kind = parts[1]
        line = lines[idx]
        if kind == "dm_choice":
            m = RE_DM_CHOICE.match(line)
            if m:
                lines[idx] = f"{m.group(1)}{en}{m.group(3)}"
                replaced += 1
        elif kind == "dm_line":
            m = RE_DM_LINE.match(line)
            if m:
                indent = m.group(1)
                spk = f"{m.group(2)}{m.group(3)}" if m.group(2) else ""
                lines[idx] = f"{indent}{spk}{en}"
                replaced += 1
    eol = "\r\n" if has_crlf else "\n"
    trailing = eol if text.endswith(("\n", "\r")) else ""
    return eol.join(lines) + trailing, replaced


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _load_translations(path: Path) -> dict[str, str]:
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    if isinstance(raw, list):
        return {str(item["id"]): str(item["text"]) for item in raw if "id" in item and "text" in item}
    raise ValueError("Translations JSON must be an object or a list of {id, text}.")


def _cmd_recover(args: argparse.Namespace) -> int:
    exe = shutil.which("gdre_tools") or shutil.which("gdre_tools.exe")
    if not exe:
        raise RuntimeError(
            "gdre_tools was not found on PATH. Download Godot RE Tools to recover encrypted/compiled scripts "
            "(see tools/THIRD-PARTY.md)."
        )
    cmd = [exe, "--headless", f"--recover={Path(args.pck_or_exe).resolve()}", f"--output={Path(args.output).resolve()}"]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=False)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr or proc.stdout)
        return proc.returncode or 1
    print(proc.stdout.strip() or f"Recovered Godot project to {args.output}")
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    units: list[dict[str, Any]] = []
    jp_only = not args.all_strings
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        suf = path.suffix.lower()
        if suf == ".dtl":
            units.extend(extract_dtl_text(path.read_text(encoding="utf-8-sig"), rel, jp_only=jp_only))
        elif suf == ".dialogue":
            units.extend(extract_dialogue_manager(path.read_text(encoding="utf-8-sig"), rel, jp_only=jp_only))
        elif suf == ".json":
            try:
                doc = json.loads(path.read_text(encoding="utf-8-sig"))
            except json.JSONDecodeError:
                continue
            if isinstance(doc, dict) and "events" in doc:
                units.extend(extract_dialogic_json(doc, rel, jp_only=jp_only))
    _atomic_write_text(Path(args.output), json.dumps(units, ensure_ascii=False, indent=2) + "\n")
    print(f"Extracted {len(units)} Godot dialogue units to {args.output}")
    return 0


def _cmd_patch(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    translations = _load_translations(Path(args.translations))
    total = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        suf = path.suffix.lower()
        if suf == ".dtl":
            patched, count = apply_dtl_translations(path.read_text(encoding="utf-8-sig"), rel, translations)
            if count:
                _atomic_write_text(path, patched)
                total += count
        elif suf == ".dialogue":
            patched, count = apply_dialogue_manager(path.read_text(encoding="utf-8-sig"), rel, translations)
            if count:
                _atomic_write_text(path, patched)
                total += count
        elif suf == ".json":
            try:
                doc = json.loads(path.read_text(encoding="utf-8-sig"))
            except json.JSONDecodeError:
                continue
            if isinstance(doc, dict) and "events" in doc:
                count = apply_dialogic_json(doc, rel, translations)
                if count:
                    _atomic_write_text(path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
                    total += count
    print(f"Applied {total} Godot dialogue replacements under {root}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Godot Dialogic / Dialogue Manager / gdre_tools helper.")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("recover", help="Run gdre_tools --headless --recover on a .pck/.exe.")
    sp.add_argument("pck_or_exe")
    sp.add_argument("output")
    sp.set_defaults(func=_cmd_recover)

    sp = sub.add_parser("extract", help="Extract .dtl, Dialogic .json, and .dialogue strings.")
    sp.add_argument("root")
    sp.add_argument("output")
    sp.add_argument("--all", dest="all_strings", action="store_true")
    sp.set_defaults(func=_cmd_extract)

    sp = sub.add_parser("patch", help="Patch translations into .dtl, Dialogic .json, and .dialogue files.")
    sp.add_argument("root")
    sp.add_argument("translations")
    sp.set_defaults(func=_cmd_patch)
    return p


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdout()
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
