"""Keeps the computer awake while DazedTL has work of its own.

A Live translation, an estimate, a restore or a patch build takes long enough
to outlast the computer's idle timeout, and a sleeping computer stops the
workers doing it: their provider connections drop, and a run's next check
waits for the computer to wake. So while one of them is at work, the keeper
asks the system not to sleep on its own, and lets it once the work ends.

Waiting on a provider's Batch is not work of its own. The Batch goes on at the
provider while the computer sleeps, and the monitor's next check collects its
results, so a run that only waits holds nothing.

The keeper asks `working()` every few seconds, and the platform layer says how
each desktop is asked (system.keep_awake). A question that fails keeps the
answer the last one gave: a read that broke says nothing about the work.
"""

import threading

from dazedtl import system


class KeepAwake:
    def __init__(self, working, interval=5.0, failure=None):
        """`working()` answers whether the app has work of its own now, and
        `failure(error, "keep_awake")` records the first question that
        raised."""
        self.working = working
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
        """Asks `working()` from a thread of its own, off the request loop."""
        if self.thread is None:
            self.thread = threading.Thread(
                target=self._run, name="keep-awake", daemon=True
            )
            self.thread.start()

    def _run(self):
        while not self.stopping.is_set():
            self.check()
            self.stopping.wait(self.interval)

    def check(self):
        """Holds or releases the computer as `working()` now answers. The
        keeper's thread asks this, and a test asks it directly."""
        if self.stopping.is_set():
            working = False
        else:
            try:
                working = bool(self.working())
            except Exception as error:  # noqa: BLE001
                if not self._reported:
                    self._reported = True
                    self.failure(error, "keep_awake")
                return
        with self._change:
            if self.stopping.is_set():
                working = False
            if working == self.held:
                return
            self.held = working
            system.keep_awake(working)

    def close(self):
        """Lets the computer sleep on its own again and ends the thread. A
        question still waiting for its answer releases it when it returns,
        which close waits `interval` seconds for."""
        self.stopping.set()
        with self._change:
            self.held = False
            system.keep_awake(False)
        if self.thread is not None:
            self.thread.join(timeout=self.interval)
            self.thread = None
