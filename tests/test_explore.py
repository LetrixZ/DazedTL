"""Hermetic tests for persistent explore sessions (keeper loop + step wiring)."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from dazedtl.game_launch._input import run_live_tour
from dazedtl.translation import explore
from PIL import Image, ImageDraw


class FakeWindow:
    caption = "FakeGame"


class FakeDesktop:
    def client_rect(self, _window):
        return (320, 240)

    def send_click(self, _window, _x, _y, _button="left"):
        pass

    def send_key(self, _window, _key):
        pass

    def send_wheel(self, _window, _x, _y, _notches):
        pass

    def capture_client(self, _window):
        img = Image.new("RGB", (320, 240), (20, 20, 30))
        ImageDraw.Draw(img).rectangle((40, 40, 200, 100), fill=(220, 220, 220))
        return img


def _probe_responder(probe_dir: Path, stop: threading.Event) -> None:
    last_req = ""
    last_action = ""
    header = "screen\tbox\ttext\tx\ty\twidth\theight\ttruncated\n"
    while not stop.wait(0.02):
        req = probe_dir / "probe-req.txt"
        if req.is_file():
            sid = req.read_text(encoding="utf-8").strip()
            if sid and sid != last_req:
                last_req = sid
                labels = probe_dir / "labels.tsv"
                text = (
                    labels.read_text(encoding="utf-8") if labels.is_file() else header
                )
                text += f"{sid}\tFake/Box\tHello\t1\t2\t30\t4\t0\n"
                labels.write_text(text, encoding="utf-8")
                (probe_dir / "probe-ack.txt").write_text(sid, encoding="utf-8")
        action = probe_dir / "action.txt"
        if action.is_file():
            raw = action.read_text(encoding="utf-8").strip()
            action_id = raw.split("\t")[0] if raw else ""
            if action_id and action_id != last_action:
                last_action = action_id
                (probe_dir / "action-ack.txt").write_text(
                    f"{action_id}\tok\tFake/Path", encoding="utf-8"
                )


class LiveTourTests(unittest.TestCase):
    def test_live_loop_snapshot_click_and_stop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            session_dir = tmp / "session"
            probe_dir = tmp / "probe"
            session_dir.mkdir()
            probe_dir.mkdir()
            stop = threading.Event()
            responder = threading.Thread(
                target=_probe_responder, args=(probe_dir, stop), daemon=True
            )
            responder.start()
            outcome: dict[str, object] = {}

            def run() -> None:
                outcome.update(
                    run_live_tour(FakeDesktop(), FakeWindow(), session_dir, probe_dir)
                )

            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            try:
                deadline = time.monotonic() + 10
                commands = [
                    {"seq": 1, "do": "snapshot"},
                    {"seq": 2, "do": "click", "path": "Title/Start"},
                    {"seq": 3, "do": "stop"},
                ]
                (session_dir / "commands.jsonl").write_text(
                    "\n".join(json.dumps(c) for c in commands) + "\n",
                    encoding="utf-8",
                )
                responses: list[dict[str, Any]] = []
                while time.monotonic() < deadline:
                    path = session_dir / "responses.jsonl"
                    if path.is_file():
                        responses = [
                            json.loads(line)
                            for line in path.read_text(encoding="utf-8").splitlines()
                            if line.strip()
                        ]
                        if len(responses) >= 3:
                            break
                    time.sleep(0.05)
                worker.join(timeout=5)
            finally:
                stop.set()
                responder.join(timeout=5)
            self.assertEqual(outcome.get("outcome"), "stopped")
            self.assertEqual([r["seq"] for r in responses], [1, 2, 3])
            self.assertEqual(responses[0]["snapshot_id"], "exp1")
            self.assertTrue(responses[0]["probe_ok"])
            self.assertEqual(responses[1]["action"]["status"], "ok")
            self.assertTrue(responses[2]["stopped"])


class ExploreStepTests(unittest.TestCase):
    def test_labels_tour_step_and_step_wiring(self) -> None:
        self.assertEqual(
            explore._tour_step_for(
                {"do": "click", "path": "Title/Start"}, {"snapshot_id": "exp2"}
            ),
            {"do": "probe_click", "path": "Title/Start"},
        )
        self.assertEqual(
            explore._tour_step_for(
                {"do": "set", "path": "Name", "value": "A"}, {"snapshot_id": "exp3"}
            ),
            {"do": "probe_set", "path": "Name", "value": "A"},
        )
        self.assertIsNone(
            explore._tour_step_for(
                {"do": "wait", "text_contains": "Hello"}, {"wait_ok": True}
            )
        )
        self.assertFalse(explore._succeeded({"wait_ok": False}))
        self.assertFalse(explore._succeeded({"action": {"status": "timeout"}}))

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            workspace = tmp / "ws"
            source = tmp / "game"
            session_dir = workspace / "screen-proof" / "explore" / "abc123"
            probe_dir = tmp / "probe"
            for folder in (session_dir, source, probe_dir):
                folder.mkdir(parents=True)
            (probe_dir / "labels.tsv").write_text(
                "screen\tbox\ttext\tx\ty\twidth\theight\ttruncated\n"
                "exp1\tTitle/Start\tHello\t1\t2\t30\t4\t0\n"
                "other\tTitle/Start\tStale\t1\t2\t30\t4\t0\n",
                encoding="utf-8",
            )
            record = {
                "session_id": "abc123",
                "session_dir": str(session_dir),
                "source": str(source),
                "copy_root": str(tmp / "copy"),
                "exe": "Game.exe",
                "probe_dir": str(probe_dir),
                "state": "running",
            }
            (session_dir / "session.json").write_text(
                json.dumps(record), encoding="utf-8"
            )
            (session_dir / "responses.jsonl").write_text(
                json.dumps(
                    {
                        "seq": 1,
                        "do": "snapshot",
                        "snapshot_id": "exp1",
                        "probe_ok": True,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            resp = explore.step(workspace, "abc123", {"do": "snapshot"})
            self.assertEqual(resp["labels"][0]["text"], "Hello")
            tour_file = source / ".dazedtl" / "screen-proof" / "explore-tour.json"
            self.assertEqual(
                json.loads(tour_file.read_text(encoding="utf-8")),
                [{"do": "shot", "id": "exp1"}],
            )
            noted = explore.note(workspace, "abc123", "Start button at Title/Start.")
            self.assertTrue(noted["noted"])
            notes = (
                source / ".dazedtl" / "screen-proof" / "explore-notes.md"
            ).read_text(encoding="utf-8")
            self.assertIn("Start button at Title/Start.", notes)
