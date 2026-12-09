"""Keeps the computer awake while DazedTL is running work.

A Live translation, an estimate, a restore or a patch build takes long enough
to outlast the computer's idle timeout, and a sleeping computer stops the
workers doing it: their provider connections drop, and a run's next check
waits for the computer to wake. So while one of them is at work, the keeper
asks the system not to sleep on its own, and lets it once the work ends.

Waiting on a provider's Batch is not work: the Batch goes on at the provider,
and the monitor's next check collects its results (Application.at_work).

The keeper asks `at_work()` every few seconds, and the platform layer says how
each desktop is asked (system.keep_awake). A question that fails keeps the
answer the last one gave: a read that broke says nothing about the work.
"""

import threading

from dazedtl import system


class KeepAwake:
    def __init__(self, at_work, interval=5.0, failure=None):
        """`at_work()` answers whether the app is running work now, and
        `failure(error, "keep_awake")` records the first question that
        raised."""
        self.at_work = at_work
        self.interval = interval
        self.failure = failure or (lambda *_args: None)
        self.stopping = threading.Event()
        self.thread = None
        self.held = False
        self._reported = False
        # Holds a question's answer and closing apart, so a late answer can
        # never hold the computer after close let it go.
        self._change = threading.Lock()

    def start(self):
        """Asks `at_work()` from a thread of its own, off the request loop."""
        if self.thread is None:
            self.thread = threading.Thread(
                target=self._run, name="keep-awake", daemon=True
            )
            self.thread.start()

    def _run(self):
        try:
            while not self.stopping.is_set():
                self.check()
                self.stopping.wait(self.interval)
        finally:
            # Windows counts the request on this thread, so the hold it may
            # still carry is released here, never on the closing thread.
            self._release()

    def check(self):
        """Holds or releases the computer as `at_work()` now answers. The
        keeper's thread asks this, and a test asks it directly."""
        if self.stopping.is_set():
            working = False
        else:
            try:
                working = bool(self.at_work())
            except Exception as error:  # noqa: BLE001
                if not self._reported:
                    self._reported = True
                    self.failure(error, "keep_awake")
                return
        with self._change:
            if self.stopping.is_set():
                working = False
            changed = working != self.held
            self.held = working
        if changed:
            system.keep_awake(working)

    def _release(self):
        with self._change:
            held, self.held = self.held, False
        if held:
            system.keep_awake(False)

    def close(self):
        """Ends the thread, which releases the hold where it set it. A
        question still waiting for its answer releases it when it returns,
        and a thread that outlives the process leaves nothing holding the
        computer (system.keep_awake)."""
        self.stopping.set()
        if self.thread is not None:
            self.thread.join(timeout=self.interval)
            self.thread = None
