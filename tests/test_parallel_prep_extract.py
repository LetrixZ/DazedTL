"""Regression tests for parallelized preparation, extraction, census and image scanning."""

import importlib
import json
import shutil
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from dazedtl import system
from dazedtl.compatibility import checkpoint_history, original_files
from dazedtl.images import ImageService
from dazedtl.projects.store import Projects
from dazedtl.storage import write_json
from dazedtl.translation import census, operations
from PIL import Image

from tests.engine import engine_package
from tests.rgssad_archives import archive_v3
from tests.test_images import SETTINGS, FixtureImages, wait_until

ace = engine_package("util/ace")
rgssad = importlib.import_module(ace.__name__ + ".rgssad")
rv2json = importlib.import_module(ace.__name__ + ".rv2json")
dazedformat = importlib.import_module("util.dazedformat")

FIXTURE_ACE = Path(__file__).resolve().parent / "fixtures/ace"


def _png(color=(0, 0, 0, 255), size=(8, 8)):
    stream = BytesIO()
    Image.new("RGBA", size, color).save(stream, format="PNG")
    return stream.getvalue()


class ParallelPrepExtractTests(unittest.TestCase):
    def test_blob_contents_streams_in_single_git_process_and_stops_cleanly(self):
        with TemporaryDirectory() as directory:
            game = Path(directory) / "game"
            game.mkdir()
            for index in range(18):
                (game / f"file_{index:02d}.txt").write_bytes(
                    f"content-{index}\n".encode()
                )
            commit = original_files.record(game, original_files.FOUND)
            entries = original_files.files(game, commit)
            blobs = [entries[name][1] for name in sorted(entries)]

            launches = []
            real_popen = system.popen

            def counted_popen(args, *rest, **kwargs):
                launches.append([str(x) for x in args])
                return real_popen(args, *rest, **kwargs)

            with patch.object(system, "popen", side_effect=counted_popen):
                read = dict(checkpoint_history._blob_contents(game, blobs))
                self.assertEqual(len(launches), 1)
                self.assertEqual(len(read), 18)
                for index in range(18):
                    self.assertEqual(
                        read[entries[f"file_{index:02d}.txt"][1]],
                        f"content-{index}\n".encode(),
                    )

                stream = checkpoint_history._blob_contents(game, blobs)
                first_blob, _ = next(stream)
                self.assertEqual(first_blob, blobs[0])
                stream.close()
                self.assertEqual(len(launches), 2)

    def test_rgssad_parallel_extract_and_rebuild_parity(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "Game.rgss3a"
            members = {
                f"Data\\Map{index:03d}.rvdata2": f"payload-{index}".encode() * 50
                for index in range(1, 20)
            }
            archive.write_bytes(archive_v3(list(members.items()), 0x12345678))

            out_dir = root / "out"
            out_dir.mkdir()
            existing = out_dir / "Data/Map001.rvdata2"
            existing.parent.mkdir(parents=True, exist_ok=True)
            existing.write_bytes(b"kept-existing")

            logs = []
            written = rgssad.extract(archive, out_dir, overwrite=False, log=logs.append)
            self.assertEqual(len(written), 18)
            self.assertEqual(existing.read_bytes(), b"kept-existing")
            self.assertIn("kept 1 existing", logs[-1])
            for index in range(2, 20):
                self.assertEqual(
                    (out_dir / f"Data/Map{index:03d}.rvdata2").read_bytes(),
                    members[f"Data\\Map{index:03d}.rvdata2"],
                )

            existing.write_bytes(members["Data\\Map001.rvdata2"])
            rebuilt = root / "Rebuilt.rgss3a"
            count = rgssad.rebuild(archive, rebuilt, out_dir)
            self.assertEqual(count, 19)
            self.assertEqual(rebuilt.read_bytes(), archive.read_bytes())

    def test_dazedformat_and_rv2json_parallel_parity_and_fallback(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            json_dir = root / "json"
            json_dir.mkdir()
            payload = {"text": "あ" * 1024, "list": list(range(200))}
            for index in range(20):
                (json_dir / f"Map{index:03d}.json").write_text(
                    json.dumps(payload, ensure_ascii=False), encoding="utf-8"
                )

            with (
                patch.object(dazedformat, "_PARALLEL_FILES", 4),
                patch.object(dazedformat, "_PARALLEL_BYTES", 1024),
                patch.object(
                    dazedformat,
                    "ProcessPoolExecutor",
                    side_effect=PermissionError("blocked"),
                ),
            ):
                count, errors = dazedformat.format_json_files(json_dir)
            self.assertEqual(count, 20)
            self.assertEqual(errors, [])
            formatted = (json_dir / "Map000.json").read_bytes()
            self.assertEqual(
                formatted,
                json.dumps(payload, indent=4, ensure_ascii=False).encode("utf-8"),
            )

            game = root / "ace"
            shutil.copytree(FIXTURE_ACE / "Data", game / "Data")
            with (
                patch.object(rv2json, "_PARALLEL_FILES", 2),
                patch.object(rv2json, "_PARALLEL_BYTES", 128),
                patch.object(
                    rv2json,
                    "ProcessPoolExecutor",
                    side_effect=PermissionError("blocked"),
                ),
            ):
                rv2json.create(game, log=lambda _line: None)
                for expected in (FIXTURE_ACE / "ace_json").glob("*.json"):
                    self.assertEqual(
                        (game / "ace_json" / expected.name).read_bytes(),
                        expected.read_bytes(),
                    )
                shutil.copytree(
                    FIXTURE_ACE / "translated", game / "ace_json", dirs_exist_ok=True
                )
                rv2json.update(game, skip_backup=True, log=lambda _line: None)
            for expected in (FIXTURE_ACE / "packed").glob("*.rvdata2"):
                self.assertEqual(
                    (game / "Data" / expected.name).read_bytes(),
                    expected.read_bytes(),
                )

    def test_census_parallel_determinism_and_in_memory_take_census(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            game, workspace = root / "game", root / "workspace"
            game.mkdir()
            workspace.mkdir()
            write_json(
                game / "data/System.json",
                {"gameTitle": "冒険", "variables": ["", "変数"]},
            )
            (game / "js").mkdir()
            (game / "js/plugins.js").write_text("var $plugins = [];", encoding="utf-8")
            for index in range(1, 6):
                write_json(
                    game / f"data/Map{index:03d}.json",
                    {
                        "displayName": f"森{index}",
                        "events": [
                            None,
                            {
                                "pages": [
                                    {
                                        "list": [
                                            {
                                                "code": 101,
                                                "indent": 0,
                                                "parameters": ["", 0, 0, 2],
                                            },
                                            {
                                                "code": 401,
                                                "indent": 0,
                                                "parameters": [f"セリフ{index}"],
                                            },
                                        ]
                                    }
                                ]
                            },
                        ],
                    },
                )
            original_files.record(game, original_files.PREPARED, "1.0")

            names = sorted(
                p.relative_to(game).as_posix()
                for p in game.rglob("*")
                if p.is_file() and ".git" not in p.parts
            )
            decoders = SimpleNamespace(
                marshal=lambda _d: None,
                rgssad=lambda _d: [],
                wolf=lambda _n: [],
            )
            seq = census.scan(names, lambda n: (game / n).read_bytes(), decoders)
            with (
                patch.object(census, "_PARALLEL_FILES", 4),
                patch.object(census, "_PARALLEL_BYTES", 64),
                patch.object(
                    census,
                    "ProcessPoolExecutor",
                    side_effect=PermissionError("blocked"),
                ),
            ):
                par = census.scan(names, lambda n: (game / n).read_bytes(), decoders)
            self.assertEqual(par["entries"], seq["entries"])
            self.assertEqual(par["unsent"], seq["unsent"])
            self.assertEqual(par["unreadable"], seq["unreadable"])

            engine = SimpleNamespace(census_decoders=lambda _r, _w: decoders)
            with patch.object(
                original_files,
                "write",
                side_effect=AssertionError(
                    "take_census should not materialize to disk"
                ),
            ):
                summary = operations.take_census(
                    engine,
                    workspace,
                    "proj",
                    game,
                    {},
                    None,
                    lambda: False,
                    lambda _m: None,
                )
            self.assertGreater(summary["runs"], 0)

    def test_image_scan_worker_parallel_batch_parity(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            game = root / "game"
            (game / "img/pictures").mkdir(parents=True)
            for index in range(70):
                color = (index * 3 % 255, 100, 150, 255)
                (game / f"img/pictures/pic_{index:03d}.png").write_bytes(_png(color))

            projects = Projects(workspace)
            record = projects.open({"source": str(game), "engine": "MVMZ"})
            service = ImageService(
                projects,
                SimpleNamespace(source_language=lambda: "Japanese"),
                SETTINGS,
                SimpleNamespace(
                    detect=lambda _root: "MVMZ",
                    rpgmaker_image_key=lambda _root: None,
                ),
                adapter=FixtureImages(),
            )
            self.addCleanup(service.close)
            service.action(record["id"], "scan")
            wait_until(
                lambda: service.state(record["id"])["job"]["status"] != "running",
                "parallel image scan did not finish",
            )
            state = service.state(record["id"])
            self.assertEqual(state["job"]["status"], "complete")
            self.assertEqual(state["job"]["indexed"], 70)


if __name__ == "__main__":
    unittest.main()
