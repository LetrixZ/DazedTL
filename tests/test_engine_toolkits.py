"""Hermetic unit tests for Ren'Py, Godot Dialogue, and RM2k/2k3 LCF toolkits."""

from __future__ import annotations

import importlib.util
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


if __name__ == "__main__":
    unittest.main()
