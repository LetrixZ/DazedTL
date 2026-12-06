"""Hermetic tests for VisualQA state freshness, settled rule, reconciliation, and phases gating."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from dazedtl.translation import phases, visual_qa


class VisualQaTests(unittest.TestCase):
    def test_freshness_settled_rule_and_finding_reconciliation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target_file = root / "game.dat"
            target_file.write_bytes(b"v1")

            # Initially absent -> not settled.
            st0 = visual_qa.status(root, paths=["game.dat"])
            self.assertFalse(st0["exists"])
            self.assertFalse(st0["settled"])

            # Write report bound to game.dat with one minor finding -> settled!
            from dazedtl.translation.files import bound

            with visual_qa._changing(root) as data:
                data["build"] = {"files": bound(root, ["game.dat"])}
                data["isolation"] = "own-home"
                data["hook"] = "cdp"
                data["screens"] = [
                    {
                        "id": "title",
                        "label": "Title",
                        "build_capture": "title.png",
                        "original_capture": None,
                        "width": 1280,
                        "height": 720,
                        "auto_faults": 0,
                        "reviewed": True,
                    }
                ]
            minor = visual_qa.add_finding(
                root,
                screen="title",
                kind="layout",
                severity="minor",
                fix="game",
                description="Slight kerning",
            )
            st1 = visual_qa.status(root, paths=["game.dat"])
            self.assertTrue(st1["exists"])
            self.assertTrue(st1["current"])
            self.assertTrue(st1["settled"])
            self.assertEqual(st1["openMinor"], 1)
            self.assertEqual(st1["openBlocking"], 0)

            # Adding a blocking finding un-settles it.
            blocking = visual_qa.add_finding(
                root,
                screen="title",
                kind="overflow",
                severity="blocking",
                fix="text-qa",
                description="Button clips on right",
                unit_ids=["ui/start"],
            )
            st2 = visual_qa.status(root, paths=["game.dat"])
            self.assertFalse(st2["settled"])
            self.assertEqual(st2["openBlocking"], 1)

            # Resolving blocking finding settles it again.
            visual_qa.resolve_finding(root, blocking["id"], "fixed", "Shortened")
            st3 = visual_qa.status(root, paths=["game.dat"])
            self.assertTrue(st3["settled"])

            # Modifying bound file makes report outdated -> not settled.
            target_file.write_bytes(b"v2")
            st4 = visual_qa.status(root, paths=["game.dat"])
            self.assertFalse(st4["current"])
            self.assertFalse(st4["settled"])

            # Reconciliation auto-fixes open auto:* findings when they disappear.
            auto_old = {
                "id": "auto1",
                "screen": "title",
                "kind": "overflow",
                "severity": "blocking",
                "fix": "text-qa",
                "description": "Clipped",
                "source": "auto:border-clip",
                "status": "open",
            }
            reconciled = visual_qa._reconcile_findings([auto_old, minor], [])
            by_id = {f["id"]: f for f in reconciled}
            self.assertEqual(by_id["auto1"]["status"], "fixed")
            self.assertEqual(by_id[minor["id"]]["status"], "open")

    def test_capture_bytes_path_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cap_dir = root / visual_qa.CAPTURES
            cap_dir.mkdir(parents=True)
            valid = cap_dir / "title.png"
            valid.write_bytes(visual_qa.PNG_MAGIC + b"rest")
            self.assertTrue(
                visual_qa.capture_bytes(root, "title.png").startswith(
                    visual_qa.PNG_MAGIC
                )
            )
            with self.assertRaises(ValueError):
                visual_qa.capture_bytes(root, "../report.json")
            with self.assertRaises(ValueError):
                visual_qa.capture_bytes(root, "sub/title.png")

    def test_phases_done_respects_visual_qa_settled(self) -> None:
        record = {
            "phases": {
                "checks": {
                    "ends": [{"state": "done", "at": "2026-12-06T12:00:00Z"}],
                }
            }
        }
        facts_open = phases.Facts(
            {}, {}, {"state": "done"}, lambda: {"step": "done"}, visual_qa_settled=False
        )
        self.assertFalse(phases._done(record, "checks", facts_open))

        facts_ok = phases.Facts(
            {}, {}, {"state": "done"}, lambda: {"step": "done"}, visual_qa_settled=True
        )
        self.assertTrue(phases._done(record, "checks", facts_ok))

        facts_none = phases.Facts(
            {}, {}, {"state": "done"}, lambda: {"step": "done"}, visual_qa_settled=None
        )
        self.assertTrue(phases._done(record, "checks", facts_none))


if __name__ == "__main__":
    unittest.main()
