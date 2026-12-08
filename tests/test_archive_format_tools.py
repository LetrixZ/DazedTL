"""Hermetic tests for Feature 2 archive and gettext tools."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS_TOOLS = (
    ROOT
    / "backend"
    / "dazedtl"
    / "engine"
    / "data"
    / "skills"
    / "game-translation"
    / "tools"
)
CHECK_TOOLS_PATH = (
    ROOT
    / "backend"
    / "dazedtl"
    / "engine"
    / "data"
    / "skills"
    / "game-translation"
    / "scripts"
    / "check_tools.py"
)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ArchiveFormatToolsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.evb = _load_module(
            "evb_tool",
            SKILLS_TOOLS / "Game Archives" / "Enigma Virtual Box" / "evb_tool.py",
        )
        cls.asar = _load_module(
            "asar_tool",
            SKILLS_TOOLS / "Game Archives" / "Electron ASAR" / "asar_tool.py",
        )
        cls.gettext = _load_module(
            "gettext_tool", SKILLS_TOOLS / "Text QA and Glossary" / "gettext_tool.py"
        )
        cls.livemaker = _load_module(
            "livemaker_tool",
            SKILLS_TOOLS / "Game Archives" / "LiveMaker" / "livemaker_tool.py",
        )

    def test_find_evb_magic_requires_pe_and_signature(self) -> None:
        self.assertIsNone(
            self.evb.find_evb_magic(b"NOT_PE" + b"\x00" * 80 + b"EVB\x00")
        )
        self.assertIsNone(self.evb.find_evb_magic(b"MZ" + b"\x00" * 100))
        payload = b"MZ" + b"\x00" * 0x50 + b"EVB\x00trailer"
        self.assertEqual(self.evb.find_evb_magic(payload), 0x52)

    def test_asar_pack_read_and_json_pointer_roundtrip(self) -> None:
        files = {
            "app/config.json": b'{"title":"hello","a/b":"foo~bar"}',
            "nested/sub/bin.dat": b"\x00\x01\x02\x03",
        }
        blob = self.asar.pack_asar_bytes(files)
        unpacked = self.asar.read_asar_bytes(blob)
        self.assertEqual(unpacked, files)

        doc = {
            "meta": {"speaker": "アリス", "tag": "ascii"},
            "items": ["こんにちは", "skip"],
        }
        hits = self.asar.collect_json_strings(doc, jp_only=True)
        self.assertEqual(
            hits,
            [("/meta/speaker", "アリス"), ("/items/0", "こんにちは")],
        )
        self.asar.set_json_pointer(doc, "/meta/speaker", "Alice")
        self.asar.set_json_pointer(doc, "/items/0", "Hello")
        self.assertEqual(doc["meta"]["speaker"], "Alice")
        self.assertEqual(doc["items"][0], "Hello")

    def test_gettext_po_update_and_mo_roundtrip(self) -> None:
        po_text = 'msgctxt "menu"\nmsgid "開始"\nmsgstr ""\n\nmsgid "終了"\nmsgstr ""\n'
        entries = self.gettext.parse_po(po_text)
        self.assertEqual(len(entries), 2)
        updated = self.gettext.update_po(
            po_text,
            {"menu\x04開始": "Start", "終了": "Quit"},
        )
        reparsed = self.gettext.parse_po(updated)
        self.assertEqual(reparsed[0]["msgstr"], "Start")
        self.assertEqual(reparsed[1]["msgstr"], "Quit")

        mo_bytes = self.gettext.build_mo(reparsed)
        mo_entries = self.gettext.parse_mo(mo_bytes)
        self.assertEqual(
            {(e["msgctxt"], e["msgid"]): e["msgstr"] for e in mo_entries},
            {("menu", "開始"): "Start", ("", "終了"): "Quit"},
        )

    def test_livemaker_archive_discovery_and_lmlsb_csv_patch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "game.exe").write_bytes(b"MZ")
            (root / "game.dat").write_bytes(b"VF")
            (root / "game.ext").write_bytes(b"EXT")
            info = self.livemaker.find_livemaker_archives(root)
            self.assertEqual(info["executables"], ["game.exe"])
            self.assertEqual(info["dat_archives"], ["game.dat"])
            self.assertEqual(info["ext_archives"], ["game.ext"])

        csv_in = "ID,Name,Text\n1,ヒロイン,おはよう\n2,,SystemOK\n"
        rows = self.livemaker.extract_lmlsb_csv_rows(csv_in, "0001.lsb")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["speaker"], "ヒロイン")
        self.assertEqual(rows[0]["text"], "おはよう")
        patched_csv, replaced = self.livemaker.apply_lmlsb_csv_rows(
            csv_in,
            "0001.lsb",
            {rows[0]["id"]: "Good morning"},
        )
        self.assertEqual(replaced, 1)
        self.assertIn("Good morning", patched_csv)
        self.assertIn("SystemOK", patched_csv)

    def test_check_tools_passes(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(CHECK_TOOLS_PATH)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
