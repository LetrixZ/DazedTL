"""Typed CLI helpers in scripts/project.py (progress, scope-rule, correct)."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from util.len_progress import LenProject, check_progress

_PROJECT_SCRIPT = Path(__file__).resolve().parents[1] / "scripts/project.py"


def _load_project_cli():
    spec = importlib.util.spec_from_file_location(
        "dazedtl_project_cli", _PROJECT_SCRIPT
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


project_cli = _load_project_cli()


class TypedCliHelpersTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.workspace = self.root / "workspace"
        self.game = self.root / "game"
        self.game.mkdir(parents=True)

    def test_run_progress_preserves_phases_and_passes_len_progress_validation(self):
        """Catches typed progress flags writing an invalid or destructive report."""
        calls = []

        def fake_call(_workspace, method, params):
            calls.append((method, params))
            if method == "translation_state":
                return {
                    "progress": {
                        "phases": {
                            "preparation": "complete",
                            "extraction": "active",
                            "translation": "pending",
                            "images": "out_of_scope",
                            "injection": "pending",
                            "qa": "pending",
                            "patch": "pending",
                        },
                        "blocker": "Old blocker",
                        "next_action": "Old next",
                    }
                }
            return {"ok": True}

        args = SimpleNamespace(
            workspace=str(self.workspace),
            project="proj-1",
            game=str(self.game),
            input=None,
            phase="extraction",
            status="complete",
            next_action="Run organize --complete.",
            blocker=None,
            clear_blocker=True,
            text=None,
            images=None,
        )
        with patch.object(project_cli, "call", side_effect=fake_call):
            project_cli.run_progress(args)

        self.assertEqual(calls[0][0], "translation_state")
        self.assertEqual(calls[1][0], "translation_progress")
        rel_path = calls[1][1]["input_path"]
        written = json.loads((self.game / rel_path).read_text(encoding="utf-8"))
        self.assertIsNone(written["phase"])
        # Only the phase moved is written; the app inherits the rest from
        # the last report it kept, so an unreadable snapshot here cannot
        # reset finished phases to pending.
        self.assertEqual(written["phases"], {"extraction": "complete"})
        self.assertEqual(written["blocker"], "")
        self.assertEqual(written["next_action"], "Run organize --complete.")
        snapshot = check_progress(
            LenProject(
                game_root=self.game,
                include_images=False,
            ),
            written,
        )
        self.assertEqual(snapshot["phases"]["extraction"], "complete")

        with self.assertRaisesRegex(ValueError, "not both"):
            project_cli.run_progress(
                SimpleNamespace(**{**vars(args), "input": "report.json"})
            )

    def test_run_scope_rule_list_add_dedup_and_remove(self):
        """Catches malformed scope-rules.json mutations or out-of-range deletes."""
        base = {
            "workspace": str(self.workspace),
            "project": "proj-1",
            "game": str(self.game),
        }
        empty = project_cli.run_scope_rule(
            SimpleNamespace(**base, scope_rule_command="list")
        )
        self.assertEqual(empty["rules"], [])

        added = project_cli.run_scope_rule(
            SimpleNamespace(
                **base,
                scope_rule_command="add",
                kind="script",
                field="command",
                reason="script_code",
                file="data/scenario/*.ks",
                value=["@wait"],
            )
        )
        self.assertTrue(added["added"])
        self.assertEqual(added["count"], 1)

        dup = project_cli.run_scope_rule(
            SimpleNamespace(
                **base,
                scope_rule_command="add",
                kind="script",
                field="command",
                reason="script_code",
                file="data/scenario/*.ks",
                value=["@wait"],
            )
        )
        self.assertFalse(dup["added"])
        self.assertEqual(dup["count"], 1)

        removed = project_cli.run_scope_rule(
            SimpleNamespace(**base, scope_rule_command="remove", index=0)
        )
        self.assertEqual(removed["count"], 0)
        self.assertEqual(removed["removed"]["reason"], "script_code")

        with self.assertRaisesRegex(ValueError, "out of range"):
            project_cli.run_scope_rule(
                SimpleNamespace(**base, scope_rule_command="remove", index=0)
            )

    def test_run_correct_merges_translations_and_sets_replaces_sha256(self):
        """Catches correction receipts dropping untouched lines or missing replaces_sha256."""
        calls = []

        def fake_call(_workspace, method, params):
            calls.append((method, params))
            if method == "translation_run":
                return {"id": "run-1", "requests": 1}
            if method == "translation_request":
                return {
                    "run_id": "run-1",
                    "index": 0,
                    "request": {
                        "id": "batch-1",
                        "fingerprint": "req-sha",
                        "request_sha256": "req-sha",
                        "sources": {"u1": "はい", "u2": "いいえ"},
                    },
                    "result": {
                        "result_sha256": "res-sha-1",
                        "translations": {"u1": "Yes", "u2": "No"},
                    },
                }
            return {"accepted": True}

        args = SimpleNamespace(
            workspace=str(self.workspace),
            project="proj-1",
            game=str(self.game),
            run="run-1",
            batch="batch-1",
            request_sha256=None,
            id=["u2"],
            text=["Nope"],
        )
        with patch.object(project_cli, "call", side_effect=fake_call):
            project_cli.run_correct(args)

        accept_call = calls[-1]
        self.assertEqual(accept_call[0], "translation_accept")
        receipt = json.loads(
            (self.game / accept_call[1]["input_path"]).read_text(encoding="utf-8")
        )
        self.assertEqual(receipt["request_sha256"], "req-sha")
        self.assertEqual(receipt["replaces_sha256"], "res-sha-1")
        self.assertEqual(receipt["translations"], {"u1": "Yes", "u2": "Nope"})

        with (
            patch.object(project_cli, "call", side_effect=fake_call),
            self.assertRaisesRegex(ValueError, "Unknown unit ID"),
        ):
            project_cli.run_correct(
                SimpleNamespace(**{**vars(args), "id": ["missing"], "text": ["X"]})
            )


if __name__ == "__main__":
    unittest.main()
