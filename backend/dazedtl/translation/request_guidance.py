"""Per-request glossary/voice filtering and deterministic pre-QA linting."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from dazedtl.languages import reading

from . import result_checks


def read_game_glossary(source_root: str | Path) -> str:
    """Reads the game's shared glossary markdown if present, else empty string."""
    from util.paths import GAME_GLOSSARY_RELATIVE, read_guidance_file

    path = Path(source_root) / GAME_GLOSSARY_RELATIVE
    return read_guidance_file(path) if path.is_file() else ""


def matched_guidance(
    glossary_text: str,
    sources: dict[str, str],
    speakers: dict[str, str | None] | None = None,
    *,
    limit: int = 40,
) -> dict[str, list[str]]:
    """Filters *glossary_text* down to active speakers' voice notes and terms
    mentioned in *sources* (or *speakers*)."""
    if not glossary_text or not glossary_text.strip():
        return {}
    from util.rpgmaker_qa_glossary import (
        aliases,
        character_notes,
        glossary_lines,
        mentions,
    )

    notes = character_notes(glossary_text)
    matched_speakers: list[str] = []
    seen_lines: set[str] = set()
    for speaker in (speakers or {}).values():
        if not isinstance(speaker, str) or not speaker.strip():
            continue
        found = notes.get(speaker.strip().casefold())
        if found is None:
            continue
        _english, whole_line = found
        if whole_line not in seen_lines:
            seen_lines.add(whole_line)
            matched_speakers.append(whole_line)

    joined = "\n".join(
        [
            *(text for text in sources.values() if isinstance(text, str) and text),
            *(
                speaker
                for speaker in (speakers or {}).values()
                if isinstance(speaker, str) and speaker.strip()
            ),
        ]
    )
    matched_terms: list[str] = []
    if joined:
        for pairs, whole_line, _section, _is_base in glossary_lines(glossary_text):
            if whole_line in seen_lines:
                continue
            if any(
                mentions(joined, alias) for jp, _en in pairs for alias in aliases(jp)
            ):
                seen_lines.add(whole_line)
                matched_terms.append(whole_line)
                if len(matched_terms) >= limit:
                    break

    result: dict[str, list[str]] = {}
    if matched_speakers:
        result["speakers"] = matched_speakers
    if matched_terms:
        result["terms"] = matched_terms
    return result


def lint_batch(
    glossary_text: str,
    batch_id: str,
    request_sha256: str,
    sources: dict[str, str],
    translations: dict[str, str],
    *,
    source_language: str = "Japanese",
    target_language: str = "English",
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Runs Text QA's deterministic text-only rules on one accepted batch."""
    rows = [
        {
            "source_id": uid,
            "batch": batch_id,
            "request_sha256": request_sha256,
            "source": src,
            "translation": translations[uid],
        }
        for uid, src in sources.items()
        if uid in translations
    ]
    if not rows:
        return []
    with reading(source_language, target_language):
        found = result_checks.hits(rows, glossary_text, target_language)
    hints: list[dict[str, Any]] = []
    for hit in found[:limit]:
        entry: dict[str, Any] = {
            "rule": hit["rule"],
            "unit_ids": [unit["unit"] for unit in hit["units"]],
        }
        for key in ("proposed", "note", "terms", "pronouns"):
            if key in hit:
                entry[key] = hit[key]
        hints.append(entry)
    return hints
