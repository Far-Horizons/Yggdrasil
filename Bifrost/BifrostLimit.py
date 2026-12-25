# A program's limit, shared by every process on this machine (decision BF10): a small file per target and kind of traffic
# that holds the next free moment. A process that wants to send locks it, takes that moment, writes down the one after it,
# and lets go. Two runs side by side then share one limit instead of each having their own.
#
# The lock is the operating system's (flock): when a process dies, it's gone too. The moments are in ordinary time of day,
# which all processes agree on, also after a restart.
import asyncio
import fcntl
import math
import os
import pathlib
import time

AHEAD = 0.1             # seconds of turns one process takes in advance, so the time between two turns isn't lost to waking up
MOST_PROCESSES = 100    # a moment further away than this many processes could have claimed wasn't claimed: the clock was changed


class SharedLimit:
    """At most `rate` turns per second, together with every other process that uses the same file."""

    def __init__(self, path: pathlib.Path, rate: float, clock=time.time, sleep=asyncio.sleep):
        self.path, self.interval, self.clock, self.sleep = path, 1 / rate, clock, sleep
        # turns taken but not used yet: few, so that a run that stops doesn't leave the others waiting for its turns
        turns_ahead = max(1, math.floor(rate * AHEAD))
        self.furthest = MOST_PROCESSES * turns_ahead * self.interval
        self.turns_ahead = turns_ahead
        self._ahead: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)

    async def wait(self) -> None:
        # a run can have several event loops, one per phase (common.stopping), and a semaphore belongs to the one it first waited in
        loop = asyncio.get_running_loop()
        if self._ahead is None or self._ahead[0] is not loop:
            self._ahead = loop, asyncio.Semaphore(self.turns_ahead)
        async with self._ahead[1]:
            wait = self._take_turn() - self.clock()
            if wait > 0:
                await self.sleep(wait)

    def _take_turn(self) -> float:
        # the moment this turn starts. Not async on purpose: the lock is held for microseconds, never while waiting
        fcntl.flock(self._file, fcntl.LOCK_EX)
        try:
            now = self.clock()
            start = max(now, self._next_free(now))
            text = f"{start + self.interval:.6f}\n".encode()
            os.pwrite(self._file, text, 0)
            os.ftruncate(self._file, len(text))
            return start
        finally:
            fcntl.flock(self._file, fcntl.LOCK_UN)

    def _next_free(self, now: float) -> float:
        try:
            moment = float(os.pread(self._file, 64, 0))
        except ValueError:
            return now          # a new file, or one that isn't ours
        return moment if moment - now <= self.furthest else now     # also False for nan

    def close(self) -> None:
        os.close(self._file)
