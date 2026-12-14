"""A game's version history recovers from its own interruptions, adopts no
one's work, carries a translation onto a patched or new release, and keeps
each write as a checkpoint to undo."""

import sys
import time
import unittest
from pathlib import Path

from tests.probe import Background, Probe

# Real Git launches dominate these journeys, so they run alongside the other
# tests and each other: on Windows each launch costs about 50 ms, so one long
# journey would hold up the whole suite there.
probe = Probe("game_repository.py")
checkpoints = Probe("game_checkpoints.py")
patch = Probe("release_patch.py")
ace = Probe("ace_update.py")
relabel = Probe("version_relabel.py")


class GameRepositoryTests(unittest.TestCase):
    def test_interrupted_baselines_are_redone_and_index_writes_wait_for_a_status(self):
        # Finish setup refused forever after a forced stop or a lost index-lock
        # race left a half-made baseline; a poll's git status caused that race.
        returncode, output = probe.result()
        self.assertEqual(returncode, 0, output)

    def test_each_write_is_a_checkpoint_that_undoes_and_goes_back(self):
        returncode, output = checkpoints.result()
        self.assertEqual(returncode, 0, output)

    def test_a_patch_keeps_the_files_it_leaves_out_and_unchanged_translations(self):
        # A patch applied as a complete game removed every file it left out,
        # its unformatted maps replaced their translated copies whole, and a
        # conflict among hundreds of inserted lines replaced translations it
        # never touched.
        returncode, output = patch.result()
        self.assertEqual(returncode, 0, output)

    def test_a_vx_ace_patch_leaves_out_ace_json_and_an_update_keeps_it(self):
        # 2.27.0 let each apply's ace_json into the patch: Release refused
        # its paths as duplicates, and an update replaced the translation
        # with the release's, as the original branch held no ace_json; an
        # encrypted release was staged unprepared.
        returncode, output = ace.result()
        self.assertEqual(returncode, 0, output)

    def test_a_probe_close_kills_the_tree_holding_its_log_and_folder(self):
        # A probe's grandchild inherits its log handle and folder: on
        # Windows the close that only killed the probe process raised
        # PermissionError removing them, failing the tests at cleanup.
        background = Background()
        background.start(
            [
                sys.executable,
                "-c",
                (
                    "import subprocess,sys,time;"
                    "subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']);"
                    "open('ready','w').close();"
                    "time.sleep(30)"
                ),
            ],
            cwd=background.folder,
        )
        folder = background.folder
        logs = list(background.logs)
        for _ in range(100):
            if (folder / "ready").exists():
                break
            time.sleep(0.05)
        background.close()
        self.assertFalse(folder.exists())
        self.assertTrue(all(not Path(log).exists() for log in logs))

    def test_a_version_label_is_corrected_in_every_commit_and_record_or_not_at_all(
        self,
    ):
        # A game that stated no version kept the placeholder label in three
        # commits for good. Rewording them gives every later commit a new
        # id, which a go back's target, an update's record, each feature's
        # receipts and the cached read of the checkout all name.
        returncode, output = relabel.result()
        self.assertEqual(returncode, 0, output)
