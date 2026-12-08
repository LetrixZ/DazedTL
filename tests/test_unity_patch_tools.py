"""Hermetic tests for tools/Unity Asset Patcher/unity_patch.py and check_tools.py."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSET_PATCHER_DIR = (
    ROOT
    / "backend"
    / "dazedtl"
    / "engine"
    / "data"
    / "skills"
    / "game-translation"
    / "tools"
    / "Unity Asset Patcher"
)
TOOL_PATH = ASSET_PATCHER_DIR / "unity_patch.py"
MANAGED_TOOL_PATH = ASSET_PATCHER_DIR / "managed_patch.py"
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


class UnityPatchToolsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_module("unity_patch", TOOL_PATH)
        cls.managed = _load_module("managed_patch", MANAGED_TOOL_PATH)

    def test_composite_key_prevents_cross_file_collision(self) -> None:
        edits = [
            {
                "assets_file": "Game_Data\\sharedassets0.assets",
                "path_id": 42,
                "field": "m_text",
                "value": "A",
            },
            {
                "assets_file": "Game_Data/sharedassets1.assets",
                "path_id": 42,
                "field": "m_text",
                "value": "B",
            },
        ]
        grouped = self.mod.group_edits_by_file(edits)
        self.assertEqual(
            set(grouped.keys()),
            {"Game_Data/sharedassets0.assets", "Game_Data/sharedassets1.assets"},
        )
        self.assertEqual(grouped["Game_Data/sharedassets0.assets"][42][0]["value"], "A")
        self.assertEqual(grouped["Game_Data/sharedassets1.assets"][42][0]["value"], "B")

    def test_ress_exact_range_splice_preserves_surrounding_bytes(self) -> None:
        original = b"HEADER--" + b"\x11\x22\x33\x44" + b"--TAIL"
        patched = self.mod.splice_ress(original, 8, 4, b"\xaa\xbb\xcc\xdd")
        self.assertEqual(patched, b"HEADER--" + b"\xaa\xbb\xcc\xdd" + b"--TAIL")
        self.assertEqual(len(patched), len(original))

    def test_ress_splice_rejects_size_or_bounds_mismatch(self) -> None:
        original = b"0123456789"
        with self.assertRaises(ValueError):
            self.mod.splice_ress(original, 2, 4, b"abc")
        with self.assertRaises(ValueError):
            self.mod.splice_ress(original, 8, 4, b"abcd")

    def test_verify_objects_detects_mutated_untouched_object(self) -> None:
        orig = {1: b"alpha", 2: b"beta-untouched", 3: b"gamma"}
        good = {1: b"ALPHA", 2: b"beta-untouched", 3: b"gamma"}
        self.assertEqual(
            self.mod.verify_objects(
                orig,
                good,
                {1},
                readback_checks={1: {"m_text": "ALPHA"}},
                patched_values_by_id={1: {"m_text": "ALPHA"}},
            ),
            [],
        )

        zeroed = {1: b"ALPHA", 2: b"", 3: b"gamma"}
        errors = self.mod.verify_objects(orig, zeroed, {1})
        self.assertTrue(
            any("Untouched object path_id=2 mutated" in err for err in errors)
        )

    def test_field_path_traversal_and_overrides(self) -> None:
        tree = {
            "m_enableAutoSizing": False,
            "m_fontSizeMin": 12.0,
            "entries": [
                {"dialogueText": "a"},
                {"dialogueText": "b"},
                {"dialogueText": "old"},
            ],
        }
        self.mod.set_field_path(tree, "entries[2].dialogueText", "new")
        self.mod.set_field_path(tree, "m_enableAutoSizing", True)
        self.mod.set_field_path(tree, "m_fontSizeMin", 8.5)
        self.assertEqual(
            self.mod.get_field_path(tree, "entries[2].dialogueText"), "new"
        )
        self.assertTrue(tree["m_enableAutoSizing"])
        self.assertEqual(tree["m_fontSizeMin"], 8.5)

    def test_preserve_bom_and_reject_cr_in_tmp(self) -> None:
        self.assertEqual(self.mod.preserve_bom("\ufeffid,text", "id,en"), "\ufeffid,en")
        self.assertEqual(self.mod.preserve_bom("id,text", "\ufeffid,en"), "id,en")
        self.assertEqual(self.mod.validate_tmp_text("Line 1\nLine 2"), "Line 1\nLine 2")
        with self.assertRaises(ValueError):
            self.mod.validate_tmp_text("Line 1\r\nLine 2")
        self.assertEqual(
            self.mod.validate_tmp_text("Line 1\r\nLine 2", allow_cr=True),
            "Line 1\r\nLine 2",
        )

    def test_check_tools_reports_unity_asset_patcher_present(self) -> None:
        result = subprocess.run(
            [sys.executable, str(CHECK_TOOLS_PATH)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertNotIn(
            "MISSING  tools/Unity Asset Patcher/unity_patch.py", result.stdout
        )
        self.assertNotIn(
            "MISSING  tools/Unity Asset Patcher/managed_patch.py", result.stdout
        )
        self.assertNotIn(
            "MISSING  tools/Unity Asset Patcher/managed/ManagedPatcher.csproj",
            result.stdout,
        )

    def test_managed_plan_normalization_and_validation(self) -> None:
        plan = {
            "edits": [
                {
                    "source": "園咲凛",
                    "target": "Rin Sonozaki",
                    "at": ["06000012:4", "06000012:1a"],
                },
                {
                    "old": "射精回数:{0}回",
                    "new": "Ejaculations: {0}",
                    "dll": "Assembly-CSharp-firstpass.dll",
                },
            ]
        }
        grouped = self.managed.normalize_managed_plan(plan)
        self.assertEqual(
            set(grouped.keys()),
            {"Assembly-CSharp.dll", "Assembly-CSharp-firstpass.dll"},
        )
        self.assertEqual(
            grouped["Assembly-CSharp.dll"],
            [
                {
                    "source": "園咲凛",
                    "target": "Rin Sonozaki",
                    "at": "06000012:4,06000012:1a",
                }
            ],
        )
        self.assertEqual(
            grouped["Assembly-CSharp-firstpass.dll"],
            [{"source": "射精回数:{0}回", "target": "Ejaculations: {0}"}],
        )
        with self.assertRaises(ValueError):
            self.managed.normalize_managed_plan([{"source": "a", "target": "b\r\nc"}])
        allowed = self.managed.normalize_managed_plan(
            [{"source": "a", "target": "b\r\nc", "allow_cr": True}]
        )
        self.assertEqual(allowed["Assembly-CSharp.dll"][0]["target"], "b\r\nc")

    def test_managed_filter_jp_and_resolve_dll(self) -> None:
        records = [
            {"text": "Climaxes: {0}"},
            {"text": "……。", "context": "A::B"},
            {"text": "園咲凛", "context": "C::D"},
        ]
        filtered = self.managed.filter_jp_records(records)
        self.assertEqual([r["text"] for r in filtered], ["……。", "園咲凛"])

        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp)
            dll = game / "MyGame_Data" / "Managed" / "Assembly-CSharp.dll"
            dll.parent.mkdir(parents=True)
            dll.write_bytes(b"MZ")
            found, root, rel = self.managed.resolve_managed_dll(game)
            self.assertEqual(found, dll.resolve())
            self.assertEqual(root, game.resolve())
            self.assertEqual(rel, Path("MyGame_Data/Managed/Assembly-CSharp.dll"))

            with self.assertRaises(FileNotFoundError):
                self.managed.resolve_managed_dll(game, "Missing.dll")


if __name__ == "__main__":
    unittest.main()
