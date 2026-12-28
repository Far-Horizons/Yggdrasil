# A program's limit, shared by every process on this machine (decision BF10): a small file per target and kind of traffic
# that holds the next free moment. A process that wants to send locks it, takes that moment, writes down the one after it,
# and lets go. Two runs side by side then share one limit instead of each having their own.
#
# The lock is the operating system's (flock): when a process dies, it's gone too. The moments are in ordinary time of day,
# which all processes agree on, also after a restart.
#
# A request can fall under several limits: everything together, its website, a part of that website, and the module's own rate (decision PA6 in
# commonPathScope). Turns lets it go at a moment when all of them have room, and takes its turn in all of them at once. Until then it takes
# none: a busy website would otherwise use up turns that the others could have had.
from Bifrost.BifrostRate import FixedRate
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import asyncio
import fcntl
import math
import os
import pathlib
import time

AHEAD = 0.1             # seconds of turns one process takes in advance, so the time between two turns isn't lost to waking up
AFTER_YOU = 0.02        # seconds: who had the last turn tries this much later than the others, or luck decides who gets how many
MOST_PROCESSES = 100    # a moment further away than this many processes could have claimed wasn't claimed: the clock was changed


class SharedLimit:
    """At most `rate` turns per second, together with every other process that uses the same file. wait() is for a request that falls under
    this limit alone (Huginn's lookups: hundreds per second); otherwise Turns uses it. keep_open: off for the limits of single websites, since a
    process can't have thousands of files open."""

    def __init__(self, path: pathlib.Path, rate: float, clock=time.time, sleep=asyncio.sleep, keep_open: bool = True):
        self.path, self.interval, self.clock, self.sleep = path, 1 / rate, clock, sleep
        # turns taken but not used yet: few, so that a run that stops doesn't leave the others waiting for its turns
        turns_ahead = max(1, math.floor(rate * AHEAD))
        self.furthest = MOST_PROCESSES * turns_ahead * self.interval
        self.turns_ahead = turns_ahead
        self._ahead: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None
        self.keep_open = keep_open
        self._claimed: str | None = None        # what this process wrote down last
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file: int | None = self._open() if keep_open else None

    def _open(self) -> int:
        return os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)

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
        self.lock()
        try:
            now = self.clock()
            start = max(now, self.next_free(now))
            self.claim(start)
            return start
        finally:
            self.unlock()

    # --- one turn, in steps: only between lock and unlock ---

    def lock(self) -> None:
        if self._file is None:
            self._file = self._open()
        fcntl.flock(self._file, fcntl.LOCK_EX)

    def unlock(self) -> None:
        fcntl.flock(self._file, fcntl.LOCK_UN)
        if not self.keep_open:
            self.close()

    def next_free(self, now: float) -> float:
        try:
            moment = float(os.pread(self._file, 64, 0))
        except ValueError:
            return now          # a new file, or one that isn't ours
        return moment if moment - now <= self.furthest else now     # also False for nan

    def claim(self, start: float) -> None:
        self._claimed = f"{start + self.interval:.6f}\n"
        text = self._claimed.encode()
        os.pwrite(self._file, text, 0)
        os.ftruncate(self._file, len(text))

    def had_the_last(self) -> bool:
        return self._claimed is not None and os.pread(self._file, 64, 0) == self._claimed.encode()

    def close(self) -> None:
        if self._file is not None:
            os.close(self._file)
            self._file = None


Limit = SharedLimit | FixedRate


@dataclass(eq=False)
class Waiting:
    limits: Sequence[Limit]
    start: asyncio.Future       # when it may leave


def take(limits: Sequence[Limit], now: float) -> tuple[float, Limit | None]:
    """Takes a turn in all of these limits: (when it starts, None). Or in none of them: (when to try again, the limit it waits for).
    limits: the widest first."""
    # every process locks them in the same order, so two can't wait for each other
    shared = sorted((one for one in limits if isinstance(one, SharedLimit)), key=lambda one: str(one.path))
    locked = []
    try:
        for one in shared:
            one.lock()
            locked.append(one)
        free = {one: max(now, one.next_free(now)) for one in limits}
        holds = max(limits, key=free.get)       # of two with the same moment the first, so the widest
        start = free[holds]
        # a turn a moment from now is taken in advance, so that the time between two turns isn't lost to waking up. Only when it's the
        # widest limit that says so: a turn for one website would leave a gap in what all the others could have used
        early = AHEAD if holds is limits[0] else 0.0
        if early and isinstance(holds, SharedLimit) and holds.had_the_last():
            early -= AFTER_YOU
        if start - early > now:
            return start - early, holds     # as early as another process could take it: later, and that one would always be first
        for one in limits:
            one.claim(start)
        return start, None
    finally:
        for one in locked:
            one.unlock()


class Turns:
    """The requests of a run that wait for their limits. Who came first goes first, but a request that has to wait for its own website lets
    the ones for other websites pass."""

    def __init__(self, clock: Callable[[], float] = time.time, sleep=asyncio.sleep):
        self.clock, self.sleep = clock, sleep
        self._waiting: list[Waiting] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._later: asyncio.Task | None = None         # tries again when the first limit has room
        self._later_at = 0.0

    async def wait(self, limits: Sequence[Limit]) -> None:
        """limits: the widest first."""
        if not limits:
            return
        loop = asyncio.get_running_loop()
        if self._loop is not loop:          # a run can have several event loops, one per phase (common.stopping)
            self._loop, self._waiting, self._later = loop, [], None
        mine = Waiting(limits, loop.create_future())
        self._waiting.append(mine)
        try:
            self._let_go()
            start = await mine.start
        finally:
            if mine in self._waiting:
                self._waiting.remove(mine)
        left = start - self.clock()
        if left > 0:
            await self.sleep(left)

    def _let_go(self) -> None:
        # everybody who can leave now does
        now, full, again = self.clock(), set(), None
        for one in list(self._waiting):
            if one.start.done() or not full.isdisjoint(one.limits):
                continue            # somebody who came earlier waits for the same limit
            moment, holds = take(one.limits, now)
            if holds is None:
                one.start.set_result(moment)
                self._waiting.remove(one)
            else:
                full.add(holds)
                again = moment if again is None else min(again, moment)
        if again is None or self._later is not None and not self._later.done() and self._later_at <= again:
            return
        if self._later is not None:
            self._later.cancel()
        self._later, self._later_at = asyncio.get_running_loop().create_task(self._try_again(again - now)), again

    async def _try_again(self, seconds: float) -> None:
        await self.sleep(seconds)
        self._later = None
        try:
            self._let_go()
        except Exception as error:      # the disk is full, say: whoever waits has to hear it, or would wait forever
            for one in self._waiting:
                if not one.start.done():
                    one.start.set_exception(error)
