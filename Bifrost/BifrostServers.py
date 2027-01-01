# Waiting for a server: how many requests at the same time, and what to do when it says "too many requests" (Muninn's decision HP8). Which names are
# on the same server, and what it said to other modules, is Modgud's to know.
# For every module that sends HTTP to a target; it sends nothing itself.
from Bifrost.BifrostPage import Page
from Modgud.ModgudKnowledge import Knowledge
from Modgud.ModgudServers import together
from collections.abc import Callable
import asyncio
import time


class Server:
    """At most `at_once` requests at the same time, and a pause when it says "too many requests" (429): `pause` seconds, or what it asks for when
    that is longer. After max_pauses of them, or when it asks for more than `longest_wait` seconds, it is given up."""

    def __init__(self, at_once: int, pause: float, max_pauses: int, longest_wait: float, clock: Callable[[], float] = time.monotonic, sleep=asyncio.sleep):
        self.slots = asyncio.Semaphore(at_once)
        self.pause, self.max_pauses, self.longest_wait, self.clock, self.sleep = pause, max_pauses, longest_wait, clock, sleep
        self.pauses = 0
        self.open_from = 0.0            # when it may be asked again
        self.gave_up = False            # it kept saying no to us
        self.told_others: Callable[[], float] = lambda: 0.0     # how many seconds it still wants to be left alone, whoever it said that to

    @property
    def given_up(self) -> bool:
        """It isn't asked any more, and its other names are skipped: it keeps saying no, or it wants to be left alone for longer than we wait."""
        return self.gave_up or self.told_others() > self.longest_wait

    @property
    def paused(self) -> bool:
        return self.given_up or self.left > 0

    @property
    def left(self) -> float:
        """How many seconds until it may be asked again."""
        return max(0.0, self.open_from - self.clock(), self.told_others())

    async def wait(self) -> None:
        while not self.given_up and (left := self.left) > 0:
            await self.sleep(left)

    def heard(self, page: Page, asked_at: float) -> None:
        """What came of a request to it that was sent, or handed to Bifrost, at asked_at."""
        if page.status == 429:
            self.pushed_back(asked_at, retry_after(page))
        elif page.rest > self.longest_wait:
            self.gave_up = True
        elif page.rest:         # it never left: while it waited for its turn, the server said to somebody else that it wants rest. Not a "no" to us
            self.open_from = max(self.open_from, self.clock() + page.rest)

    def pushed_back(self, asked_at: float, retry_after: float | None) -> None:
        # a 429 to a request that was sent at asked_at. Several can come at the same time: one pause for all of them
        if self.gave_up or asked_at < self.open_from:
            return
        self.pauses += 1
        wait = max(self.pause, retry_after or 0)
        if self.pauses > self.max_pauses or wait > self.longest_wait:
            self.gave_up = True
        else:
            self.open_from = self.clock() + wait


def retry_after(page: Page) -> float | None:
    # how many seconds a "too many requests" asks us to wait. Only a number is understood, not a date
    after = page.headers.get("retry-after", "")
    return float(after) if after.isdecimal() else None


class Servers:
    """The server of every name. addresses: name -> its addresses. A name that isn't in there (a redirect to it) is a server of its own.
    knowledge: Modgud's, from the run's gate; without it only what this run hears itself counts."""

    def __init__(self, addresses: dict[str, tuple[str, ...]], make: Callable[[], Server], knowledge: Knowledge | None = None):
        self.make, self.knowledge = make, knowledge
        self.of_name: dict[str, Server] = {}
        servers: dict[frozenset[str], Server] = {}
        for name, who in together(addresses).items():
            if who not in servers:
                servers[who] = self._new(who)
            self.of_name[name] = servers[who]
        self.count = len(servers)

    def of(self, name: str) -> Server:
        if name not in self.of_name:
            self.of_name[name] = self._new(frozenset({name}))
        return self.of_name[name]

    def _new(self, who: frozenset[str]) -> Server:
        server = self.make()
        if self.knowledge is not None:
            server.told_others = lambda: self.knowledge.rest_left(who)
        return server
