"""The release playtest: its static checks, how the tour's findings join them,
and when its half of the final check settles for either method."""

import json
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from dazedtl.api.contracts.guided import PlaytestStatus
from dazedtl.api.contracts.validation import _close_contracts
from dazedtl.translation.playtest import Playtest, described
from pydantic import TypeAdapter

from tests.probe import Probe

# The checks import the engine's `util` package, which would clash with the
# fakes other tests install, so they run in their own interpreter.
checks = Probe("playtest_checks.py")


def report(review="waiting", **fields):
    return {
        "report": "r",
        "current": True,
        "played": True,
        "problems": [{"kind": "fit", "fix": "text-qa", "review": review}],
        "gaps": [],
        **fields,
    }


class PlaytestTests(unittest.TestCase):
    def test_checks_and_tour_find_what_text_qa_cannot(self):
        returncode, output = checks.result()
        self.assertEqual(returncode, 0, output)

    def test_text_problems_after_qa_send_either_method_to_its_next_round(self):
        for method in ("guided", "len"):
            text = {"qa": {"status": {"stage": "complete"}}}
            helper = Playtest(
                SimpleNamespace(
                    backend=SimpleNamespace(guided_text_state=lambda *_: text),
                    projects=SimpleNamespace(get=lambda _id: {"method": method}),
                ),
                SimpleNamespace(focus=lambda _id: "release"),
            )
            with (
                mock.patch.object(helper, "operation", return_value=None),
                mock.patch.object(
                    helper, "fixes", return_value={"file": "f", "in_game": False}
                ),
                mock.patch.object(helper, "layout", return_value=None),
                mock.patch.object(helper, "stops", return_value=[]),
            ):
                text["playtest"] = described(report(), False)
                status = helper.status("p", {})
                _close_contracts()
                TypeAdapter(PlaytestStatus).validate_json(
                    json.dumps(status), strict=True
                )
                self.assertEqual((status["waiting"], status["settled"]), (1, False))
                self.assertIn("run qa --prepare", status["next"], method)
                # QA's next round took the problem, so a play after its apply
                # settles the check.
                text["playtest"] = described(report("reviewing"), False)
                self.assertTrue(helper.status("p", {})["settled"], method)

    def test_text_problems_with_the_review_off_are_the_assistants_to_correct(self):
        text = {"qa": {"status": {}}, "playtest": described(report("off"), False)}
        helper = Playtest(
            SimpleNamespace(
                backend=SimpleNamespace(guided_text_state=lambda *_: text),
                projects=SimpleNamespace(get=lambda _id: {"method": "len"}),
            ),
            SimpleNamespace(focus=lambda _id: None),
        )
        with (
            mock.patch.object(helper, "operation", return_value=None),
            mock.patch.object(
                helper, "fixes", return_value={"file": "f", "in_game": False}
            ),
            mock.patch.object(helper, "layout", return_value=None),
            mock.patch.object(helper, "stops", return_value=[]),
        ):
            status = helper.status("p", {})
            self.assertEqual((status["waiting"], status["settled"]), (0, True))
            self.assertIn("yourself with correction receipts", status["next"])
            self.assertNotIn("qa --prepare", status["next"])
            # A report that could not play the game still lists them.
            text["playtest"] = described(report("off", played=False), False)
            status = helper.status("p", {})
            self.assertTrue(status["settled"])
            self.assertIn("yourself with correction receipts", status["next"])

    def test_the_layout_check_plays_mv_and_mz_alone(self):
        # VX Ace and every other engine have no hidden window that plays
        # them: the check is not offered there, and no box of theirs reads
        # as proven.
        for engine in ("ACE", "WOLF"):
            helper = Playtest(
                SimpleNamespace(
                    projects=SimpleNamespace(get=lambda _id: {"backend_id": "n"}),
                    record=lambda _id, engine=engine: ({}, {"engine": engine}),
                ),
                SimpleNamespace(),
            )
            with self.assertRaisesRegex(ValueError, "MV and MZ"):
                helper.run("p", "layout", widths={"width": 50})
            with self.assertRaisesRegex(ValueError, "MV and MZ"):
                helper.run("p", "status")

    def test_the_final_check_settles_only_on_a_current_quiet_play(self):
        crash = {"kind": "crash", "fix": "game"}
        cases = {
            "nothing waits": (report("reviewing"), False, True),
            # No QA round takes text problems while Text QA's review is off.
            "the review is off": (report("off"), False, True),
            "a play runs": (report("reviewing"), True, False),
            "text waits for QA": (report(), False, False),
            "the game changed": (report(current=False), False, False),
            "no report": ({"current": False, "problems": [], "gaps": []}, False, False),
            "unreadable": (report("reviewing", unreadable="x"), False, False),
            "a crash stops it": (
                report(played=False, problems=[crash]),
                False,
                False,
            ),
            "it could not play, with nothing to fix": (
                report(played=False, problems=[]),
                False,
                True,
            ),
            "it played, a crash among its problems": (
                report(problems=[crash]),
                False,
                True,
            ),
        }
        for name, (state, running, expected) in cases.items():
            self.assertEqual(described(state, running)["settled"], expected, name)
        # Only a crash that kept the tour from playing stops the check, so
        # both methods' Playtest panels read Blocked for it and no other.
        stopping = [
            described(report(played=played, problems=[crash]), False)["stopping"]
            for played in (False, True)
        ]
        self.assertEqual(stopping, [1, 0])
        # A report the game outgrew holds no text for QA's next round.
        self.assertEqual(described(report(current=False), False)["waiting"], 0)

    def _run_page_js(self, body: str, plan: dict | None = None) -> dict:
        page_js = (
            Path(__file__).resolve().parents[1]
            / "backend/dazedtl/engine/util/playtest/harness/page.js"
        )
        plan_json = json.dumps(plan or {"stops": []})
        runner = f"""
const fs = require("fs");
const vm = require("vm");
const events = [];
const listeners = {{}};
const ctx = {{
  console,
  setTimeout,
  clearTimeout,
  requestAnimationFrame: (fn) => setTimeout(fn, 0),
  Date,
  Math,
  Number,
  String,
  Boolean,
  Array,
  Object,
  Set,
  Map,
  WeakMap,
  WeakSet,
  Error,
  RegExp,
  JSON,
  Promise,
  dazedtlHarness: {{
    send: (type, data) => events.push({{ type, data }}),
    plan: () => ({plan_json}),
    capture: () => null,
  }},
  addEventListener: (name, fn) => (listeners[name] ||= []).push(fn),
  SceneManager: {{
    _scene: null,
    run() {{}},
    stop() {{}},
    updateMain() {{}},
    isSceneChanging: () => false,
    goto() {{}},
    push() {{}},
    pop() {{}},
  }},
  Bitmap: function Bitmap() {{}},
  Window_Base: function Window_Base() {{}},
  Window_Help: function Window_Help() {{}},
  Window_Message: function Window_Message() {{}},
  Window_Selectable: function Window_Selectable() {{}},
  Window_ChoiceList: function Window_ChoiceList() {{}},
  Window_BattleLog: function Window_BattleLog() {{}},
  Sprite_Battleback: function Sprite_Battleback() {{}},
  Graphics: {{ width: 816, height: 624, boxWidth: 816, boxHeight: 624, frameCount: 0, printError() {{}}, printLoadingError() {{}} }},
  Input: {{ _currentState: {{}}, keyMapper: {{}}, update() {{}} }},
  TouchInput: {{ update() {{}} }},
  DataManager: {{ isEventTest: () => false }},
  StorageManager: {{}},
  AudioManager: {{}},
  $dataSystem: {{}},
  $dataTroops: [],
  $dataEnemies: [],
  $gameMap: {{ isEventRunning: () => false }},
  $gameMessage: {{ isBusy: () => false }},
  $gameParty: {{ members: () => [] }},
  KeyboardEvent: function KeyboardEvent(type, opts) {{ this.type = type; Object.assign(this, opts); }},
  document: {{ dispatchEvent() {{}} }},
}};
ctx.Bitmap.prototype.drawText = function () {{}};
ctx.Bitmap.prototype.measureTextWidth = (t) => String(t).length * 10;
ctx.Window_Base.prototype.initialize = function () {{}};
ctx.Window_Base.prototype.createContents = function () {{}};
ctx.Window_Base.prototype.processCharacter = function () {{}};
ctx.Window_Base.prototype.processNewLine = function () {{}};
ctx.Window_Base.prototype.flushTextState = function () {{}};
ctx.Window_Base.prototype.contentsWidth = function () {{ return 926; }};
ctx.Window_Base.prototype.contentsHeight = function () {{ return 120; }};
ctx.Window_Selectable.prototype = Object.create(ctx.Window_Base.prototype);
ctx.Window_Selectable.prototype.constructor = ctx.Window_Selectable;
ctx.Window_ChoiceList.prototype = Object.create(ctx.Window_Selectable.prototype);
ctx.Window_ChoiceList.prototype.constructor = ctx.Window_ChoiceList;
ctx.Window_ChoiceList.prototype.open = function () {{}};
ctx.Window_ChoiceList.prototype.start = function () {{}};
ctx.Window_Help.prototype = Object.create(ctx.Window_Base.prototype);
ctx.Window_Help.prototype.constructor = ctx.Window_Help;
ctx.Window_Help.prototype.setItem = function () {{}};
ctx.Window_Message.prototype = Object.create(ctx.Window_Base.prototype);
ctx.Window_Message.prototype.constructor = ctx.Window_Message;
ctx.Window_Message.prototype.onEndOfText = function () {{}};
ctx.Window_Message.prototype.startMessage = function () {{}};
ctx.Window_Message.prototype.newPage = function () {{}};
ctx.Window_Message.prototype.updateMessage = function () {{ return false; }};
ctx.Window_BattleLog.prototype = Object.create(ctx.Window_Base.prototype);
ctx.Window_BattleLog.prototype.constructor = ctx.Window_BattleLog;
ctx.Window_BattleLog.prototype.addText = function () {{}};
ctx.window = ctx;
vm.runInNewContext(fs.readFileSync({json.dumps(str(page_js))}, "utf8"), ctx);
const fireLoad = () => {{ for (const fn of listeners.load || []) fn(); }};
{"fireLoad();" if plan is None else ""}
(async () => {{
{body}
}})().then(
  (out) => console.log(JSON.stringify({{ out, events }})),
  (err) => {{ console.error(err); process.exit(1); }}
);
"""
        proc = subprocess.run(
            ["node", "-e", runner],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_overflow_bounds_by_contents_bitmap_size(self):
        result = self._run_page_js(
            """
            const win = new ctx.Window_Message();
            win.contents = { width: 776, height: 120 };
            win.visible = true;
            win.worldVisible = true;
            win.worldAlpha = 1;
            win.getBounds = () => ({ x: 0, y: 0, width: 776, height: 120 });
            win.alpha = 1;
            win.opacity = 255;
            win.contentsOpacity = 255;
            win.openness = 255;
            win.bitmap = win.contents;
            win.children = [];
            ctx.SceneManager._scene = {
              constructor: { name: "Scene_Map" },
              visible: true,
              worldVisible: true,
              alpha: 1,
              children: [win],
            };
            win.flushTextState({ buffer: "Overflowed text", x: 800, y: 0, height: 36, drawing: true });
            await ctx.window.__playtest.look();
            return true;
            """
        )
        errors = [e["data"] for e in result["events"] if e["type"] == "error"]
        self.assertEqual(errors, [])
        overflows = [e["data"] for e in result["events"] if e["type"] == "overflow"]
        self.assertEqual(len(overflows), 1)
        self.assertEqual(overflows[0]["width"], 776)
        self.assertEqual(overflows[0]["edge"], "right")

    def test_new_game_advances_splash_screen_to_title_then_map(self):
        result = self._run_page_js(
            """
            const cmd = {
              _list: [{ symbol: "newGame" }],
              _handlers: {
                newGame() {
                  ctx.SceneManager._scene = { constructor: { name: "Scene_Map" }, isBusy: () => false };
                },
              },
              _index: 0,
              visible: true,
              active: true,
              isOpen: () => true,
              isOpenAndActive: () => true,
              findSymbol(s) { return this._list.findIndex((x) => x.symbol === s); },
              maxItems() { return this._list.length; },
              index() { return this._index; },
              select(i) { this._index = i; },
              currentData() { return this._list[this._index]; },
              isCurrentItemEnabled: () => true,
              callOkHandler() {
                const sym = this.currentData().symbol;
                if (this._handlers[sym]) this._handlers[sym]();
              },
            };
            ctx.SceneManager._scene = { constructor: { name: "Scene_Splash" }, isBusy: () => false };
            ctx.document.dispatchEvent = (ev) => {
              if (ev.type !== "keydown" || ev.keyCode !== 13) return;
              const name = ctx.SceneManager._scene.constructor.name;
              if (name === "Scene_Splash") {
                ctx.SceneManager._scene = { constructor: { name: "Scene_Title" }, isBusy: () => false, _commandWindow: cmd };
              } else if (name === "Scene_Title") {
                cmd.callOkHandler();
              }
            };
            const ticker = setInterval(() => { ctx.Graphics.frameCount++; }, 1);
            try {
              fireLoad();
              // Wait for tour("new-game") to send "done".
              for (let i = 0; i < 150 && !events.some((e) => e.type === "done"); i++) {
                await new Promise((r) => setTimeout(r, 20));
              }
            } finally {
              clearInterval(ticker);
            }
            return true;
            """,
            plan={"stops": [{"id": "new-game"}]},
        )
        stops = [e["data"] for e in result["events"] if e["type"] == "stop"]
        self.assertEqual(len(stops), 1, result["events"])
        self.assertEqual(stops[0]["id"], "new-game")
        self.assertEqual(stops[0]["status"], "done", stops[0])
