"""Hermetic unit tests for Ren'Py, Godot Dialogue, and RM2k/2k3 LCF toolkits."""

from __future__ import annotations

import importlib.util
import struct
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


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class EngineToolkitsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.renpy = _load_module("renpy_tool", SKILLS_TOOLS / "RenPy" / "renpy_tool.py")
        cls.godot = _load_module(
            "godot_dialogue_tool",
            SKILLS_TOOLS / "C++" / "Godot" / "godot_dialogue_tool.py",
        )
        cls.lcf = _load_module(
            "lcf_tool",
            SKILLS_TOOLS / "RPG Maker 2000-2003" / "lcf_tool.py",
        )
        cls.alicesoft = _load_module(
            "alicesoft_tool",
            SKILLS_TOOLS / "C++" / "AliceSoft" / "alicesoft_tool.py",
        )
        cls.artemis = _load_module(
            "artemis_tool",
            SKILLS_TOOLS / "C++" / "Artemis" / "artemis_tool.py",
        )
        cls.nscripter = _load_module(
            "nscripter_tool",
            SKILLS_TOOLS / "C++" / "NScripter" / "nscripter_tool.py",
        )

    def test_renpy_rpa_roundtrip_and_rpy_layers(self) -> None:
        payloads = {
            "game/script.rpy": 'alice "おはよう"\n'.encode(),
            "game/ui.png": b"\x89PNG\r\n\x1a\n",
        }
        blob = self.renpy.pack_rpa_bytes(payloads, key=0x12345678)
        self.assertEqual(self.renpy.read_rpa_bytes(blob), payloads)

        rpy = (
            "screen prefs():\n"
            '    textbutton _("音量設定") action NullAction()\n'
            "label start:\n"
            "    menu:\n"
            '        "先へ進む":\n'
            '            alice "こんにちは [player]!"\n'
            "translate japanese strings:\n"
            '    old "保存"\n'
            '    new "保存"\n'
        )
        units = self.renpy.extract_rpy_text(rpy, "script.rpy")
        kinds = [u["kind"] for u in units]
        self.assertEqual(kinds, ["screen", "choice", "dialogue", "string_table"])
        edits = {
            units[0]["id"]: "Volume",
            units[1]["id"]: "Continue",
            units[2]["id"]: "Hello [player]!",
            units[3]["id"]: "Save",
        }
        patched, count = self.renpy.apply_rpy_translations(rpy, "script.rpy", edits)
        self.assertEqual(count, 4)
        self.assertIn('textbutton _("Volume")', patched)
        self.assertIn('"Continue":', patched)
        self.assertIn('alice "Hello [player]!"', patched)
        self.assertIn('new "Save"', patched)

    def test_godot_dialogic_dtl_json_and_dialogue_manager(self) -> None:
        dtl = (
            '[background arg="res://bg.png"]\n'
            "alice: こんにちは！\n"
            "- 選択肢A [if {ok}]\n"
            "ナレーション行\n"
        )
        units = self.godot.extract_dtl_text(dtl, "intro.dtl")
        self.assertEqual(
            [u["format"] for u in units], ["dtl_line", "dtl_choice", "dtl_narration"]
        )
        patched, cnt = self.godot.apply_dtl_translations(
            dtl,
            "intro.dtl",
            {
                units[0]["id"]: "Hello!",
                units[1]["id"]: "Option A",
                units[2]["id"]: "Narration",
            },
        )
        self.assertEqual(cnt, 3)
        self.assertIn("alice: Hello!", patched)
        self.assertIn("- Option A [if {ok}]", patched)
        self.assertIn("Narration\n", patched)

        doc = {
            "events": [
                {"event_id": "dialogic_001", "character": "Alice", "text": "セリフ"},
                {"event_id": "dialogic_010", "question": "どうする？"},
            ]
        }
        j_units = self.godot.extract_dialogic_json(doc, "ep1.json")
        self.assertEqual(len(j_units), 2)
        self.assertEqual(
            self.godot.apply_dialogic_json(
                doc,
                "ep1.json",
                {j_units[0]["id"]: "Dialogue", j_units[1]["id"]: "What do you do?"},
            ),
            2,
        )
        self.assertEqual(doc["events"][0]["text"], "Dialogue")
        self.assertEqual(doc["events"][1]["question"], "What do you do?")

        dm = "~ start\n# comment\nbob: おはよう\n- 行く => next\n"
        dm_units = self.godot.extract_dialogue_manager(dm, "chat.dialogue")
        self.assertEqual([u["text"] for u in dm_units], ["おはよう", "行く"])
        dm_patched, dm_cnt = self.godot.apply_dialogue_manager(
            dm,
            "chat.dialogue",
            {dm_units[0]["id"]: "Morning", dm_units[1]["id"]: "Go"},
        )
        self.assertEqual(dm_cnt, 2)
        self.assertIn("bob: Morning", dm_patched)
        self.assertIn("- Go => next", dm_patched)

    def test_lcf_ber_and_map_unit_roundtrip(self) -> None:
        for val in (0, 1, 127, 128, 10110, 16384, 1234567):
            enc = self.lcf.encode_ber(val)
            dec, pos = self.lcf.decode_ber(enc, 0)
            self.assertEqual((dec, pos), (val, len(enc)))

        cmds = [
            {
                "code": 10110,
                "indent": 0,
                "string": "こんにちは、勇者！".encode("cp932"),
                "params": [],
                "terminal": False,
            },
            {
                "code": 20110,
                "indent": 0,
                "string": "二行目".encode("cp932"),
                "params": [],
                "terminal": False,
            },
            {"code": 0, "indent": 0, "string": b"", "params": [], "terminal": True},
        ]
        ev_blob = self.lcf.serialize_event_commands(cmds)
        page_rec = [(52, ev_blob)]
        pages_arr = self.lcf.encode_array_records([(1, page_rec)])
        events_arr = self.lcf.encode_array_records([(1, [(5, pages_arr)])])
        lmu_bytes = (
            self.lcf.encode_ber(len(b"LcfMapUnit"))
            + b"LcfMapUnit"
            + self.lcf.encode_chunks([(81, events_arr)])
        )

        units = self.lcf.extract_lcf_strings(lmu_bytes, "Map0001.lmu", encoding="cp932")
        self.assertEqual(len(units), 2)
        patched_lmu, replaced = self.lcf.patch_lcf_bytes(
            lmu_bytes,
            "Map0001.lmu",
            {units[0]["id"]: "Hello, hero!", units[1]["id"]: "Line two"},
            encoding="cp932",
        )
        self.assertEqual(replaced, 2)
        reparsed = self.lcf.extract_lcf_strings(
            patched_lmu, "Map0001.lmu", encoding="cp932", jp_only=False
        )
        self.assertEqual([u["text"] for u in reparsed], ["Hello, hero!", "Line two"])

    def test_alicesoft_ald_and_ain_roundtrip(self) -> None:
        ald_files = {"001.txt": b"abc", "voice.bin": b"\x00\x11\x22\x33"}
        ald_blob = self.alicesoft.pack_ald_bytes(ald_files)
        self.assertEqual(self.alicesoft.read_ald_bytes(ald_blob), ald_files)

        raw_ain = (
            b"VERS"
            + struct.pack("<I", 5)
            + b"STR0"
            + struct.pack("<I", 2)
            + "システム".encode("cp932")
            + b"\x00"
            + b"ascii\x00"
            + b"MSG0"
            + struct.pack("<I", 1)
            + "おはようございます".encode("cp932")
            + b"\x00"
        )
        ai2_blob = self.alicesoft.wrap_ai2_bytes(raw_ain)
        units = self.alicesoft.extract_ain_strings(ai2_blob)
        self.assertEqual(
            [(u["id"], u["text"]) for u in units],
            [("STR0:0", "システム"), ("MSG0:0", "おはようございます")],
        )

        patched_ai2, cnt = self.alicesoft.patch_ain_bytes(
            ai2_blob,
            {"STR0:0": "System", "MSG0:0": "Good morning"},
        )
        self.assertEqual(cnt, 2)
        reparsed = self.alicesoft.extract_ain_strings(patched_ai2, jp_only=False)
        self.assertEqual(
            [u["text"] for u in reparsed], ["System", "ascii", "Good morning"]
        )

    def test_artemis_pfs_pf8_and_ast_roundtrip(self) -> None:
        pfs_files = {"script/001.ast": b"hello", "bg/sky.png": b"\x89PNG"}
        pf8_blob = self.artemis.pack_pfs_bytes(pfs_files, version="pf8")
        self.assertEqual(self.artemis.read_pfs_bytes(pf8_blob), pfs_files)

        ast_text = (
            "ast = {\n"
            "  block_0001 = {\n"
            '    name = { name = "アリサ" },\n'
            "    ja = {\n"
            '      "今日はいい天気だね。",\n'
            "    },\n"
            "    select = {\n"
            '      "散歩する",\n'
            "    },\n"
            "  }\n"
            "}\n"
        )
        units = self.artemis.extract_ast_text(ast_text, "001.ast")
        self.assertEqual([u["kind"] for u in units], ["name", "line", "line"])
        patched, cnt = self.artemis.apply_ast_translations(
            ast_text,
            "001.ast",
            {
                units[0]["id"]: "Alisa",
                units[1]["id"]: "Nice weather today.",
                units[2]["id"]: "Go for a walk",
            },
        )
        self.assertEqual(cnt, 3)
        self.assertIn('name = { name = "Alisa" }', patched)
        self.assertIn('"Nice weather today.",', patched)
        self.assertIn('"Go for a walk",', patched)

    def test_nscripter_sar_nsa_dat_and_script_roundtrip(self) -> None:
        files = {"img/bg.bmp": b"BM123", "se/click.wav": b"RIFF"}
        self.assertEqual(
            self.nscripter.read_sar_bytes(self.nscripter.pack_sar_bytes(files)),
            files,
        )
        self.assertEqual(
            self.nscripter.read_nsa_bytes(self.nscripter.pack_nsa_bytes(files)),
            files,
        )

        dat = self.nscripter.xor_nscript_dat(b"*start\n")
        self.assertNotEqual(dat, b"*start\n")
        self.assertEqual(self.nscripter.xor_nscript_dat(dat), b"*start\n")

        script = (
            "*start\n"
            'lsp 0,":a;img.bmp",0,0\n'
            "こんにちは、世界。\\\n"
            'select "進む",*next,"戻る",*back\n'
        )
        units = self.nscripter.extract_nscript_text(script, "0.txt")
        self.assertEqual([u["kind"] for u in units], ["line", "select", "select"])
        patched, cnt = self.nscripter.apply_nscript_translations(
            script,
            "0.txt",
            {
                units[0]["id"]: "Hello, world.\\",
                units[1]["id"]: "Proceed",
                units[2]["id"]: "Back",
            },
        )
        self.assertEqual(cnt, 3)
        self.assertIn("Hello, world.\\", patched)
        self.assertIn('select "Proceed",*next,"Back",*back', patched)


if __name__ == "__main__":
    unittest.main()
