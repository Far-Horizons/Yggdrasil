# Which names are on the same server, and how careful to be with each one (Muninn's decision HP8). Names that share an address count
# as one server: on Canterbury up to 8 names do, and asking them all at once would be 8 times the load on one machine.
# For every module that sends HTTP to a target; it sends nothing itself. What another module was told by the same server counts too (BifrostPauses).
from Bifrost.BifrostPauses import Pauses
from collections.abc import Callable
import asyncio
import time


class Server:
    """At most `at_once` requests at the same time, and a pause when it says "too many requests" (429)."""

    def __init__(self, at_once: int, pause: float, max_pauses: int, clock: Callable[[], float] = time.monotonic, sleep=asyncio.sleep):
        self.slots = asyncio.Semaphore(at_once)
        self.pause, self.max_pauses, self.clock, self.sleep = pause, max_pauses, clock, sleep
        self.pauses = 0
        self.open_from = 0.0            # when it may be asked again
        self.gave_up = False            # it kept saying no to us
        self.told_others: Callable[[], float] = lambda: 0.0     # how many seconds it still wants to be left alone, whoever it said that to

    @property
    def given_up(self) -> bool:
        """It isn't asked any more, and its other names are skipped: it keeps saying no, or it wants to be left alone for longer than we wait."""
        return self.gave_up or self.told_others() > self.pause * self.max_pauses

    @property
    def paused(self) -> bool:
        return self.given_up or self._left() > 0

    def _left(self) -> float:
        return max(self.open_from - self.clock(), self.told_others())

    async def wait(self) -> None:
        while not self.given_up and (left := self._left()) > 0:
            await self.sleep(left)

    def pushed_back(self, asked_at: float, retry_after: float | None) -> None:
        # a 429 to a request that was sent at asked_at. Several can come at the same time: one pause for all of them
        if self.gave_up or asked_at < self.open_from:
            return
        self.pauses += 1
        wait = max(self.pause, retry_after or 0)
        # asking for more than all the pauses together is a "no" for this run
        if self.pauses > self.max_pauses or wait > self.pause * self.max_pauses:
            self.gave_up = True
        else:
            self.open_from = self.clock() + wait


def retry_after(page) -> float | None:
    # how many seconds a "too many requests" asks us to wait. Only a number is understood, not a date
    after = page.headers.get("retry-after", "")
    return float(after) if after.isdecimal() else None


class Servers:
    """The server of every name. addresses: name -> its addresses. A name that isn't in there (a redirect to it) is a server of its own.
    pauses: what servers said to other modules, from the run's gate."""

    def __init__(self, addresses: dict[str, tuple[str, ...]], make: Callable[[], Server], pauses: Pauses | None = None):
        self.make, self.pauses = make, pauses if pauses is not None else Pauses(None, 0)
        self.of_name: dict[str, Server] = {}
        group: dict[str, set[str]] = {}         # name or address -> everything on the same server
        for name, its in addresses.items():
            together = {name}.union(its, *(group[one] for one in (name, *its) if one in group))
            for one in together:
                group[one] = together
        servers: dict[int, Server] = {}
        for name in addresses:
            self.of_name[name] = servers.setdefault(id(group[name]), make())
        known: dict[int, set[str]] = {}         # server -> its addresses; a name without one stands for itself
        for name, its in addresses.items():
            known.setdefault(id(self.of_name[name]), set()).update(its or (name,))
        for server in servers.values():
            self._listen(server, known[id(server)])
        self.count = len(servers)

    def of(self, name: str) -> Server:
        if name not in self.of_name:
            self.of_name[name] = self.make()
            self._listen(self.of_name[name], {name})
        return self.of_name[name]

    def _listen(self, server: Server, who: set[str]) -> None:
        server.told_others = lambda: self.pauses.left(who)
