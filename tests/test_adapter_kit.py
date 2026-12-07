"""Starter adapter scaffolds and round-trip verifier (adapter_kit)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

from dazedtl.translation import adapter_kit
from dazedtl.translation.project import WORK


class AdapterKitTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.game = Path(folder.name) / "game"
        self.game.mkdir(parents=True)
        self.data_file = self.game / "script.json"
        self.original_data = [
            {"id": "u1", "scene": "s1", "source": "こんにちは{0}", "tokens": ["{0}"]},
            {"id": "u2", "scene": "s1", "source": "さようなら", "tokens": []},
        ]
        self.data_file.write_text(
            json.dumps(self.original_data, ensure_ascii=False), encoding="utf-8"
        )

    def _write_script(self, name: str, body: str) -> Path:
        path = self.game / WORK / "work/adapter" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return path

    def test_scaffold_adapter_generates_templates_and_guards_overwrite(self):
        """Catches missing engine templates or accidental overwrite of custom adapters."""
        for engine, expected in (
            ("TyranoScript", "tyrano"),
            ("Unity IL2CPP", "unity"),
            ("UnknownEngine", "generic"),
        ):
            self.assertEqual(adapter_kit.resolve_scaffold_engine(engine), expected)

        created = adapter_kit.scaffold_adapter(self.game, "tyrano")
        self.assertEqual(created["engine"], "tyrano")
        for rel in created["files"]:
            self.assertTrue((self.game / rel).is_file())
        with self.assertRaisesRegex(ValueError, "already exist"):
            adapter_kit.scaffold_adapter(self.game, "tyrano")
        overwritten = adapter_kit.scaffold_adapter(self.game, "unity", overwrite=True)
        self.assertEqual(overwritten["engine"], "unity")

    def test_verify_adapter_passes_clean_roundtrip_and_leaves_game_untouched(self):
        """Catches false failures on valid adapters or mutations to the real game."""
        extract = self._write_script(
            "extract.py",
            """import argparse, json
from pathlib import Path
p = argparse.ArgumentParser(); p.add_argument("--game", required=True); p.add_argument("--out", required=True)
a = p.parse_args()
rows = json.loads((Path(a.game) / "script.json").read_text(encoding="utf-8"))
Path(a.out).write_text(json.dumps({"version": 1, "units": rows}, ensure_ascii=False), encoding="utf-8")
""",
        )
        inject = self._write_script(
            "inject.py",
            """import argparse, json
from pathlib import Path
p = argparse.ArgumentParser(); p.add_argument("--game", required=True); p.add_argument("--translations", required=True)
a = p.parse_args()
tl = json.loads(Path(a.translations).read_text(encoding="utf-8"))["translations"]
target = Path(a.game) / "script.json"
rows = json.loads(target.read_text(encoding="utf-8"))
for r in rows:
    if r["id"] in tl:
        r["source"] = tl[r["id"]]
target.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
""",
        )
        before = self.data_file.read_bytes()
        result = adapter_kit.verify_adapter(
            self.game,
            [sys.executable, str(extract), "--game", "{game}", "--out", "{units}"],
            [
                sys.executable,
                str(inject),
                "--game",
                "{game}",
                "--translations",
                "{translations}",
            ],
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["unit_count"], 2)
        self.assertEqual(
            result["checks"],
            {
                "schema": True,
                "deterministic": True,
                "identity_roundtrip": True,
                "canary_roundtrip": True,
            },
        )
        self.assertEqual(self.data_file.read_bytes(), before)

    def test_verify_adapter_catches_nondeterminism_and_broken_injection(self):
        """Catches non-deterministic extractors and shifted/mangled injectors."""
        nondet = self._write_script(
            "nondet.py",
            """import argparse, json, time
from pathlib import Path
p = argparse.ArgumentParser(); p.add_argument("--game", required=True); p.add_argument("--out", required=True)
a = p.parse_args()
rows = [{"id": "u1", "scene": "s1", "source": str(time.time_ns())}]
Path(a.out).write_text(json.dumps({"version": 1, "units": rows}), encoding="utf-8")
""",
        )
        bad_det = adapter_kit.verify_adapter(
            self.game,
            [sys.executable, str(nondet), "--game", "{game}", "--out", "{units}"],
        )
        self.assertFalse(bad_det["ok"])
        self.assertFalse(bad_det["checks"]["deterministic"])

        extract = self._write_script(
            "extract_ok.py",
            """import argparse, json
from pathlib import Path
p = argparse.ArgumentParser(); p.add_argument("--game", required=True); p.add_argument("--out", required=True)
a = p.parse_args()
rows = json.loads((Path(a.game) / "script.json").read_text(encoding="utf-8"))
Path(a.out).write_text(json.dumps({"version": 1, "units": rows}, ensure_ascii=False), encoding="utf-8")
""",
        )
        drop_token = self._write_script(
            "inject_bad.py",
            """import argparse, json
from pathlib import Path
p = argparse.ArgumentParser(); p.add_argument("--game", required=True); p.add_argument("--translations", required=True)
a = p.parse_args()
tl = json.loads(Path(a.translations).read_text(encoding="utf-8"))["translations"]
target = Path(a.game) / "script.json"
rows = json.loads(target.read_text(encoding="utf-8"))
for r in rows:
    if r["id"] in tl:
        r["source"] = tl[r["id"]].replace("{0}", "")
target.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
""",
        )
        bad_inj = adapter_kit.verify_adapter(
            self.game,
            [sys.executable, str(extract), "--game", "{game}", "--out", "{units}"],
            [
                sys.executable,
                str(drop_token),
                "--game",
                "{game}",
                "--translations",
                "{translations}",
            ],
        )
        self.assertFalse(bad_inj["ok"])
        self.assertFalse(bad_inj["checks"]["identity_roundtrip"])
        self.assertFalse(bad_inj["checks"]["canary_roundtrip"])


if __name__ == "__main__":
    unittest.main()
