"""Tests for the built-in RPG Maker MV/MZ/VX Ace starter unit extractor."""

import importlib
import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from dazedtl.compatibility import original_files
from dazedtl.storage import write_json
from dazedtl.translation import census, operations, organize, rpgmaker_extract
from dazedtl.translation.jobs import RunStore

from tests.engine import engine_package

ruby_marshal = importlib.import_module(
    engine_package("util/ace").__name__ + ".ruby_marshal"
)
FIXTURE_ACE = Path(__file__).resolve().parent / "fixtures/ace"


def _cmd(code, *params):
    return {"code": code, "indent": 0, "parameters": list(params)}


class RpgmakerExtractTests(unittest.TestCase):
    def test_mvmz_extract_covers_standard_census_and_validates(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            game = root / "game"
            (game / "www/data").mkdir(parents=True)
            (game / "www/js").mkdir(parents=True)
            (game / "www/js/rmmz_core.js").write_text("", encoding="utf-8")
            (game / "www/js/plugins.js").write_text(
                'var $plugins = [{"name":"MPP_ChoiceEX","status":true,"description":"","parameters":{}}];',
                encoding="utf-8",
            )
            write_json(
                game / "www/data/Actors.json",
                [
                    None,
                    {
                        "id": 1,
                        "name": "アリス",
                        "nickname": "見習い",
                        "profile": "魔法使い",
                    },
                ],
            )
            write_json(
                game / "www/data/Items.json",
                [None, {"id": 1, "name": "薬草", "description": "HPを回復"}],
            )
            write_json(
                game / "www/data/Skills.json",
                [
                    None,
                    {
                        "id": 1,
                        "name": "火球",
                        "description": "炎を放つ",
                        "message1": "が唱えた！",
                        "message2": "",
                    },
                ],
            )
            write_json(
                game / "www/data/System.json",
                {
                    "gameTitle": "森の冒険",
                    "currencyUnit": "G",
                    "armorTypes": ["", "軽装"],
                    "weaponTypes": ["", "剣"],
                    "equipTypes": ["", "武器"],
                    "elements": ["", "炎"],
                    "skillTypes": ["", "魔法"],
                    "terms": {
                        "basic": ["レベル"],
                        "commands": ["戦う"],
                        "params": ["攻撃力"],
                        "messages": {"actionFailure": "効かなかった！"},
                    },
                },
            )
            write_json(
                game / "www/data/MapInfos.json",
                [None, {"id": 1, "name": "始まりの森"}],
            )
            write_json(
                game / "www/data/Map001.json",
                {
                    "displayName": "森の入口",
                    "events": [
                        None,
                        {
                            "id": 1,
                            "name": "EV001",
                            "pages": [
                                {
                                    "list": [
                                        _cmd(101, "face", 0, 0, 2, "村長"),
                                        _cmd(401, "よく来たな。"),
                                        _cmd(401, "森へ行け。"),
                                        _cmd(101, "", 0, 0, 2, ""),
                                        _cmd(401, "「……」"),
                                        _cmd(105, 2, False),
                                        _cmd(405, "昔々の物語"),
                                        _cmd(102, ["進む", "戻る"], 1, 0, 2, 0),
                                        _cmd(402, 0, "進む"),
                                        _cmd(108, "選択肢ヘルプ"),
                                        _cmd(408, "森の奥へ進む"),
                                        _cmd(320, 1, "勇者"),
                                    ]
                                }
                            ],
                        },
                    ],
                },
            )

            extracted = rpgmaker_extract.extract(game)
            self.assertEqual(extracted["engine"], "MVMZ")
            units = extracted["units"]
            validated = organize.units_input({"version": 1, "units": units})
            self.assertEqual(len(validated), len(units))

            by_source = {u["source"]: u for u in units}
            self.assertEqual(by_source["よく来たな。\n森へ行け。"]["speaker"], "村長")
            self.assertEqual(by_source["よく来たな。\n森へ行け。"]["kind"], "dialogue")
            self.assertEqual(
                by_source["よく来たな。\n森へ行け。"]["location"],
                {
                    "file": "www/data/Map001.json",
                    "pointers": [
                        "/events/1/pages/0/list/1/parameters/0",
                        "/events/1/pages/0/list/2/parameters/0",
                    ],
                },
            )
            self.assertIn("村長", by_source)
            self.assertIn("「……」", by_source)
            self.assertEqual(by_source["昔々の物語"]["kind"], "narration")
            self.assertIn("進む", by_source)
            self.assertIn("森の奥へ進む", by_source)
            self.assertIn("勇者", by_source)

            names = sorted(
                p.relative_to(game).as_posix() for p in game.rglob("*") if p.is_file()
            )
            decoders = SimpleNamespace(
                marshal=ruby_marshal.load, rgssad=lambda _d: [], wolf=lambda _n: []
            )
            scan = census.scan(names, lambda n: (game / n).read_bytes(), decoders)
            sources = [u["source"] for u in units]
            report, uncovered = census.coverage(scan, sources, set(), [])
            unsent_report, unsent_left = census.unsent(scan, sources, [])
            self.assertEqual(report["uncovered"], 0, uncovered)
            self.assertEqual(unsent_left, [])
            self.assertEqual(unsent_report["extracted"], unsent_report["runs"])

    def test_ace_extract_handles_dict_mapinfos_and_parallel_fallback(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            game = root / "ace"
            shutil.copytree(FIXTURE_ACE / "ace_json", game / "ace_json")
            (game / "Data").mkdir()
            (game / "Data/System.rvdata2").write_bytes(b"")

            seq = rpgmaker_extract.extract(game)
            with (
                patch.object(rpgmaker_extract, "_PARALLEL_FILES", 2),
                patch.object(rpgmaker_extract, "_PARALLEL_BYTES", 64),
                patch.object(
                    rpgmaker_extract,
                    "ProcessPoolExecutor",
                    side_effect=PermissionError("blocked"),
                ),
            ):
                par = rpgmaker_extract.extract(game)
            self.assertEqual(seq["engine"], "ACE")
            self.assertEqual(par["units"], seq["units"])
            self.assertTrue(any(u["id"].startswith("MapInfos/") for u in seq["units"]))
            organize.units_input({"version": 1, "units": seq["units"]})

    def test_operation_extract_rpgmaker_writes_units_file(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            game, workspace = root / "game", root / "workspace"
            game.mkdir()
            workspace.mkdir()
            write_json(game / "data/System.json", {"gameTitle": "テスト"})
            (game / "js").mkdir()
            (game / "js/plugins.js").write_text("var $plugins = [];", encoding="utf-8")
            original_files.record(game, original_files.PREPARED, "1.0")

            store = RunStore(workspace)
            job = store.create("proj", {"kind": "operation"})
            engine = SimpleNamespace(git_status=lambda _s, _o: {"configured": False})
            result = operations.execute(
                engine,
                workspace,
                job,
                {
                    "action": "extract_rpgmaker",
                    "source": str(game),
                    "options": {},
                    "arguments": {},
                },
                lambda: False,
                lambda _m: None,
            )
            self.assertEqual(result["output"], rpgmaker_extract.DEFAULT_OUTPUT)
            self.assertEqual(result["engine"], "MVMZ")
            self.assertEqual(result["units"], 1)
            written = json.loads(
                (game / rpgmaker_extract.DEFAULT_OUTPUT).read_text(encoding="utf-8")
            )
            self.assertEqual(written["units"][0]["source"], "テスト")

    def test_mvmz_extract_opens_map_bundles_and_covers_census(self):
        with TemporaryDirectory() as directory:
            game = Path(directory) / "game"
            (game / "data").mkdir(parents=True)
            (game / "js").mkdir(parents=True)
            (game / "js/rmmz_core.js").write_text("", encoding="utf-8")
            (game / "js/plugins.js").write_text("var $plugins = [];", encoding="utf-8")
            write_json(game / "data/System.json", {"gameTitle": "森の生活"})
            map1 = {
                "displayName": "始まりの森",
                "events": [
                    None,
                    {
                        "id": 1,
                        "name": "EV001",
                        "pages": [
                            {
                                "list": [
                                    _cmd(101, "", 0, 0, 2, "村長"),
                                    _cmd(401, "ようこそ！"),
                                    _cmd(102, ["はい", "いいえ"], 1, 0, 2, 0),
                                ]
                            }
                        ],
                    },
                ],
            }
            write_json(
                game / "data/MapBundle_1.json",
                {
                    "1": "{\n"
                    + json.dumps(map1, ensure_ascii=False, separators=(",", ":"))[1:]
                },
            )
            write_json(
                game / "data/MapBundleIndex.json",
                {"fileName": "MapBundleIndex.json", "files": ["MapBundle_1.json"]},
            )

            extracted = rpgmaker_extract.extract(game)
            units = extracted["units"]
            self.assertEqual(
                len(organize.units_input({"version": 1, "units": units})), len(units)
            )
            by_source = {u["source"]: u for u in units}
            self.assertEqual(
                by_source["ようこそ！"]["location"],
                {
                    "file": "data/MapBundle_1.json",
                    "pointers": ["/1/events/1/pages/0/list/1/parameters/0"],
                },
            )
            self.assertEqual(
                by_source["始まりの森"]["location"]["pointers"], ["/1/displayName"]
            )

            names = sorted(
                p.relative_to(game).as_posix() for p in game.rglob("*") if p.is_file()
            )
            decoders = SimpleNamespace(
                marshal=ruby_marshal.load, rgssad=lambda _d: [], wolf=lambda _n: []
            )
            scan = census.scan(names, lambda n: (game / n).read_bytes(), decoders)
            sources = [u["source"] for u in units]
            report, uncovered = census.coverage(scan, sources, set(), [])
            unsent_report, unsent_left = census.unsent(scan, sources, [])
            self.assertEqual(report["uncovered"], 0, uncovered)
            self.assertEqual(unsent_left, [], unsent_report)


if __name__ == "__main__":
    unittest.main()
