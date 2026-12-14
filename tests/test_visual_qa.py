"""Hermetic tests for VisualQA state freshness, settled rule, reconciliation, and phases gating."""

from __future__ import annotations

import os
import re
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from dazedtl import game_launch
from dazedtl.compatibility import original_files
from dazedtl.game_launch._input import run_tour as input_run_tour
from dazedtl.game_launch._input import validate_steps
from dazedtl.translation import phases, screen_proof, screen_proof_drivers, visual_qa
from PIL import Image, ImageDraw


def _write_tsv(
    path: Path, columns: tuple[str, ...], rows: list[dict[str, object]]
) -> None:
    lines = ["\t".join(columns)]
    for row in rows:
        lines.append("\t".join(screen_proof.escape(row.get(c, "")) for c in columns))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _il2cpp_game(root: Path, *, machine: int = 0x8664, version: int = 31) -> Path:
    """Create a minimal Unity IL2CPP game dir drivers can classify."""
    data = root / "MyGame_Data"
    (data / "il2cpp_data" / "Metadata").mkdir(parents=True)
    (data / "app.info").write_text("StudioCo\nCoolGame\n", encoding="utf-8")
    (data / "il2cpp_data" / "Metadata" / "global-metadata.dat").write_bytes(
        struct.pack("<II", 0xFAB11BAF, version) + b"\x00" * 64
    )
    pe = bytearray(0x100)
    pe[:2] = b"MZ"
    struct.pack_into("<I", pe, 0x3C, 0x80)
    pe[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", pe, 0x84, machine)
    (root / "GameAssembly.dll").write_bytes(bytes(pe))
    return root


class FakeWindow:
    caption = "FakeGame"
    width = 320
    height = 240
    area = 320 * 240
    hidden = False
    key = 1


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


class VisualQaTourIntegrationTests(unittest.TestCase):
    def _make_project(self, tmp: Path) -> tuple[Path, Path, str]:
        ws = tmp / "ws"
        game = tmp / "game"
        ws.mkdir()
        game.mkdir()
        (game / "Game.exe").write_bytes(b"MZ" + bytes(64))
        (game / "game.dat").write_bytes(b"v1")
        original_files.ensure_found(game)
        return ws, game, "a" * 32

    def test_copy_driver_tsv_findings_and_original_comparison(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(os.path.realpath(tmp_str))
            ws, game, pid = self._make_project(tmp)
            cols = screen_proof.label_columns(metrics=True)

            def fake_tour(
                exe, root, steps, out_dir, *, probe_dir=None, probe_timeout=2.0, **_kw
            ):
                root_path = Path(root)
                is_orig = root_path.parent.name == "original"
                out_path = Path(out_dir)
                (out_path / "captures").mkdir(parents=True, exist_ok=True)
                img = FakeDesktop().capture_client(FakeWindow())
                shot_png = out_path / "captures" / "title.png"
                img.save(shot_png, "PNG")
                (out_path / "probe-info.txt").write_text("godot", encoding="utf-8")
                (out_path / "probe-ack.txt").write_text("title", encoding="utf-8")
                rows = [
                    {
                        "screen": "title",
                        "box": "OverlapA",
                        "text": "One" if not is_orig else "一",
                        "x": 10,
                        "y": 10,
                        "width": 100,
                        "height": 20,
                        "screen_width": 320,
                        "screen_height": 240,
                        "scrollWidth": 40,
                        "truncated": "0",
                    },
                    {
                        "screen": "title",
                        "box": "OverlapB",
                        "text": "Two" if not is_orig else "二",
                        "x": 20,
                        "y": 12,
                        "width": 100,
                        "height": 20,
                        "screen_width": 320,
                        "screen_height": 240,
                        "scrollWidth": 40,
                        "truncated": "0",
                    },
                ]
                if not is_orig:
                    rows.extend(
                        [
                            {
                                "screen": "title",
                                "box": "BtnStart",
                                "text": "Start Game Overflowing",
                                "x": 10,
                                "y": 50,
                                "width": 60,
                                "height": 24,
                                "screen_width": 320,
                                "screen_height": 240,
                                "scrollWidth": 120,
                                "truncated": "1",
                            },
                            {
                                "screen": "title",
                                "box": "Untrans",
                                "text": "未翻訳",
                                "x": 10,
                                "y": 90,
                                "width": 100,
                                "height": 20,
                                "screen_width": 320,
                                "screen_height": 240,
                                "scrollWidth": 40,
                                "truncated": "0",
                            },
                        ]
                    )
                _write_tsv(Path(probe_dir) / "labels.tsv", cols, rows)
                _write_tsv(
                    Path(probe_dir) / "boxes.tsv",
                    screen_proof.FILES["boxes.tsv"],
                    [
                        {
                            "box": "BtnStart",
                            "font": "Main",
                            "scale": "16",
                            "width": "60",
                            "rows": "1",
                            "line": "Start Game Overflowing",
                            "line_width": "120",
                            "pictured": "yes",
                            "why": "",
                        }
                    ],
                )
                return {
                    "outcome": "seen",
                    "screen": "hidden desktop",
                    "summary": "Captured 1 screen(s).",
                    "shots": [
                        {
                            "id": "title",
                            "label": "Title",
                            "file": "title.png",
                            "path": str(shot_png),
                            "width": 320,
                            "height": 240,
                        }
                    ],
                    "probe": {"requested": 1, "acked": 1, "timed_out": []},
                }

            with (
                mock.patch.object(game_launch, "running", lambda _r: False),
                mock.patch.object(game_launch, "own_home", lambda _p: True),
                mock.patch.object(game_launch, "tour", fake_tour),
            ):
                st = visual_qa.run_tour(
                    ws,
                    pid,
                    game,
                    [{"do": "shot", "id": "title", "label": "Title"}],
                    executable="Game.exe",
                    paths=["game.dat"],
                    original=True,
                )
            self.assertEqual(st["hook"], "godot")
            self.assertEqual(st["gaps"], [])
            sources = {f["source"] for f in st["findings"]}
            self.assertIn("auto:hook-overflow", sources)
            self.assertIn("auto:hook-untranslated", sources)
            # Pre-existing overlap from original copy is suppressed.
            self.assertNotIn("auto:hook-overlap", sources)

    def test_probe_timeout_and_malformed_tsv_degrade_with_named_gaps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(os.path.realpath(tmp_str))
            ws, game, pid = self._make_project(tmp)

            # 1. Real input_run_tour with probe_timeout=0.05 and no ack -> never hangs, logs timed_out.
            out_dir = tmp / "tour_out"
            res = input_run_tour(
                FakeDesktop(),
                FakeWindow(),
                [{"do": "shot", "id": "title"}],
                out_dir,
                probe_dir=out_dir,
                probe_timeout=0.05,
            )
            self.assertEqual(
                res["probe"], {"requested": 1, "acked": 0, "timed_out": ["title"]}
            )
            self.assertTrue((out_dir / "probe-req.txt").is_file())

            # 2. Tour where probe times out & emits no labels -> hook=="none", named gap.
            def timeout_tour(exe, root, steps, tour_out, *, probe_dir=None, **_kw):
                out_path = Path(tour_out)
                (out_path / "captures").mkdir(parents=True, exist_ok=True)
                shot_png = out_path / "captures" / "title.png"
                FakeDesktop().capture_client(FakeWindow()).save(shot_png, "PNG")
                return {
                    "outcome": "seen",
                    "summary": "Captured 1 screen(s).",
                    "shots": [
                        {
                            "id": "title",
                            "label": "Title",
                            "file": "title.png",
                            "path": str(shot_png),
                            "width": 320,
                            "height": 240,
                        }
                    ],
                    "probe": {"requested": 1, "acked": 0, "timed_out": ["title"]},
                }

            with (
                mock.patch.object(game_launch, "running", lambda _r: False),
                mock.patch.object(game_launch, "own_home", lambda _p: True),
                mock.patch.object(game_launch, "tour", timeout_tour),
            ):
                st_to = visual_qa.run_tour(
                    ws,
                    pid,
                    game,
                    [{"do": "shot", "id": "title"}],
                    executable="Game.exe",
                    paths=["game.dat"],
                    probe_timeout=0.05,
                )
            self.assertEqual(st_to["hook"], "none")
            self.assertTrue(any("did not acknowledge" in g for g in st_to["gaps"]))

            # 3. Malformed labels.tsv refused by screen_proof._table -> named gap, hook=="none".
            def malformed_tour(exe, root, steps, tour_out, *, probe_dir=None, **_kw):
                out_path = Path(tour_out)
                (out_path / "captures").mkdir(parents=True, exist_ok=True)
                shot_png = out_path / "captures" / "title.png"
                FakeDesktop().capture_client(FakeWindow()).save(shot_png, "PNG")
                (Path(probe_dir) / "labels.tsv").write_text(
                    "screen\tbox\nbad\trow\n", encoding="utf-8"
                )
                return {
                    "outcome": "seen",
                    "summary": "Captured 1 screen(s).",
                    "shots": [
                        {
                            "id": "title",
                            "label": "Title",
                            "file": "title.png",
                            "path": str(shot_png),
                            "width": 320,
                            "height": 240,
                        }
                    ],
                    "probe": {"requested": 1, "acked": 1, "timed_out": []},
                }

            with (
                mock.patch.object(game_launch, "running", lambda _r: False),
                mock.patch.object(game_launch, "own_home", lambda _p: True),
                mock.patch.object(game_launch, "tour", malformed_tour),
            ):
                st_bad = visual_qa.run_tour(
                    ws,
                    pid,
                    game,
                    [{"do": "shot", "id": "title"}],
                    executable="Game.exe",
                    paths=["game.dat"],
                )
            self.assertEqual(st_bad["hook"], "none")
            self.assertTrue(any("Malformed driver TSV" in g for g in st_bad["gaps"]))

    def test_blank_captures_are_a_named_gap_and_il2cpp_is_named_up_front(
        self,
    ) -> None:
        # natsu-no-ato (Unity IL2CPP, tool feedback): hidden-desktop
        # captures were blank even for the untouched game, and every screen
        # reported a blocking blank fault in the game. A capture way that
        # photographs nothing photographs the original blank too, which the
        # tour now names once as a gap; IL2CPP's missing probe is named
        # from the first tour.
        def make_tour(blank: bool):
            def fake_tour(exe, root, steps, tour_out, *, probe_dir=None, **_kw):
                out_path = Path(tour_out)
                (out_path / "captures").mkdir(parents=True, exist_ok=True)
                shot_png = out_path / "captures" / "title.png"
                if blank:
                    Image.new("RGB", (320, 240), (12, 12, 16)).save(shot_png, "PNG")
                else:
                    FakeDesktop().capture_client(FakeWindow()).save(shot_png, "PNG")
                return {
                    "outcome": "seen",
                    "summary": "Captured 1 screen(s).",
                    "shots": [
                        {
                            "id": "title",
                            "label": "Title",
                            "file": "title.png",
                            "path": str(shot_png),
                            "width": 320,
                            "height": 240,
                        }
                    ],
                    "probe": {"requested": 1, "acked": 0, "timed_out": []},
                }

            return fake_tour

        def run(game: Path, blank: bool, original: bool):
            with (
                mock.patch.object(game_launch, "running", lambda _r: False),
                mock.patch.object(game_launch, "own_home", lambda _p: True),
                mock.patch.object(game_launch, "tour", make_tour(blank)),
            ):
                return visual_qa.run_tour(
                    game.parent / "ws",
                    "a" * 32,
                    game,
                    [{"do": "shot", "id": "title"}],
                    executable="Game.exe",
                    paths=["game.dat"],
                    original=original,
                )

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(os.path.realpath(tmp_str))
            _ws, game, _pid = self._make_project(tmp)

            # Blank for the original as well: a named gap, no game faults.
            st = run(game, blank=True, original=True)
            self.assertTrue(
                any(
                    "Every capture is blank" in g and "original game's" in g
                    for g in st["gaps"]
                )
            )
            self.assertNotIn("auto:blank", {f["source"] for f in st["findings"]})

            # Blank with no original to compare: still a named gap, and
            # the fault stands, as the build may really draw nothing.
            st = run(game, blank=True, original=False)
            self.assertTrue(any("Every capture is blank" in g for g in st["gaps"]))
            self.assertIn("auto:blank", {f["source"] for f in st["findings"]})

            # IL2CPP: the missing copy-only probe is named up front.
            (game / "GameAssembly.dll").write_bytes(b"MZ")
            st = run(game, blank=False, original=False)
            self.assertTrue(
                any("Unity IL2CPP copy-only probe unavailable" in g for g in st["gaps"])
            )
            self.assertTrue(screen_proof_drivers.is_il2cpp_unity(game))

    def test_engine_and_save_target_detection_and_il2cpp_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            # Unity Mono -> detects app.info paths; IL2CPP -> returns None / refused.
            mono = tmp / "mono"
            (mono / "MyGame_Data" / "Managed").mkdir(parents=True)
            (mono / "MyGame_Data" / "Managed" / "Assembly-CSharp.dll").write_bytes(
                b"MZ"
            )
            (mono / "MyGame_Data" / "app.info").write_text(
                "StudioCo\nCoolGame\n", encoding="utf-8"
            )
            self.assertEqual(
                screen_proof_drivers.detect_copy_engine(mono, "MyGame.exe"),
                "unity-mono",
            )
            mono_saves = screen_proof_drivers.detect_save_targets(mono, "unity-mono")
            self.assertTrue(any("CoolGame" in p for p in mono_saves["paths"]))

            il2cpp = tmp / "il2cpp"
            (il2cpp / "MyGame_Data" / "Managed").mkdir(parents=True)
            (il2cpp / "MyGame_Data" / "Managed" / "Assembly-CSharp.dll").write_bytes(
                b"MZ"
            )
            (il2cpp / "GameAssembly.dll").write_bytes(b"MZ")
            self.assertIsNone(
                screen_proof_drivers.detect_copy_engine(il2cpp, "MyGame.exe")
            )
            inst_il2 = screen_proof_drivers.install_copy_driver(
                il2cpp, "MyGame.exe", engine="unity-mono"
            )
            self.assertFalse(inst_il2["installed"])
            self.assertIn("IL2CPP", inst_il2["why"])

    def test_il2cpp_detection_gate_and_install(self) -> None:
        # The pinned BepInEx 6 probe drives x64 IL2CPP builds whose metadata
        # version is within the proven range; x86 and newer metadata fall
        # down to captures with a named reason, never a half-install.
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            supported = _il2cpp_game(tmp / "supported")
            self.assertEqual(
                screen_proof_drivers.detect_copy_engine(supported, "MyGame.exe"),
                "unity-il2cpp",
            )
            self.assertIsNone(screen_proof_drivers.il2cpp_probe_reason(supported))
            saves = screen_proof_drivers.detect_save_targets(supported, "unity-il2cpp")
            self.assertTrue(any("CoolGame" in p for p in saves["paths"]))

            x86 = _il2cpp_game(tmp / "x86", machine=0x014C)
            self.assertIsNone(
                screen_proof_drivers.detect_copy_engine(x86, "MyGame.exe")
            )
            self.assertIn("x86", screen_proof_drivers.il2cpp_probe_reason(x86) or "")

            newer = _il2cpp_game(tmp / "newer", version=40)
            self.assertIsNone(
                screen_proof_drivers.detect_copy_engine(newer, "MyGame.exe")
            )
            self.assertIn("40", screen_proof_drivers.il2cpp_probe_reason(newer) or "")

            elf_x86 = _il2cpp_game(tmp / "elfx86")
            (elf_x86 / "GameAssembly.dll").unlink()
            elf_head = bytearray(64)
            elf_head[:4] = b"\x7fELF"
            elf_head[4] = 2
            elf_head[5] = 1
            struct.pack_into("<H", elf_head, 18, 3)
            (elf_x86 / "GameAssembly.so").write_bytes(bytes(elf_head))
            self.assertIsNone(
                screen_proof_drivers.detect_copy_engine(elf_x86, "MyGame.exe")
            )
            self.assertIn(
                "x86", screen_proof_drivers.il2cpp_probe_reason(elf_x86) or ""
            )

            # Install copies the (fake) pinned runtime and the shipped probe
            # DLL without touching the game's own files.
            runtime = tmp / "fake-runtime"
            (runtime / "BepInEx" / "core").mkdir(parents=True)
            (runtime / "BepInEx" / "core" / "BepInEx.Core.dll").write_bytes(b"MZ")
            (runtime / "winhttp.dll").write_bytes(b"MZ")
            proof_mod = screen_proof_drivers._unity_proof_module()
            with mock.patch.object(proof_mod, "ensure_bepinex6", return_value=runtime):
                inst = screen_proof_drivers.install_copy_driver(
                    supported, "MyGame.exe", engine="unity-il2cpp"
                )
            self.assertTrue(inst["installed"], inst["why"])
            self.assertEqual(inst["info"]["metadata_version"], 31)
            self.assertEqual(inst["info"]["engine"], "unity-il2cpp")
            self.assertTrue((supported / "winhttp.dll").is_file())
            self.assertTrue(
                (
                    supported / "BepInEx" / "plugins" / "DazedTLVisualQaIl2CppProbe.dll"
                ).is_file()
            )

    def test_il2cpp_probe_headers_match_screen_proof(self) -> None:
        # The IL2CPP probe ships prebuilt, so its TSV headers are literals in
        # C# instead of rendered from screen_proof at install like Mono's.
        # Pin them to the one definition so a column change fails here first.
        src = (
            Path(screen_proof_drivers._UNITY_PROOF)
            .with_name("VisualQaProbeIl2Cpp.cs")
            .read_text(encoding="utf-8")
        )
        for const, expected in (
            ("LabelsHeader", "\t".join(screen_proof.label_columns(metrics=True))),
            ("BoxesHeader", "\t".join(screen_proof.FILES["boxes.tsv"])),
        ):
            match = re.search(rf'{const} = "([^"]*)"', src)
            self.assertIsNotNone(match, const)
            self.assertEqual(match.group(1).replace("\\t", "\t"), expected, const)

    def test_probe_action_steps_ack_timeout_and_validation(self) -> None:
        with self.assertRaises(ValueError):
            validate_steps([{"do": "probe_click", "path": "A", "text": "B"}])
        with self.assertRaises(ValueError):
            validate_steps([{"do": "probe_click"}])
        validate_steps([{"do": "probe_advance"}])
        validate_steps([{"do": "probe_click", "path": "Title/Start"}])

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(os.path.realpath(tmp_str))
            out_dir = tmp / "tour_out"
            stop = threading.Event()

            def responder() -> None:
                ack = out_dir / "action-ack.txt"
                while not stop.wait(0.02):
                    action = out_dir / "action.txt"
                    if not action.is_file():
                        continue
                    action_id = action.read_text(encoding="utf-8").split("\t")[0]
                    if ack.is_file() and ack.read_text(encoding="utf-8").startswith(
                        action_id
                    ):
                        continue
                    ack.write_text(f"{action_id}\tok\tFake/Path", encoding="utf-8")

            worker = threading.Thread(target=responder, daemon=True)
            worker.start()
            try:
                res = input_run_tour(
                    FakeDesktop(),
                    FakeWindow(),
                    [
                        {
                            "do": "probe_click",
                            "path": "Title/StartGame",
                            "settle_ms": 0,
                        },
                        {"do": "shot", "id": "after"},
                    ],
                    out_dir,
                    probe_dir=out_dir,
                    probe_timeout=0.05,
                )
            finally:
                stop.set()
                worker.join(timeout=5)
            self.assertEqual(res["probe_actions"]["acked"], 1)
            self.assertEqual(res["steps"][0]["probe_action"]["status"], "ok")
            self.assertEqual(res["steps"][0]["probe_action"]["detail"], "Fake/Path")
            self.assertNotIn("error", res["steps"][0])

            res_fail = input_run_tour(
                FakeDesktop(),
                FakeWindow(),
                [
                    {
                        "do": "probe_click",
                        "path": "Missing",
                        "timeout_ms": 200,
                        "settle_ms": 0,
                    }
                ],
                tmp / "tour_fail",
                probe_dir=tmp / "tour_fail",
                probe_timeout=0.05,
            )
            self.assertEqual(res_fail["probe_actions"]["acked"], 0)
            self.assertEqual(len(res_fail["probe_actions"]["failed"]), 1)
            self.assertTrue(
                res_fail["steps"][0]["error"].startswith("probe action click_path")
            )

    def test_probe_action_failure_becomes_named_gap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(os.path.realpath(tmp_str))
            ws, game, pid = self._make_project(tmp)

            def failing_tour(exe, root, steps, tour_out, *, probe_dir=None, **_kw):
                out_path = Path(tour_out)
                (out_path / "captures").mkdir(parents=True, exist_ok=True)
                shot_png = out_path / "captures" / "title.png"
                FakeDesktop().capture_client(FakeWindow()).save(shot_png, "PNG")
                return {
                    "outcome": "seen",
                    "summary": "Captured 1 screen(s).",
                    "shots": [
                        {
                            "id": "title",
                            "label": "Title",
                            "file": "title.png",
                            "path": str(shot_png),
                            "width": 320,
                            "height": 240,
                        }
                    ],
                    "steps": [
                        {
                            "index": 1,
                            "do": "probe_click",
                            "error": "probe action click_path timeout",
                        }
                    ],
                    "probe": {"requested": 1, "acked": 1, "timed_out": []},
                }

            with (
                mock.patch.object(game_launch, "running", lambda _r: False),
                mock.patch.object(game_launch, "own_home", lambda _p: True),
                mock.patch.object(game_launch, "tour", failing_tour),
            ):
                st = visual_qa.run_tour(
                    ws,
                    pid,
                    game,
                    [{"do": "shot", "id": "title"}],
                    executable="Game.exe",
                    paths=["game.dat"],
                )
            self.assertTrue(
                any("Probe action step 1 failed" in g for g in st["gaps"]), st["gaps"]
            )

    def test_bepinex_downgrade_is_recorded_as_a_gap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(os.path.realpath(tmp_str))
            ws, game, pid = self._make_project(tmp)
            managed = game / "Game_Data" / "Managed"
            managed.mkdir(parents=True)
            (managed / "Assembly-CSharp.dll").write_bytes(b"MZ")
            with (
                mock.patch.object(game_launch, "running", lambda _r: False),
                mock.patch.object(game_launch, "own_home", lambda _p: True),
                mock.patch.object(game_launch, "tour", self._fake_tour(tmp)),
                mock.patch.object(
                    screen_proof_drivers,
                    "detect_save_targets",
                    lambda *_a, **_k: {"paths": [], "registry": []},
                ),
                mock.patch.object(
                    screen_proof_drivers,
                    "install_copy_driver",
                    lambda *_a, **_k: {
                        "engine": "unity-mono",
                        "installed": True,
                        "why": "",
                        "info": {
                            "mechanism": "merged",
                            "bepinex_failed": "BepInEx probe install is Windows-only for now",
                        },
                    },
                ),
            ):
                st = visual_qa.run_tour(
                    ws,
                    pid,
                    game,
                    [{"do": "shot", "id": "title"}],
                    executable="Game.exe",
                    paths=["game.dat"],
                )
            self.assertTrue(
                any("BepInEx probe unavailable" in g for g in st["gaps"]), st["gaps"]
            )

    @staticmethod
    def _fake_tour(tmp: Path):
        def fake_tour(exe, root, steps, out_dir, *, probe_dir=None, **_kw):
            out_path = Path(out_dir)
            (out_path / "captures").mkdir(parents=True, exist_ok=True)
            shot_png = out_path / "captures" / "title.png"
            FakeDesktop().capture_client(FakeWindow()).save(shot_png, "PNG")
            return {
                "outcome": "seen",
                "summary": "Captured 1 screen(s).",
                "shots": [
                    {
                        "id": "title",
                        "label": "Title",
                        "file": "title.png",
                        "path": str(shot_png),
                        "width": 320,
                        "height": 240,
                    }
                ],
                "probe": {"requested": 1, "acked": 0, "timed_out": ["title"]},
            }

        return fake_tour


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
