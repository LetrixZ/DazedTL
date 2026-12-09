"""The computer stays awake while the app has work of its own."""

import threading
import time
import unittest
from unittest.mock import patch

from dazedtl import system
from dazedtl.keep_awake import KeepAwake


class KeeperTests(unittest.TestCase):
    def test_work_holds_the_computer_until_its_last_end_releases_it(self):
        # Hours-long work must outlast the computer's idle timeout, and a
        # laptop must sleep again once it ends.
        answers = [False, True, True, False, False]
        holds = []
        keeper = KeepAwake(lambda: answers.pop(0), interval=0.01)
        with patch.object(system, "keep_awake", holds.append):
            for _ in range(len(answers)):
                keeper.check()
        self.assertEqual(holds, [True, False])

    def test_a_failed_question_keeps_the_answer_before_it(self):
        # A read that broke says nothing about the work; releasing then would
        # let the computer sleep in the middle of a run.
        state = {"working": True, "broken": False}
        holds, reported = [], []

        def answer():
            if state["broken"]:
                raise OSError("The workspace cannot be read.")
            return state["working"]

        keeper = KeepAwake(
            answer, interval=0.01, failure=lambda *args: reported.append(args)
        )
        with patch.object(system, "keep_awake", holds.append):
            keeper.check()
            state["broken"] = True
            keeper.check()
            keeper.check()
            state.update(broken=False, working=False)
            keeper.check()
        self.assertEqual(holds, [True, False])
        self.assertEqual(len(reported), 1)
        self.assertEqual(reported[0][0].args[0], "The workspace cannot be read.")
        self.assertEqual(reported[0][1], "keep_awake")

    def test_a_late_answer_cannot_hold_the_computer_after_close(self):
        # Closing the app releases the computer once, and a question still
        # being answered when it closed cannot hold it again.
        answer = threading.Event()

        def working():
            answer.wait(5)
            return True

        holds = []
        keeper = KeepAwake(working, interval=0.01)
        with patch.object(system, "keep_awake", holds.append):
            question = threading.Thread(target=keeper.check)
            question.start()
            keeper.close()
            answer.set()
            question.join(5)
        self.assertEqual(holds, [False])

    def test_its_thread_holds_while_work_runs_and_close_lets_go(self):
        # The keeper answers off the request loop, and closing the app leaves
        # nothing holding the computer.
        working = threading.Event()
        holds = []
        keeper = KeepAwake(working.is_set, interval=0.01)
        with patch.object(system, "keep_awake", holds.append):
            keeper.start()
            working.set()
            held(holds, [True])
            working.clear()
            held(holds, [True, False])
            working.set()
            held(holds, [True, False, True])
            keeper.close()
        self.assertEqual(holds, [True, False, True, False])


def held(holds, expected):
    """Waits until the keeper's thread has made the calls in expected."""
    deadline = time.monotonic() + 10
    while holds != expected:
        if time.monotonic() > deadline:
            raise AssertionError(f"Kept the computer as {holds!r}, not {expected!r}")
        time.sleep(0.01)
