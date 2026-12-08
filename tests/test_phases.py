"""An Assistant-led job's phases and who holds each (translation/phases)."""

import re
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from dazedtl.translation import len_steps, phases
from util.len_translation import BUNDLED_SKILL

OPTIONS = {
    "mode": "agent",
    "include_images": False,
    "thorough_investigation": False,
    "text_qa": "release",
    "instructions": "",
}
COMMAND = "helper"


class Clock:
    """The time util.workers stamps records with, moved by hand."""

    def __init__(self):
        self.at = datetime(2026, 12, 1, tzinfo=UTC)

    def __call__(self):
        self.at += timedelta(seconds=1)
        return self.at.isoformat()

    def wait(self, **delta):
        self.at += timedelta(**delta)


def facts(progress=None, translation="missing", review="done", options=OPTIONS):
    return phases.Facts(
        options,
        progress or {},
        {"state": translation, "run": "run-1", "mode": "agent"},
        lambda: {"step": review},
    )


class Phases(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name)
        self.clock = Clock()
        clocked = patch("util.workers.now", self.clock)
        clocked.start()
        self.addCleanup(clocked.stop)

    def move(self, *args, **kwargs):
        return phases.next_move(self.workspace, "game", facts(*args, **kwargs), COMMAND)

    def take(self, phase, worker):
        return phases.take(self.workspace, "game", phase, OPTIONS, worker=worker)

    def finish(self, phase, worker, blocked=None):
        return phases.finish(
            self.workspace, "game", phase, OPTIONS, worker=worker, blocked=blocked
        )

    def test_a_second_name_for_a_held_phase_is_refused_however_long_its_holder_is_silent(
        self,
    ):
        """Catches two workers writing the same game files at once."""
        first = self.move()
        self.assertEqual(first["phase"], "preparation")
        name = first["start"][0]["worker"]
        self.assertIn(
            f"brief --phase preparation --worker {name}", first["start"][0]["prompt"]
        )
        self.take("preparation", name)
        self.clock.wait(days=3)
        with self.assertRaisesRegex(ValueError, f"held by {name}"):
            self.take("preparation", "preparation-9")
        # The holder asking again gets its brief again.
        self.take("preparation", name)
        self.finish("preparation", name)
        self.take("preparation", "preparation-9")
        phases.release(self.workspace, "game", "preparation")
        self.take("preparation", "preparation-10")
        # A released worker is told to stop at its next brief or finish.
        for told in (
            lambda: self.take("preparation", "preparation-9"),
            lambda: self.finish("preparation", "preparation-9"),
        ):
            with self.assertRaisesRegex(ValueError, "You were released. Stop"):
                told()

    def test_a_held_phase_with_no_report_is_released_by_a_fresh_orchestrator(self):
        """Catches a resumed job that waits forever on a worker that is gone."""
        name = self.move()["start"][0]["worker"]
        self.take("preparation", name)
        held = self.move()
        self.assertEqual(held.get("holder"), name)
        self.assertNotIn("start", held)
        self.assertIn(f"{COMMAND} release --phase preparation", held["next"])
        phases.release(self.workspace, "game", "preparation")
        again = self.move()
        self.assertEqual(again["phase"], "preparation")
        self.assertNotEqual(again["start"][0]["worker"], name)

    def test_a_phase_that_does_not_finish_is_not_restarted_without_end_and_never_stuck(
        self,
    ):
        """Catches an orchestrator that restarts a phase forever, paying for a
        fresh worker each time, and a phase blocked on something the user
        then gave that is never started again."""
        phases.copied(self.workspace, "game", None, by_user=True)
        for _ in range(2):
            name = self.move()["start"][0]["worker"]
            self.take("preparation", name)
            phases.release(self.workspace, "game", "preparation")
        capped = self.move()
        self.assertNotIn("start", capped)
        self.assertIn("ended twice without a report", capped["next"])
        # The helper's prepare, an assistant's call, starts nothing again.
        phases.copied(self.workspace, "game", None, by_user=False)
        self.assertNotIn("start", self.move())
        # The user's own copy in DazedTL does.
        phases.copied(self.workspace, "game", None, by_user=True)
        name = self.move()["start"][0]["worker"]
        self.take("preparation", name)
        # A blocked report is asked once, not counted, and named again.
        self.finish("preparation", name, blocked="The game's version, before release.")
        for _ in range(2):
            asked = self.move()
            self.assertEqual(
                asked.get("blocked"), "The game's version, before release."
            )
            self.assertNotIn("start", asked)
            answered = phases.next_move(
                self.workspace, "game", facts(), COMMAND, answer="1.02"
            )
            name = answered["start"][0]["worker"]
            self.assertEqual(
                self.take("preparation", name),
                {"line": "The game's version, before release.", "answer": "1.02"},
            )
            self.finish(
                "preparation", name, blocked="The game's version, before release."
            )
        self.assertEqual(self.move()["phase"], "preparation")
        self.assertIn("start", self.move())

    def test_a_stopped_worker_stops_its_phase_until_the_user_copies_again(self):
        """Catches a phase whose model refuses the work being started again
        for another worker that refuses too, and a stop Progress never shows
        or shows after the user resumed."""
        phases.copied(self.workspace, "game", None, by_user=True)
        done = {"preparation": "complete"}
        for phase in ("preparation", "investigation"):
            self.take(phase, f"{phase}-1")
            self.finish(phase, f"{phase}-1")
        name = self.move(done)["start"][0]["worker"]
        self.take("extraction", name)
        with self.assertRaisesRegex(ValueError, "not both"):
            phases.finish(
                self.workspace,
                "game",
                "extraction",
                OPTIONS,
                worker=name,
                blocked="x",
                stopped="y",
            )
        told = phases.finish(
            self.workspace,
            "game",
            "extraction",
            OPTIONS,
            worker=name,
            stopped="The model won't translate Map012's scene",
        )
        self.assertIn("tells the user", told["next"])
        self.assertEqual(
            phases.stopped_at(self.workspace, "game"),
            {
                "phase": "extraction",
                "reason": "The model won't translate Map012's scene",
            },
        )
        for _ in range(2):
            stopped = self.move(done)
            self.assertNotIn("start", stopped)
            self.assertIn("Map012's scene. Tell the user", stopped["next"])
            self.assertIn("switch the model", stopped["next"])
        # An assistant's own prepare goes on with nothing.
        phases.copied(self.workspace, "game", None, by_user=False)
        self.assertNotIn("start", self.move(done))
        # The user's copy, perhaps with another model, starts it again.
        phases.copied(self.workspace, "game", None, by_user=True)
        self.assertIsNone(phases.stopped_at(self.workspace, "game"))
        self.assertIn("start", self.move(done))
        # Ends with no report show on Progress too.
        for _ in range(2):
            name = self.move(done)["start"][0]["worker"]
            self.take("extraction", name)
            phases.release(self.workspace, "game", "extraction")
        self.assertEqual(
            phases.stopped_at(self.workspace, "game"),
            {"phase": "extraction", "reason": phases.NO_REPORT},
        )

    def test_a_phase_done_after_ends_with_no_report_shows_no_stop(self):
        """Catches Progress reading Blocked for the rest of a run whose
        session finished alone a phase two workers ended without a report."""
        phases.copied(self.workspace, "game", None, by_user=True)
        done = {"preparation": "complete"}
        self.take("preparation", "preparation-1")
        self.finish("preparation", "preparation-1")
        for _ in range(2):
            name = self.move(done)["start"][0]["worker"]
            self.take("investigation", name)
            phases.release(self.workspace, "game", "investigation")
        phases.take(
            self.workspace, "game", "investigation", OPTIONS, alone="The user said so"
        )
        phases.finish(self.workspace, "game", "investigation", OPTIONS)
        self.assertEqual(self.move(done)["phase"], "extraction")
        self.assertIsNone(phases.stopped_at(self.workspace, "game"))

    def test_a_job_begun_before_end_reports_goes_on_from_its_first_unfinished_phase(
        self,
    ):
        """Catches an update that strands a job in progress, starting it
        over at preparation."""
        done = {"preparation": "complete", "extraction": "complete"}
        self.assertEqual(self.move(done, "working")["phase"], "translation")
        name = self.move(done, "done")["start"][0]["worker"]
        self.take("injection", name)
        self.finish("injection", name)
        self.assertEqual(self.move(done, "done")["phase"], "checks")
        # Work that no longer covers a phase, such as new translations,
        # reopens it after its worker reported it done.
        phases.progress_reopened(self.workspace, "game", ["injection", "qa", "patch"])
        again = self.move(done, "done")
        self.assertEqual(again["phase"], "injection")
        self.assertNotEqual(again["start"][0]["worker"], name)

    def test_an_extraction_that_organized_no_run_counts_as_a_restart(self):
        """Catches an orchestrator that names extraction forever while its
        workers report done without organizing a run."""
        done = {"preparation": "complete"}
        move = self.move(done)
        self.assertEqual(move["phase"], "investigation")
        name = move["start"][0]["worker"]
        self.take("investigation", name)
        self.finish("investigation", name)
        for _ in range(2):
            name = self.move(done)["start"][0]["worker"]
            self.take("extraction", name)
            self.finish("extraction", name)
        self.assertIn("ended twice", self.move(done)["next"])

    def test_an_update_names_its_images_again(self):
        """Catches the task after an official update never sending a worker
        to the new version's images, which the old prompt's update task
        translated."""
        options = {**OPTIONS, "include_images": True}
        for phase in ("preparation", "investigation", "extraction", "images"):
            name = f"{phase}-1"
            phases.take(self.workspace, "game", phase, options, worker=name)
            phases.finish(self.workspace, "game", phase, options, worker=name)
        phases.update_applied(self.workspace, "game")
        phases.copied(self.workspace, "game", "1.1", by_user=True)
        named = []
        for translation in ("missing", "done"):
            move = phases.next_move(
                self.workspace,
                "game",
                facts(translation=translation, options=options),
                COMMAND,
            )
            named.append(move["phase"])
            name = move["start"][0]["worker"]
            phases.take(self.workspace, "game", move["phase"], options, worker=name)
            phases.finish(self.workspace, "game", move["phase"], options, worker=name)
        self.assertEqual(named, ["extraction", "images"])

    def test_an_update_names_the_images_of_a_job_begun_before_end_reports(self):
        """Catches the update of a job its session finished before the end
        reports giving no worker the new version's images, which the
        progress report leaves done however often it is written again."""
        options = {**OPTIONS, "include_images": True}
        done = dict.fromkeys(
            ("preparation", "extraction", "images", "injection", "qa", "patch"),
            "complete",
        )
        phases.update_applied(self.workspace, "game")
        phases.copied(self.workspace, "game", "1.1", by_user=True)
        # The progress report reopens extraction and the phases after it but
        # images, which it reads from the image records.
        progress = {
            **done,
            **dict.fromkeys(("extraction", "injection", "qa", "patch"), "pending"),
        }

        def move():
            return phases.next_move(
                self.workspace,
                "game",
                facts(progress, "done", options=options),
                COMMAND,
            )

        for phase in ("extraction", "images"):
            started = move()
            self.assertEqual(started["phase"], phase)
            name = started["start"][0]["worker"]
            phases.take(self.workspace, "game", phase, options, worker=name)
            phases.finish(self.workspace, "game", phase, options, worker=name)
            # Its worker's reports leave images complete.
            progress[phase] = "complete"
        self.assertEqual(move()["phase"], "injection")

    def test_an_update_an_older_session_finished_leaves_only_its_images(self):
        """Catches a new prompt sending a job back to extraction after a
        session of the old prompt carried out an update and reported every
        phase complete."""
        options = {**OPTIONS, "include_images": True}
        phases.update_applied(self.workspace, "game")
        progress = dict.fromkeys(
            ("preparation", "extraction", "images", "injection", "qa", "patch"),
            "complete",
        )
        move = phases.next_move(
            self.workspace, "game", facts(progress, "done", options=options), COMMAND
        )
        self.assertEqual(move["phase"], "images")

    def test_a_run_organized_again_in_another_mode_is_no_restart(self):
        """Catches an orchestrator that tells the user to copy the prompt
        again after the user changed the mode twice, as if extraction had
        twice ended with no report."""
        name = self.move({"preparation": "complete"})["start"][0]["worker"]
        self.take("investigation", name)
        self.finish("investigation", name)
        for number in range(3):
            move = self.move({"preparation": "complete"}, "stale")
            self.assertEqual(move["phase"], "extraction")
            self.assertIn("start", move, move["next"])
            name = move["start"][0]["worker"]
            self.take("extraction", name)
            self.finish("extraction", name)

    def test_only_extraction_held_keeps_an_estimate_from_approval(self):
        """Catches an estimate of a project without a record, such as a
        Guided one, held back or given a record by asking, as every snapshot
        asks, or one held back by another phase's worker."""
        self.assertFalse(phases.preparing(self.workspace, "game"))
        self.assertFalse(any(self.workspace.rglob("*")))
        self.take("preparation", "preparation-1")
        self.assertFalse(phases.preparing(self.workspace, "game"))
        self.take("extraction", "extraction-1")
        self.assertTrue(phases.preparing(self.workspace, "game"))

    def test_no_worker_takes_the_thorough_investigation(self):
        """Catches a worker told to start no subagents being handed the
        three-pass discovery, which starts three."""
        options = {**OPTIONS, "thorough_investigation": True}
        with self.assertRaisesRegex(ValueError, "no worker takes it"):
            phases.take(self.workspace, "game", "investigation", options, worker="w")
        phases.take(self.workspace, "game", "investigation", options)

    def test_every_section_a_brief_names_is_in_its_file(self):
        """Catches a brief that sends its worker to a section a skill edit
        renamed, which the worker then cannot find."""
        for phase in len_steps.BRIEFED:
            for update in (None, "1.1"):
                for name, headings in len_steps.reading(phase, update):
                    text = (BUNDLED_SKILL / name).read_text(encoding="utf-8")
                    found = set(re.findall(r"^#+ (.+)$", text, re.MULTILINE))
                    self.assertLessEqual(set(headings), found, f"{phase}: {name}")

    def test_sequential_and_compact_options_shape_orchestration_and_discovery(self):
        from util.skills import load_project_setup

        seq_options = {
            **OPTIONS,
            "assistant_context": "compact",
            "assistant_parallelism": "sequential",
        }
        move = phases.next_move(
            self.workspace,
            "game",
            phases.Facts(
                seq_options,
                {
                    "preparation": "complete",
                    "investigation": "complete",
                    "extraction": "complete",
                },
                {"state": "waiting", "mode": "live", "run": "run-1"},
                lambda: {"step": "none"},
            ),
            COMMAND,
        )
        self.assertEqual(move["phase"], "translation")
        self.assertNotIn("start", move)
        prompt_text = len_steps.prompt(
            len_steps.Inputs(
                "helper",
                "C:/game",
                seq_options,
                "SKILL.md",
                "setup.md",
                "Japanese",
                "English",
            )
        )
        self.assertIn("sequential", prompt_text.lower())
        self.assertIn("compact (< 100k)", prompt_text.lower())
        self.assertNotIn("images worker orchestrate names beside it", prompt_text)
        brief_text = len_steps.brief(
            len_steps.Inputs(
                "helper",
                "C:/game",
                seq_options,
                "SKILL.md",
                "setup.md",
                "Japanese",
                "English",
            ),
            "extraction",
            worker="extraction-1",
        )
        self.assertIn("Compact (< 100k) context", brief_text)
        seq_setup = load_project_setup(
            "rpgmaker",
            thorough=True,
            sequential=True,
            on_screen="Confirm widths on screen.",
        )
        self.assertIn("sequentially, one after another", seq_setup)
        self.assertNotIn("cannot run concurrently, report the\n   blocker", seq_setup)

    def test_extract_section_and_engine_reference_index(self):
        """Catches heading-fence bugs or short-token engine mismatches."""
        sample = (
            "# Doc\n\n"
            "## Target\n"
            "Body line.\n"
            "```markdown\n"
            "## Fake heading inside fence\n"
            "```\n"
            "### Sub\n"
            "Sub body.\n"
            "## Next\n"
            "Other.\n"
        )
        extracted = len_steps.extract_section(sample, "Target")
        self.assertIsNotNone(extracted)
        assert extracted is not None
        self.assertIn("### Sub", extracted)
        self.assertIn("Sub body.", extracted)
        self.assertNotIn("## Next", extracted)
        self.assertIsNone(len_steps.extract_section(sample, "Missing"))
        self.assertIsNone(
            len_steps.extract_section(sample, "Fake heading inside fence")
        )

        self.assertEqual(
            len_steps.engine_reference_path("rpgmaker_mv"),
            "references/engine-rpgmaker.md",
        )
        self.assertEqual(
            len_steps.engine_reference_path("Unity IL2CPP"),
            "references/engine-unity-il2cpp.md",
        )
        self.assertEqual(
            len_steps.engine_reference_path("Unity Mono"),
            "references/engine-unity-mono.md",
        )
        self.assertEqual(
            len_steps.engine_reference_path("Wolf RPG"),
            "references/engine-wolf.md",
        )
        self.assertEqual(
            len_steps.engine_reference_path("TyranoScript"),
            "references/engine-tyranoscript.md",
        )
        self.assertEqual(
            len_steps.engine_reference_path("Ren'Py"),
            "references/engine-renpy.md",
        )
        self.assertEqual(
            len_steps.engine_reference_path("Godot"),
            "references/engine-godot.md",
        )
        self.assertEqual(
            len_steps.engine_reference_path("RPG Maker 2003"),
            "references/engine-rpgmaker.md",
        )
        self.assertEqual(
            len_steps.engine_reference_path("AliceSoft System 4"),
            "references/engine-alicesoft.md",
        )
        self.assertEqual(
            len_steps.engine_reference_path("Artemis"),
            "references/engine-artemis.md",
        )
        self.assertEqual(
            len_steps.engine_reference_path("NScripter"),
            "references/engine-nscripter.md",
        )
        self.assertIsNone(len_steps.engine_reference_path("custom_kagami_engine"))
        self.assertIsNone(len_steps.engine_reference_path("unknown"))

    def test_inline_reading_embeds_sections_and_engine_index(self):
        """Catches briefs missing inlined sections or falling back unexpectedly."""
        for phase in len_steps.BRIEFED:
            for update in (None, "1.1"):
                inlined = len_steps.inline_reading(
                    str(BUNDLED_SKILL / "SKILL.md"),
                    phase,
                    update,
                    engine="rpgmaker_mv",
                )
                self.assertIn("included below", inlined, f"{phase} ({update})")
                for rel_file, headings in len_steps.reading(phase, update):
                    for heading in headings:
                        self.assertIn(
                            f"--- {rel_file} :: {heading} ---",
                            inlined,
                            f"{phase}: {rel_file} :: {heading}",
                        )
        extraction = len_steps.inline_reading(
            str(BUNDLED_SKILL / "SKILL.md"), "extraction", engine="rpgmaker_mv"
        )
        self.assertIn(
            "Engine reference index (references/engine-rpgmaker.md)", extraction
        )
        self.assertRegex(extraction, r"\(L\d+-L\d+\)")
        full_ref = (BUNDLED_SKILL / "references/engine-rpgmaker.md").read_text(
            encoding="utf-8"
        )
        self.assertLess(len(extraction), len(full_ref) // 2)
        fallback = len_steps.inline_reading("SKILL.md", "extraction")
        self.assertEqual(fallback, len_steps.reading_text("extraction"))

    def test_finish_check_preserves_holder_on_refusal_and_runs_after_release_guard(
        self,
    ):
        """Catches a refused exit gate releasing the worker or bypassing a release."""
        name = self.move()["start"][0]["worker"]
        self.take("preparation", name)
        called = 0

        def fail():
            nonlocal called
            called += 1
            raise ValueError("missing step")

        with self.assertRaisesRegex(ValueError, "missing step"):
            phases.finish(
                self.workspace,
                "game",
                "preparation",
                OPTIONS,
                worker=name,
                check=fail,
            )
        # Worker still holds the phase and can finish once the invariant passes.
        self.assertEqual(called, 1)
        self.assertEqual(self.move()["holder"], name)
        phases.finish(
            self.workspace,
            "game",
            "preparation",
            OPTIONS,
            worker=name,
            check=lambda: None,
        )
        # --blocked and --stopped skip the exit check.
        name2 = self.move()["start"][0]["worker"]
        self.take("investigation", name2)
        phases.finish(
            self.workspace,
            "game",
            "investigation",
            OPTIONS,
            worker=name2,
            blocked="Need user choice",
            check=fail,
        )
        self.assertEqual(called, 1)
        # A released worker still gets "You were released" before check runs.
        self.take("extraction", "extraction-1")
        phases.release(self.workspace, "game", "extraction")
        with self.assertRaisesRegex(ValueError, "You were released"):
            phases.finish(
                self.workspace,
                "game",
                "extraction",
                OPTIONS,
                worker="extraction-1",
                check=fail,
            )
        self.assertEqual(called, 1)


class PhaseExitGates(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace

        from dazedtl.storage import write_json
        from dazedtl.translation.service import Translation

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.workspace = self.root / "workspace"
        self.game = self.root / "game"
        self.game.mkdir(parents=True)
        self.project_id = "game-1"
        self.options = {
            **OPTIONS,
            "include_images": False,
            "images_extract_only": False,
        }
        self.git_configured = False
        self.setup_issue = None
        self.progress_value = {"phases": {"qa": "pending"}, "warnings": []}
        self.runtime_paths_value = []
        self.service = Translation.__new__(Translation)
        self.service.workspace = self.workspace
        self.service.image_units = None
        self.service.review_state = None
        self.service.qa_unfinished = None
        self.service.engine = SimpleNamespace(
            git_status=lambda _root, _opts: {"configured": self.git_configured},
            setup_mismatch=lambda _root, _opts: self.setup_issue,
            progress=lambda _root, _opts, verify=False: self.progress_value,
            runtime_paths=lambda doc: self.runtime_paths_value,
        )
        self.project_obj = SimpleNamespace(
            root=self.game,
            read=lambda: {"options": self.options},
        )
        self.service.project = lambda pid: ({}, self.project_obj)
        self.write_json = write_json
        self.lifecycle_path = (
            self.workspace / "translation/projects" / self.project_id / "lifecycle.json"
        )

    def _set_lifecycle(self, data):
        self.write_json(self.lifecycle_path, {"version": 1, **data})

    def test_preparation_gate_requires_engine_originals_git_and_setup(self):
        from dazedtl.translation import originals

        phases.take(
            self.workspace,
            self.project_id,
            "preparation",
            self.options,
            worker="preparation-1",
        )
        with self.assertRaisesRegex(ValueError, "identify"):
            self.service.phase_finish(
                self.project_id, "preparation", worker="preparation-1"
            )
        self.write_json(
            self.workspace / "translation/projects" / self.project_id / "engine.json",
            {"engine": "rpgmaker_mv"},
        )
        with (
            patch.object(originals, "available", return_value=False),
            self.assertRaisesRegex(ValueError, "record_original"),
        ):
            self.service.phase_finish(
                self.project_id, "preparation", worker="preparation-1"
            )
        with patch.object(originals, "available", return_value=True):
            with self.assertRaisesRegex(ValueError, "git_setup"):
                self.service.phase_finish(
                    self.project_id, "preparation", worker="preparation-1"
                )
            self._set_lifecycle({"runtime_manifest": "manifest.json"})
            self.git_configured = True
            self.setup_issue = ("Install GameUpdate first.", "Setup mismatch.")
            with self.assertRaisesRegex(ValueError, "Install GameUpdate first"):
                self.service.phase_finish(
                    self.project_id, "preparation", worker="preparation-1"
                )
            self.setup_issue = None
            result = self.service.phase_finish(
                self.project_id, "preparation", worker="preparation-1"
            )
            self.assertEqual(result["phase"], "preparation")

    def test_extraction_gate_checks_inventory_and_current_run(self):
        phases.take(
            self.workspace,
            self.project_id,
            "extraction",
            self.options,
            worker="extraction-1",
        )
        with (
            patch.object(
                self.service,
                "require_inventory",
                side_effect=__import__(
                    "dazedtl.translation.assistant_release",
                    fromlist=["PackageRefusal"],
                ).PackageRefusal("Run organize --complete.", "User msg"),
            ),
            self.assertRaisesRegex(ValueError, "organize --complete"),
        ):
            self.service.phase_finish(
                self.project_id, "extraction", worker="extraction-1"
            )
        with (
            patch.object(self.service, "require_inventory", return_value=None),
            patch.object(self.service, "_counts_nothing", return_value=False),
            patch.object(
                self.service, "translation_facts", return_value={"state": "missing"}
            ),
            self.assertRaisesRegex(ValueError, "Organize a current translation run"),
        ):
            self.service.phase_finish(
                self.project_id, "extraction", worker="extraction-1"
            )
        with (
            patch.object(self.service, "require_inventory", return_value=None),
            patch.object(self.service, "_counts_nothing", return_value=True),
        ):
            result = self.service.phase_finish(
                self.project_id, "extraction", worker="extraction-1"
            )
            self.assertEqual(result["phase"], "extraction")

    def test_images_gate_checks_unapplied_images_unless_extract_only(self):
        self.options["include_images"] = True
        phases.take(
            self.workspace,
            self.project_id,
            "images",
            self.options,
            worker="images-1",
        )
        with (
            patch.object(self.service, "_images_left", return_value=["img/a.png"]),
            self.assertRaisesRegex(ValueError, "images --apply"),
        ):
            self.service.phase_finish(self.project_id, "images", worker="images-1")
        self.options["images_extract_only"] = True
        with patch.object(self.service, "_images_left", return_value=["img/a.png"]):
            result = self.service.phase_finish(
                self.project_id, "images", worker="images-1"
            )
            self.assertEqual(result["phase"], "images")

    def test_injection_gate_checks_results_export_and_manifest_coverage(self):
        phases.take(
            self.workspace,
            self.project_id,
            "injection",
            self.options,
            worker="injection-1",
        )
        with (
            patch.object(self.service, "_counts_nothing", return_value=False),
            patch.object(
                self.service,
                "translation_facts",
                return_value={"state": "done", "run": "run-1"},
            ),
        ):
            with self.assertRaisesRegex(ValueError, "results --run run-1"):
                self.service.phase_finish(
                    self.project_id, "injection", worker="injection-1"
                )
            self.write_json(
                self.game / ".dazedtl/len-method/work/results/run-1.json",
                {"run_id": "run-1", "translations": {}},
            )
            self._set_lifecycle({"runtime_manifest": "manifest.json"})
            self.write_json(self.game / "manifest.json", {"files": []})
            with (
                patch.object(
                    self.service, "_left_out", return_value=["data/Map001.json"]
                ),
                self.assertRaisesRegex(ValueError, "runtime manifest"),
            ):
                self.service.phase_finish(
                    self.project_id, "injection", worker="injection-1"
                )
            with patch.object(self.service, "_left_out", return_value=[]):
                result = self.service.phase_finish(
                    self.project_id, "injection", worker="injection-1"
                )
                self.assertEqual(result["phase"], "injection")

    def test_checks_gate_allows_early_handoffs_and_requires_settled_qa_at_end(self):
        from dazedtl.translation import delivery

        phases.take(
            self.workspace,
            self.project_id,
            "checks",
            self.options,
            worker="checks-1",
        )
        with (
            patch.object(self.service, "_visual_qa_settled", return_value=False),
            self.assertRaisesRegex(ValueError, "visual-qa status"),
        ):
            self.service.phase_finish(self.project_id, "checks", worker="checks-1")

        # Early handoff when untranslated text triggered a new run.
        with (
            patch.object(self.service, "_visual_qa_settled", return_value=None),
            patch.object(
                self.service, "translation_facts", return_value={"state": "working"}
            ),
        ):
            result = self.service.phase_finish(
                self.project_id, "checks", worker="checks-1"
            )
            self.assertEqual(result["phase"], "checks")

        # Early handoff when Text QA review waits for orchestrator.
        phases.take(
            self.workspace,
            self.project_id,
            "checks",
            self.options,
            worker="checks-2",
        )
        self.service.review_state = lambda _pid: {"step": "prepare"}
        with (
            patch.object(self.service, "_visual_qa_settled", return_value=True),
            patch.object(
                self.service, "translation_facts", return_value={"state": "done"}
            ),
        ):
            result = self.service.phase_finish(
                self.project_id, "checks", worker="checks-2"
            )
            self.assertEqual(result["phase"], "checks")

        # Final checks exit enforces qa_unfinished, QA progress, and delivery.
        phases.take(
            self.workspace,
            self.project_id,
            "checks",
            self.options,
            worker="checks-3",
        )
        self.service.review_state = lambda _pid: {"step": "done"}
        self.service.qa_unfinished = lambda _pid: "QA findings still open."
        with (
            patch.object(self.service, "_visual_qa_settled", return_value=True),
            patch.object(
                self.service, "translation_facts", return_value={"state": "done"}
            ),
        ):
            with self.assertRaisesRegex(ValueError, "QA findings still open"):
                self.service.phase_finish(self.project_id, "checks", worker="checks-3")
            self.service.qa_unfinished = None
            with self.assertRaisesRegex(ValueError, "Complete QA"):
                self.service.phase_finish(self.project_id, "checks", worker="checks-3")
            self.progress_value = {"phases": {"qa": "complete"}, "warnings": []}
            self._set_lifecycle({"runtime_manifest": "manifest.json"})
            with patch.object(delivery, "require_patch", return_value=None):
                result = self.service.phase_finish(
                    self.project_id, "checks", worker="checks-3"
                )
                self.assertEqual(result["phase"], "checks")

    def test_patch_gate_requires_current_delivery(self):
        from dazedtl.translation import release

        phases.take(
            self.workspace,
            self.project_id,
            "patch",
            self.options,
            worker="patch-1",
        )
        with self.assertRaisesRegex(ValueError, "operation package"):
            self.service.phase_finish(self.project_id, "patch", worker="patch-1")
        self._set_lifecycle({"delivery": {"path": "out.zip"}})
        with (
            patch.object(release, "current", return_value=False),
            self.assertRaisesRegex(ValueError, "operation package"),
        ):
            self.service.phase_finish(self.project_id, "patch", worker="patch-1")
        with patch.object(release, "current", return_value=True):
            result = self.service.phase_finish(
                self.project_id, "patch", worker="patch-1"
            )
            self.assertEqual(result["phase"], "patch")


if __name__ == "__main__":
    unittest.main()
