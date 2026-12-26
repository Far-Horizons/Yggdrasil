# Which names are on the same server, and how careful to be with each one (Muninn's decision HP8). Names that share an address count
# as one server: on Canterbury up to 8 names do, and asking them all at once would be 8 times the load on one machine.
# For every module that sends HTTP to a target; it sends nothing itself.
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
        self.given_up = False           # it keeps saying no: its other names are skipped

    @property
    def paused(self) -> bool:
        return self.given_up or self.open_from > self.clock()

    async def wait(self) -> None:
        while (left := self.open_from - self.clock()) > 0:
            await self.sleep(left)

    def pushed_back(self, asked_at: float, retry_after: float | None) -> None:
        # a 429 to a request that was sent at asked_at. Several can come at the same time: one pause for all of them
        if self.given_up or asked_at < self.open_from:
            return
        self.pauses += 1
        wait = max(self.pause, retry_after or 0)
        # asking for more than all the pauses together is a "no" for this run
        if self.pauses > self.max_pauses or wait > self.pause * self.max_pauses:
            self.given_up = True
        else:
            self.open_from = self.clock() + wait


def retry_after(page) -> float | None:
    # how many seconds a "too many requests" asks us to wait. Only a number is understood, not a date
    after = page.headers.get("retry-after", "")
    return float(after) if after.isdecimal() else None


class Servers:
    """The server of every name. addresses: name -> its addresses. A name that isn't in there (a redirect to it) is a server of its own."""

    def __init__(self, addresses: dict[str, tuple[str, ...]], make: Callable[[], Server]):
        self.make = make
        self.of_name: dict[str, Server] = {}
        group: dict[str, set[str]] = {}         # name or address -> everything on the same server
        for name, its in addresses.items():
            together = {name}.union(its, *(group[one] for one in (name, *its) if one in group))
            for one in together:
                group[one] = together
        servers: dict[int, Server] = {}
        for name in addresses:
            self.of_name[name] = servers.setdefault(id(group[name]), make())
        self.count = len(servers)

    def of(self, name: str) -> Server:
        if name not in self.of_name:
            self.of_name[name] = self.make()
        return self.of_name[name]
