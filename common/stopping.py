# Stopping a run cleanly from outside, for a module whose work is a few asyncio phases after each other (Charon).
# (Huginn's resolver has its own, inside its one event loop: RunStop.)
import asyncio
import signal
import threading

CHECK_EVERY = 0.1       # seconds between looks at the switch while a phase runs


class StopSwitch:
    """Whether the run was asked to stop. Can be set from a signal handler or another thread."""

    def __init__(self):
        self._asked = threading.Event()

    def ask(self) -> None:
        self._asked.set()

    @property
    def asked(self) -> bool:
        return self._asked.is_set()

    def catch_signals(self):
        # Ctrl-C and kill ask for a stop instead of ending the process. Returns a function that puts the previous handlers back
        try:
            previous = {sig: signal.signal(sig, lambda *_: self.ask()) for sig in (signal.SIGINT, signal.SIGTERM)}
        except ValueError:          # not in the main thread: signals do there what they always do
            return lambda: None
        return lambda: [signal.signal(sig, old) for sig, old in previous.items()]

    def run(self, work, heartbeat=lambda: None) -> None:
        # asyncio.run(work), cut off when a stop is asked for. heartbeat() is called while it runs.
        # A phase that is cut off leaves behind what it had finished; the caller sorts out what that is
        async def supervised() -> None:
            task = asyncio.ensure_future(work)
            while not task.done():
                await asyncio.wait({task}, timeout=CHECK_EVERY)
                heartbeat()
                if self.asked and not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    return
            task.result()           # an error in the work is an error here
        if self.asked:
            work.close()            # never started: closed, so Python doesn't warn about it
            return
        asyncio.run(supervised())
