# What is known about the servers of one target, for Bifrost, who asks before every request and tells what came of it. Every process that uses the
# same folder knows the same. Who a server is, is given as its addresses, or as its name when it has none: what is known about any of them counts.
from Modgud.ModgudConfig import ModgudConfig
from Modgud.ModgudLearning import Known, caught_up, held_back, refused
from Modgud.ModgudMemory import InThisRun, Memory
from Modgud.ModgudRest import Rest
from collections.abc import Callable, Iterable
import pathlib
import time

AT_THE_LIMIT = 1.1      # times the time between two turns: closer together than this, and it was the limit that kept them apart


class Knowledge:
    """folder: the target's limits. None: there is no target, so what is learned lasts as long as the run."""

    def __init__(self, folder: pathlib.Path | None, config: ModgudConfig, clock: Callable[[], float] = time.time):
        self.config, self.clock = config, clock
        self.memory = Memory(folder) if folder is not None else InThisRun()
        self._rest = Rest(folder, config.max_rest_hours * 3600, clock)
        self._last: dict[str, tuple[float, int]] = {}       # server -> when it got its last request, and how many in a row had to wait for its limit

    # --- before a request ---

    def rest_left(self, who: Iterable[str]) -> float:
        """How many seconds until it may be asked again; 0: now."""
        return self._rest.left(who)

    def pace(self, who: Iterable[str]) -> tuple[str, float | None]:
        """Under which name everybody shares this server's turns, and how many requests per second it gets at most; None: it never refused us
        because of our speed."""
        who = sorted(who)
        known = self.memory.read(who)
        if known is None or known.rate is None:
            return who[0], None
        if caught_up(known, self.clock(), self.config) is not known:
            with self.memory.alone():       # a day is over. Another process may have counted it already, so look once more
                known = self.memory.read(who) or known
                later = caught_up(known, self.clock(), self.config)
                if later is not known:
                    self.memory.write(later)
                known = later
        return known.addresses[0], known.rate

    # --- and after it ---

    def sent(self, who: Iterable[str]) -> None:
        """It gets a request now."""
        who, now = sorted(who), self.clock()
        with self.memory.alone():
            self.memory.add(who[0], now)
            known = self.memory.read(who)
            if known is None or known.rate is None:
                return
            before, row = self._last.get(who[0], (0.0, 0))
            row = row + 1 if now - before <= AT_THE_LIMIT / known.rate else 0
            self._last[who[0]] = now, row
            if row >= self.config.least_requests and (busy := held_back(known, now)) is not known:
                self.memory.write(busy)

    def refused(self, who: Iterable[str], asked_at: float, seconds: float | None, name: str = "") -> float | None:
        """It said "too many requests" to what was sent at asked_at; seconds: for how long it wants to be left alone, when it said so. Gives the limit
        that is new since then, or None when nothing was learned."""
        who, now = tuple(sorted(who)), self.clock()
        if seconds:
            self._rest.rest({*who, name}, seconds)
        with self.memory.alone():
            before = self.memory.read(who) or Known(who)
            before = Known(**vars(before) | {"addresses": tuple(sorted({*before.addresses, *who}))})
            after = refused(before, self.memory.count(before.addresses, now), asked_at, now, self.config, name)
            if after is not before:
                self.memory.write(after)
        return after.rate if after.refusals > before.refusals else None

    # --- for her command ---

    def servers(self) -> list[Known]:
        """Every server that refused us, as it stands today."""
        return [caught_up(known, self.clock(), self.config) for known in self.memory.every()]

    def resting(self) -> dict[str, float]:
        """Address or name -> how many seconds it still wants to be left alone."""
        return self._rest.every()

    def forget(self, known: Known) -> None:
        """Its limit only. A rest it asked for goes on."""
        with self.memory.alone():
            self.memory.forget(known)
