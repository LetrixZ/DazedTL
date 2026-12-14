"""Hermetic tests for the built-in Unity adapter (translation/unity_extract.py)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from dazedtl.translation import operations, organize, unity_extract


def _tree():
    return {
        "m_Name": "村長",
        "speakerName": "村長",
        "dialogue": {"lines": ["ようこそ、旅の者よ。", "いい天気だね。"]},
        "label": {"m_text": "話す"},
        "guid": "1234567890abcdef1234567890abcdef",
        "iconPath": "Assets/Textures/村の地図.png",
        "empty": "plain ascii",
    }


class UnityExtractTest(unittest.TestCase):
    def test_typetree_units_scene_group_evidence_and_gates(self):
        units = unity_extract.units_from_tree(
            "Game_Data/sharedassets0.assets", 42, "MonoBehaviour", _tree()
        )
        sources = [unit["source"] for unit in units]
        self.assertEqual(
            sources,
            ["村長", "村長", "ようこそ、旅の者よ。", "いい天気だね。", "話す"],
        )
        self.assertEqual(units[1]["kind"], "ui")
        by_source = {unit["source"]: unit for unit in units}
        self.assertEqual(
            by_source["ようこそ、旅の者よ。"]["id"],
            "unity:Game_Data/sharedassets0.assets|42|dialogue.lines[0]",
        )
        self.assertEqual(
            by_source["ようこそ、旅の者よ。"]["scene"],
            "Game_Data/sharedassets0.assets#42",
        )
        self.assertEqual(by_source["話す"]["kind"], "ui")
        self.assertEqual(by_source["ようこそ、旅の者よ。"]["speaker"], "村長")
        self.assertEqual(by_source["ようこそ、旅の者よ。"]["kind"], "dialogue")
        self.assertNotIn("guid", sources)
        organize.units_input({"version": 1, "units": units})

    def test_bracket_spans_are_not_tokens_of_ui_labels(self):
        # mesuushi-mimori (Unity, tool feedback): the token gate treated
        # bracket spans in slot labels as protected codes and refused two
        # legitimate translations. A ui label's brackets are its text;
        # a dialogue line's bracket span stays protected, and markup
        # stays protected on labels too.
        units = unity_extract.units_from_tree(
            "Game_Data/sharedassets0.assets",
            42,
            "MonoBehaviour",
            {
                "speakerName": "村長",
                "label": {"m_text": "[セーブ] データ"},
                "caption": {"m_text": "<b>話す</b>"},
                "dialogue": {"lines": ["[村長] ようこそ。"]},
            },
        )
        by_source = {unit["source"]: unit for unit in units}
        self.assertEqual(by_source["[セーブ] データ"]["kind"], "ui")
        self.assertNotIn("tokens", by_source["[セーブ] データ"])
        self.assertEqual(by_source["<b>話す</b>"].get("tokens"), ["<b>", "</b>"])
        self.assertEqual(by_source["[村長] ようこそ。"]["kind"], "dialogue")
        self.assertIn("[村長]", by_source["[村長] ようこそ。"].get("tokens", []))

    def test_textasset_reads_whole(self):
        units = unity_extract.units_from_tree(
            "Game_Data/sharedassets0.assets",
            7,
            "TextAsset",
            {"m_Name": "scenario", "m_Script": "一行目。\n二行目。"},
        )
        self.assertEqual(len(units), 1)
        self.assertEqual(units[0]["source"], "一行目。\n二行目。")
        self.assertTrue(units[0]["id"].endswith("|m_Script"))

    def test_managed_visible_sink_in_log_sink_reported_and_rescuable(self):
        records = [
            {
                "key": "k1",
                "text": "セーブする？",
                "context": "Menu::Awake",
                "sinks": ["TMPro.TextMeshProUGUI::set_text"],
                "deepSinks": [],
                "sites": ["0A"],
            },
            {
                "key": "k2",
                "text": "記録：{0}",
                "context": "Logger::PrintLogs",
                "sinks": ["UnityEngine.Debug::Log"],
                "deepSinks": ["System.String::Format"],
                "sites": ["0B"],
            },
        ]
        units, excluded = unity_extract.managed_units(
            "Game_Data/Managed/Assembly-CSharp.dll", records
        )
        self.assertEqual([unit["source"] for unit in units], ["セーブする？"])
        self.assertEqual(excluded[0]["reason"], "log_or_format_sink")
        rescued, _ = unity_extract.managed_units(
            "Game_Data/Managed/Assembly-CSharp.dll",
            records,
            rescue_keys=frozenset({"記録：{0}"}),
        )
        self.assertEqual(len(rescued), 2)
        self.assertEqual(rescued[1]["kind"], "unknown")

    def test_native_census_and_uncovered(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "Game_Data"
            data.mkdir()
            (data / "sharedassets0.assets").write_bytes(
                b"xx" + "こんにちは世界".encode() + b"yy" + "こんにちは世界".encode()
            )
            native = unity_extract.native_census(root)
            self.assertGreaterEqual(native["total_runs"], 2)
            units = [
                {
                    "id": "unity:Game_Data/sharedassets0.assets|1|m_text",
                    "group": "Game_Data/sharedassets0.assets",
                    "scene": "s",
                    "source": "こんにちは世界",
                    "kind": "ui",
                    "speaker": None,
                }
            ]
            missing = unity_extract.uncovered(units, native)
            row = next(r for r in missing if r["text"] == "こんにちは世界")
            self.assertEqual(row["count"], 1)

    def test_remap_moved_path_id_and_unmapped(self):
        old = [
            {
                "id": "unity:a.assets|1|m_text",
                "group": "a.assets",
                "scene": "a.assets#1",
                "source": "株",
                "kind": "ui",
                "speaker": None,
            },
            {
                "id": "unity:a.assets|2|m_text",
                "group": "a.assets",
                "scene": "a.assets#2",
                "source": "消えた",
                "kind": "ui",
                "speaker": None,
            },
        ]
        new = [{**old[0], "id": "unity:a.assets|9|m_text", "scene": "a.assets#9"}]
        result = unity_extract.remap_units(old, new)
        self.assertEqual(result["mapped"], {old[0]["id"]: "unity:a.assets|9|m_text"})
        self.assertEqual(result["unmapped"], [old[1]["id"]])

    def test_patch_plans(self):
        units = unity_extract.units_from_tree(
            "Game_Data/sharedassets0.assets", 42, "MonoBehaviour", _tree()
        )
        dialogue = next(u for u in units if u["source"] == "ようこそ、旅の者よ。")
        plan = unity_extract.asset_patch_plan(
            units, {dialogue["id"]: "Welcome, traveler."}
        )
        self.assertEqual(
            plan["edits"],
            [
                {
                    "assets_file": "Game_Data/sharedassets0.assets",
                    "path_id": 42,
                    "field": "dialogue.lines[0]",
                    "value": "Welcome, traveler.",
                    "text": "Welcome, traveler.",
                }
            ],
        )
        managed = [
            {
                "id": "managed:Game_Data/Managed/Assembly-CSharp.dll|Menu::Awake|k1",
                "group": "Game_Data/Managed/Assembly-CSharp.dll",
                "scene": "s",
                "source": "セーブする？",
                "kind": "ui",
                "speaker": None,
            }
        ]
        plan = unity_extract.managed_patch_plan(
            managed,
            {managed[0]["id"]: "Save?"},
            {
                "Game_Data/Managed/Assembly-CSharp.dll": [
                    {"key": "k1", "text": "セーブする？", "sites": ["0A"]}
                ]
            },
        )
        self.assertEqual(plan["edits"][0]["at"], "0A")
        self.assertEqual(plan["edits"][0]["target"], "Save?")

    def test_discovery_and_managed_dlls(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Game_Data/Managed").mkdir(parents=True)
            (root / "Game_Data/sharedassets0.assets").write_bytes(b"")
            (root / "Game_Data/level0").write_bytes(b"")
            (root / "Game_Data/Managed/Assembly-CSharp.dll").write_bytes(b"")
            (root / "Game_Data/Managed/UnityEngine.UI.dll").write_bytes(b"")
            names = [
                p.relative_to(root).as_posix() for p in unity_extract.discover(root)
            ]
            self.assertIn("Game_Data/sharedassets0.assets", names)
            self.assertIn("Game_Data/level0", names)
            self.assertEqual(
                [p.name for p in unity_extract.managed_dlls(root)],
                ["Assembly-CSharp.dll"],
            )

    def test_missing_glyphs_and_playmaker_detection(self):
        self.assertEqual(
            unity_extract.missing_glyphs({"あ", "z"}, {"font": {"あ"}}),
            {"font": ["z"]},
        )
        self.assertTrue(
            unity_extract.playmaker_fields("fsm.actionData.fsmStringParams[0]")
        )
        self.assertFalse(unity_extract.playmaker_fields("dialogue.lines[0]"))

    def test_scan_is_deterministic_with_fake_loader(self):
        class FakeObject:
            def __init__(self, path_id, type_name, tree, **attrs):
                self.path_id = path_id
                self.type = SimpleNamespace(name=type_name)
                self._tree = tree
                self._attrs = attrs

            def read_typetree(self):
                return self._tree

            def read(self):
                return SimpleNamespace(
                    m_Script=self._tree.get("m_Script", ""), **self._attrs
                )

        def load(_path):
            return SimpleNamespace(
                objects=[
                    FakeObject(42, "MonoBehaviour", _tree()),
                    FakeObject(
                        7,
                        "TextAsset",
                        {"m_Name": "scenario", "m_Script": "一行目。\n二行目。"},
                    ),
                    FakeObject(
                        9,
                        "Texture2D",
                        {},
                        m_Name="photo",
                        m_Width=64,
                        m_Height=64,
                    ),
                ]
            )

        fake_unitypy = SimpleNamespace(load=load)
        fake_tt = SimpleNamespace(
            TypeTreeGenerator=SimpleNamespace(
                load_local_game=lambda _root: (_ for _ in ()).throw(ValueError("no"))
            )
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Game_Data").mkdir()
            (root / "Game_Data/sharedassets0.assets").write_bytes(b"junk")
            with mock.patch.dict(
                sys.modules,
                {"UnityPy": fake_unitypy, "TypeTreeGeneratorAPI": fake_tt},
            ):
                first = unity_extract.scan(root, managed=False)
                second = unity_extract.scan(root, managed=False)
            self.assertEqual(first["units"], second["units"])
            self.assertGreater(len(first["units"]), 0)
            organize.units_input({"version": 1, "units": first["units"]})
            self.assertEqual(first["report"]["files"], 1)
            self.assertEqual(first["report"]["texture_count"], 1)

    def test_extract_raises_when_nothing_readable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Game_Data").mkdir()
            (root / "Game_Data/sharedassets0.assets").write_bytes(b"junk")
            with mock.patch.object(unity_extract, "scan") as scan:
                scan.return_value = {
                    "version": 1,
                    "units": [],
                    "report": {
                        "files": 1,
                        "unreadable": [{"file": "x", "reason": "protected"}],
                    },
                }
                with self.assertRaises(ValueError):
                    unity_extract.extract(root, managed=False)

    def test_operation_extract_unity_writes_units_and_report(self):
        units = unity_extract.units_from_tree(
            "Game_Data/sharedassets0.assets", 42, "MonoBehaviour", _tree()
        )
        report = {
            "version": 1,
            "files": 1,
            "units": len(units),
            "textures": [],
            "texture_count": 0,
            "unreadable": [],
            "playmaker": [],
            "sink_report": [],
            "managed_errors": [],
            "typetrees": "test",
            "native_census_runs": len(units),
            "uncovered": [],
            "fonts": {},
            "source_characters": 0,
        }
        extracted = {"version": 1, "units": units, "report": report}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game, workspace = root / "game", root / "workspace"
            (game / "Game_Data").mkdir(parents=True)
            (game / "Game_Data/sharedassets0.assets").write_bytes(b"junk")
            workspace.mkdir()
            from dazedtl.translation.jobs import RunStore

            store = RunStore(workspace)
            job = store.create("proj", {"kind": "operation"})
            engine = SimpleNamespace(git_status=lambda _s, _o: {"configured": False})
            with mock.patch.object(unity_extract, "extract", return_value=extracted):
                result = operations.execute(
                    engine,
                    workspace,
                    job,
                    {
                        "action": "extract_unity",
                        "source": str(game),
                        "options": {},
                        "arguments": {},
                    },
                    lambda: False,
                    lambda _m: None,
                )
            self.assertEqual(result["output"], unity_extract.DEFAULT_OUTPUT)
            self.assertEqual(result["units"], len(units))
            written = json.loads(
                (game / unity_extract.DEFAULT_OUTPUT).read_text(encoding="utf-8")
            )
            self.assertEqual(len(written["units"]), len(units))
            self.assertTrue((game / unity_extract.REPORT_OUTPUT).is_file())

    def test_cli_extract_writes_units_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Game_Data").mkdir()
            (root / "Game_Data/sharedassets0.assets").write_bytes(b"junk")
            out = root / "units.json"
            env = {**os.environ, "PYTHONPATH": str(ROOT / "backend")}
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "dazedtl.translation.unity_extract",
                    "--game",
                    str(root),
                    "--out",
                    str(out),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                env=env,
                cwd=str(ROOT / "backend"),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(out.is_file())
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["version"], 1)


if __name__ == "__main__":
    unittest.main()
