"""Tests for deterministic post-Apply data patches and project.py lines/patches CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from dazedtl.api.local import LocalAPI
from dazedtl.compatibility.text import prepare_publication, run_publication
from dazedtl.translation.data_patches import DataPatches
from util import data_patches
from util.len_originals import write_rpgmaker_json


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout.strip()


class DataPatchesUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.game = Path(self.tmp.name) / "game"
        self.game.mkdir()

    def test_upsert_read_remove_and_validation(self):
        saved = data_patches.upsert(
            self.game,
            {
                "id": "ce-1030-x",
                "file": "CommonEvents.json",
                "pointer": "/1030/list/93/parameters/4",
                "value": 354,
                "expected": 320,
                "note": "Shift picture X",
            },
        )
        self.assertEqual(saved["value"], 354)
        self.assertEqual(len(data_patches.read(self.game)), 1)

        with self.assertRaises(ValueError):
            data_patches.validate_patch(
                {
                    "id": "bad",
                    "file": "CommonEvents.json",
                    "pointer": "/1/_original/0",
                    "value": "x",
                }
            )
        with self.assertRaises(ValueError):
            data_patches.validate_patch(
                {
                    "id": "bad-file",
                    "file": "../System.json",
                    "pointer": "/locale",
                    "value": "en_US",
                }
            )

        self.assertTrue(data_patches.remove(self.game, "ce-1030-x"))
        self.assertEqual(data_patches.read(self.game), [])
        self.assertFalse((self.game / ".dazedtl/data-patches.json").exists())

    def test_apply_to_document_handles_expected_idempotency_and_conflicts(self):
        doc = [
            None,
            {
                "id": 1,
                "list": [
                    {"code": 231, "parameters": [1, "pic", 0, 0, 320, 200]},
                ],
            },
        ]
        patches = [
            {
                "id": "shift-x",
                "file": "CommonEvents.json",
                "pointer": "/1/list/0/parameters/4",
                "value": 354,
                "expected": 320,
            },
            {
                "id": "missing-idx",
                "file": "CommonEvents.json",
                "pointer": "/99/list/0/parameters/4",
                "value": 100,
            },
            {
                "id": "wrong-expected",
                "file": "CommonEvents.json",
                "pointer": "/1/list/0/parameters/5",
                "value": 240,
                "expected": 999,
            },
        ]
        changed, applied, conflicts = data_patches.apply_to_document(
            doc, "CommonEvents.json", patches
        )
        self.assertTrue(changed)
        self.assertEqual(doc[1]["list"][0]["parameters"][4], 354)
        self.assertEqual(doc[1]["list"][0]["parameters"][5], 200)
        self.assertEqual([item["id"] for item in applied], ["shift-x"])
        self.assertEqual(
            [(c["id"], c["reason"]) for c in conflicts],
            [("missing-idx", "path_missing"), ("wrong-expected", "expected_mismatch")],
        )

        # Re-applying when already at target value is idempotent even with expected.
        changed2, applied2, conflicts2 = data_patches.apply_to_document(
            doc, "CommonEvents.json", [patches[0]]
        )
        self.assertFalse(changed2)
        self.assertFalse(applied2[0]["changed"])
        self.assertEqual(conflicts2, [])


class DataPatchesWriterIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.game = self.root / "game"
        self.folder = self.root / "work"
        (self.game / "data").mkdir(parents=True)
        (self.game / "js").mkdir(parents=True)
        (self.folder / "translated").mkdir(parents=True)
        (self.game / "js/plugins.js").write_text(
            "var $plugins = [];\n", encoding="utf-8"
        )
        (self.game / "data/System.json").write_text(
            json.dumps({"gameTitle": "Test", "locale": "ja_JP"}), encoding="utf-8"
        )
        common_events = [
            None,
            {
                "id": 1,
                "name": "UI",
                "list": [
                    {
                        "code": 231,
                        "indent": 0,
                        "parameters": [1, "box", 0, 0, 320, 200],
                    },
                    {"code": 0, "indent": 0, "parameters": []},
                ],
            },
        ]
        raw_ce = json.dumps(common_events, ensure_ascii=False, indent=2) + "\n"
        (self.game / "data/CommonEvents.json").write_text(raw_ce, encoding="utf-8")
        (self.folder / "translated/CommonEvents.json").write_text(
            raw_ce, encoding="utf-8"
        )

    def test_guided_apply_preserves_data_patches_and_reports_conflicts(self):
        data_patches.upsert(
            self.game,
            {
                "id": "fix-x",
                "file": "CommonEvents.json",
                "pointer": "/1/list/0/parameters/4",
                "value": 354,
                "expected": 320,
            },
        )
        data_patches.upsert(
            self.game,
            {
                "id": "stale-y",
                "file": "CommonEvents.json",
                "pointer": "/1/list/0/parameters/5",
                "value": 240,
                "expected": 999,
            },
        )
        plan = {
            "action": "export_selected",
            "folder": str(self.folder),
            "project": {
                "source": str(self.game),
                "data": str(self.game / "data"),
                "engine": "MVMZ",
                "source_language": "Japanese",
                "target_language": "English",
            },
            "options": {"files": ["CommonEvents.json"]},
            "guard": {},
        }
        logs = []
        with (
            patch("desktop.backend.workflow_actions.validate_plan", lambda _p: None),
            patch(
                "desktop.backend.workflow_actions.action_guard",
                lambda *_a: {},
            ),
        ):
            prepare_publication(plan)
            result = run_publication(plan, logs.append)

        written = json.loads(
            (self.game / "data/CommonEvents.json").read_text(encoding="utf-8")
        )
        self.assertEqual(written[1]["list"][0]["parameters"][4], 354)
        self.assertEqual(written[1]["list"][0]["parameters"][5], 200)
        self.assertEqual(len(result["patch_conflicts"]), 1)
        self.assertEqual(result["patch_conflicts"][0]["id"], "stale-y")
        self.assertTrue(any("stale-y" in line for line in logs))

    def test_assistant_led_write_rpgmaker_json_preserves_data_patches(self):
        data_patches.upsert(
            self.game,
            {
                "id": "fix-x",
                "file": "CommonEvents.json",
                "pointer": "/1/list/0/parameters/4",
                "value": 400,
                "expected": 320,
            },
        )
        source_file = self.root / "source_ce.json"
        staged_file = self.root / "staged_ce.json"
        raw = (self.game / "data/CommonEvents.json").read_text(encoding="utf-8")
        source_file.write_text(raw, encoding="utf-8")
        staged_file.write_text(raw, encoding="utf-8")

        result = write_rpgmaker_json(
            source_file,
            staged_file,
            self.game / "data/CommonEvents.json",
            root=self.game,
        )
        written = json.loads(
            (self.game / "data/CommonEvents.json").read_text(encoding="utf-8")
        )
        self.assertEqual(written[1]["list"][0]["parameters"][4], 400)
        self.assertNotIn("data_patches_conflicts", result)

    def test_data_patches_apply_creates_git_checkpoint(self):
        _git(self.game, "init", "-b", "original")
        _git(self.game, "add", "data", "js")
        _git(
            self.game,
            "-c",
            "user.email=test@example.com",
            "-c",
            "user.name=Test",
            "commit",
            "-m",
            "Original game",
        )
        _git(self.game, "checkout", "-b", "translation")

        projects = SimpleNamespace(
            get=lambda _pid: {"id": "p1", "source": str(self.game), "backend_id": None}
        )
        guided = SimpleNamespace(
            backend=SimpleNamespace(
                workflows=SimpleNamespace(folder=lambda _id: str(self.folder))
            )
        )
        service = DataPatches(projects, guided)

        with patch(
            "dazedtl.compatibility.original_files.ensure_found", lambda *_a: None
        ):
            reply = service.set(
                "p1",
                {
                    "id": "fix-x",
                    "file": "CommonEvents.json",
                    "pointer": "/1/list/0/parameters/4",
                    "value": 360,
                    "expected": 320,
                },
            )
        self.assertEqual(reply["files"], ["data/CommonEvents.json"])
        self.assertIsNotNone(reply["checkpoint"])
        written = json.loads(
            (self.game / "data/CommonEvents.json").read_text(encoding="utf-8")
        )
        self.assertEqual(written[1]["list"][0]["parameters"][4], 360)
        subject = _git(self.game, "log", "-1", "--format=%s")
        self.assertIn("data patches", subject.lower())


class ProjectHelperLinesAndPatchesTests(unittest.TestCase):
    def test_cli_game_discovery_lines_and_patches(self):
        import scripts.project as project_cli

        protocol = json.loads(
            (
                Path(__file__).resolve().parents[1]
                / "backend/dazedtl/api/protocol.json"
            ).read_text(encoding="utf-8")
        )
        calls = []
        op_polls = {"count": 0}

        def dispatch(method, params):
            calls.append((method, params))
            if method == "project_locate":
                return {
                    "project_id": "proj-1",
                    "name": "TestGame",
                    "method": "guided",
                    "source": params["path"],
                }
            if method == "project_lines_files":
                return {
                    "lacks": None,
                    "files": [{"file": "Map001.json"}],
                    "more": False,
                }
            if method == "project_lines":
                if params.get("after") is None:
                    return {
                        "rows": [
                            {"id": "line-1", "source": "薬", "translation": "Potion"}
                        ],
                        "next": '["Map001.json", 1]',
                        "left": 1,
                        "more": False,
                    }
                return {
                    "rows": [{"id": "line-2", "source": "剣", "translation": "Sword"}],
                    "next": None,
                    "left": 0,
                    "more": False,
                }
            if method == "project_line":
                return {
                    "id": params["line"],
                    "file": params["file"],
                    "locked": "",
                    "edited": False,
                    "care": "",
                    "parts": [
                        {
                            "id": "line-1",
                            "name": False,
                            "source": "薬",
                            "text": "Potion",
                            "loaded": "Potion",
                            "codes": [],
                            "breaks": False,
                            "before": "",
                            "after": "",
                        }
                    ],
                }
            if method == "project_line_save":
                return {
                    "operation": "op-1",
                    "saved": "",
                    "problem": "",
                    "missing": [],
                    "part": None,
                }
            if method == "project_operation":
                op_polls["count"] += 1
                return {
                    "id": "op-1",
                    "status": "running" if op_polls["count"] == 1 else "complete",
                    "message": "Saved",
                }
            if method == "project_data_patch_set":
                return {
                    "patch": params["patch"],
                    "applied": [
                        {
                            "id": params["patch"]["id"],
                            "file": "CommonEvents.json",
                            "pointer": "/1/list/0/parameters/4",
                            "changed": True,
                        }
                    ],
                    "unchanged": [],
                    "conflicts": [],
                    "files": ["data/CommonEvents.json"],
                    "checkpoint": "abc123",
                }
            raise AssertionError(f"Unexpected method: {method}")

        with TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "ws"
            workspace.mkdir()
            game = Path(tmp) / "game"
            game.mkdir()
            api = LocalAPI(workspace, protocol["version"], dispatch)
            try:
                env = {**os.environ, "DAZEDTL_WORKSPACE": str(workspace)}
                with (
                    patch.dict(os.environ, env, clear=True),
                    patch.object(project_cli.time, "sleep", lambda _s: None),
                ):
                    with (
                        patch.object(
                            sys,
                            "argv",
                            [
                                "project.py",
                                "--game",
                                str(game),
                                "lines",
                                "search",
                                "--query",
                                "Potion",
                            ],
                        ),
                        patch("builtins.print") as printed,
                    ):
                        rc = project_cli.main()
                        self.assertEqual(rc, 0)
                        payload = json.loads(printed.call_args[0][0])
                        self.assertEqual(len(payload["rows"]), 2)

                    with (
                        patch.object(
                            sys,
                            "argv",
                            [
                                "project.py",
                                "--game",
                                str(game),
                                "lines",
                                "set",
                                "--file",
                                "Map001.json",
                                "--id",
                                "line-1",
                                "--text",
                                "Healing Potion",
                            ],
                        ),
                        patch("builtins.print") as printed,
                    ):
                        rc = project_cli.main()
                        self.assertEqual(rc, 0)
                        payload = json.loads(printed.call_args[0][0])
                        self.assertEqual(payload["job"]["status"], "complete")

                    with (
                        patch.object(
                            sys,
                            "argv",
                            [
                                "project.py",
                                "--game",
                                str(game),
                                "patches",
                                "set",
                                "--id",
                                "ce-x",
                                "--file",
                                "CommonEvents.json",
                                "--pointer",
                                "/1/list/0/parameters/4",
                                "--value-json",
                                "354",
                                "--expected-json",
                                "320",
                            ],
                        ),
                        patch("builtins.print") as printed,
                    ):
                        rc = project_cli.main()
                        self.assertEqual(rc, 0)
                        payload = json.loads(printed.call_args[0][0])
                        self.assertEqual(payload["checkpoint"], "abc123")
            finally:
                api.close()
