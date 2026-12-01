"""Concurrent project execution, per-project snapshots, and background activity."""

import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from dazedtl.api.server import Application
from dazedtl.compatibility import original_record


class ConcurrentProjectsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.app = Application(self.root / "profile", False)
        self.addCleanup(self.app.workspace_lock.close)
        self.addCleanup(self.app.backend.close)
        self.addCleanup(self.app.translation.jobs.close)
        self.addCleanup(self.app.guided.batch_monitor.close)
        self.addCleanup(original_record.close)

    def _game(self, name):
        game = self.root / name
        (game / "data").mkdir(parents=True)
        (game / "js").mkdir(parents=True)
        (game / "package.json").write_text('{"name": "game"}', encoding="utf-8")
        (game / "data/System.json").write_text(
            '{"gameTitle": "Test"}', encoding="utf-8"
        )
        return game

    def test_snapshots_operations_idle_and_settings_are_per_project(self):
        first = self._game("game-a")
        second = self._game("game-b")
        a_id = self.app.open_project(str(first))["project"]["id"]
        b_id = self.app.open_project(str(second))["project"]["id"]

        # Selecting B does not hijack a client pinned to A.
        snap_a = self.app.snapshot(a_id)
        snap_b = self.app.snapshot(b_id)
        self.assertEqual(snap_a["application"]["project"]["id"], a_id)
        self.assertEqual(snap_b["application"]["project"]["id"], b_id)

        # Operations can run concurrently on different projects, but not twice
        # on the same project.
        ops = self.app.backend.operations
        gate = threading.Event()

        with patch.object(ops, "_run", side_effect=lambda _id: gate.wait(timeout=2)):
            job_a = ops.start(
                {"project_id": a_id, "action": "setup", "label": "Set up A"}
            )
            self.assertTrue(ops.running(a_id))
            self.assertFalse(ops.running(b_id))
            self.assertEqual(ops.active_id(a_id), job_a["id"])
            self.assertIsNone(ops.active_id(b_id))

            with self.assertRaises(ValueError):
                ops.start(
                    {"project_id": a_id, "action": "setup", "label": "Set up A again"}
                )

            # Project B's idle guards and settings/connection changes succeed
            # while Project A is running.
            self.app.guided.idle(b_id)
            self.app.translation.idle(b_id)
            with self.assertRaises(ValueError):
                self.app.guided.idle(a_id)

            settings = self.app.settings_get()
            saved = self.app.connection_save(
                revision=settings["revision"],
                provider="anthropic",
                protocol="anthropic",
                name="Claude",
                secret="sk-ant-test",
                endpoint="",
                organization="",
                keyless=False,
                reuse_secret=False,
            )
            conn_id = saved["connections"][-1]["id"]
            selected = self.app.connection_select(saved["revision"], conn_id)
            self.app.settings_save(
                selected["revision"],
                conn_id,
                {**selected["values"], "model": "claude-sonnet-4-5"},
                selected["modelOptions"],
            )

            # While A is running, B's snapshot has running=False, anyRunning=True,
            # and A appears in B's background activity feed.
            (second / ".dazedtl/len-method").mkdir(parents=True, exist_ok=True)
            (first / ".dazedtl/len-method").mkdir(parents=True, exist_ok=True)
            (first / ".dazedtl/len-method/progress.json").write_text(
                json.dumps(
                    {
                        "updated_at": "2026-12-01T12:00:00Z",
                        "phase": "qa",
                        "blocker": "Check speaker",
                        "phases": {"qa": "in_progress"},
                    }
                ),
                encoding="utf-8",
            )
            self.app.projects.choose_method(a_id, "len")
            view_b = self.app.snapshot(b_id)["application"]
            self.assertFalse(view_b["running"])
            self.assertTrue(view_b["anyRunning"])
            activity_a = next(
                (item for item in view_b["activity"] if item["projectId"] == a_id),
                None,
            )
            self.assertIsNotNone(activity_a)
            self.assertEqual(activity_a["progress"]["blocker"], "Check speaker")

            job_b = ops.start(
                {"project_id": b_id, "action": "setup", "label": "Set up B"}
            )
            self.assertTrue(ops.running(b_id))
            self.assertEqual(ops.active_id(b_id), job_b["id"])

            gate.set()
            ops.close()
