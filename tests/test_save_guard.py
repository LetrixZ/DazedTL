"""Hermetic unit tests for SaveGuard snapshot, restore, sweep, and path allowlist."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from dazedtl.game_launch._saves import (
    SaveGuard,
    validate_registry_key,
    validate_save_path,
)


class SaveGuardTests(unittest.TestCase):
    def test_refuses_unsafe_paths_and_registry_keys(self) -> None:
        with self.assertRaises(ValueError):
            validate_save_path(Path.home())
        with self.assertRaises(ValueError):
            validate_save_path(Path(tempfile.gettempdir()))
        if os.name == "nt":
            with self.assertRaises(ValueError):
                validate_save_path("C:\\")
            with self.assertRaises(ValueError):
                validate_save_path("C:\\Windows")
        else:
            with self.assertRaises(ValueError):
                validate_save_path("/")
            with self.assertRaises(ValueError):
                validate_save_path("/etc")

        for bad_reg in (
            "HKLM\\Software\\Vendor\\App",
            "HKCU\\Software",
            "HKCU\\Software\\OnlyOne",
        ):
            with self.assertRaises(ValueError):
                validate_registry_key(bad_reg)
        self.assertEqual(
            validate_registry_key("HKEY_CURRENT_USER/Software/Vendor/Game"),
            "HKCU\\Software\\Vendor\\Game",
        )

    def test_snapshot_restore_and_sweep(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            save_dir = root / "game-saves"
            save_dir.mkdir()
            orig_file = save_dir / "slot1.sav"
            orig_file.write_bytes(b"original-save-data")
            missing_file = root / "new-config.ini"

            backup = SaveGuard.snapshot(
                workspace,
                "proj1",
                "run1",
                paths=[save_dir, missing_file],
            )
            self.assertTrue((backup / "manifest.json").is_file())

            # Simulate game mutating existing save and creating new files.
            orig_file.write_bytes(b"corrupted-by-tour")
            (save_dir / "extra.sav").write_bytes(b"stray")
            missing_file.write_text("created=1", encoding="utf-8")

            self.assertTrue(SaveGuard.restore(backup))
            self.assertEqual(orig_file.read_bytes(), b"original-save-data")
            self.assertFalse((save_dir / "extra.sav").exists())
            self.assertFalse(missing_file.exists())
            self.assertFalse(backup.exists())

            # Simulate crash leaving a snapshot behind -> sweep() recovers it.
            backup2 = SaveGuard.snapshot(workspace, "proj1", "run2", paths=[save_dir])
            orig_file.write_bytes(b"crashed-tour")
            notes = SaveGuard.sweep(workspace)
            self.assertTrue(any("restored:proj1/run2" in n for n in notes))
            self.assertEqual(orig_file.read_bytes(), b"original-save-data")
            self.assertFalse(backup2.exists())


if __name__ == "__main__":
    unittest.main()
