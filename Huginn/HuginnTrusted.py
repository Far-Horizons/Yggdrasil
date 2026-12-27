# The few trusted resolvers: for the wildcard probes, for what a pool resolver couldn't answer, and to confirm what the pool says. No
# canaries, never dropped; each has its own pacer, because each can have its own limit (9.9.9.9 drops our queries past roughly
# 20-30/s, while 1.1.1.1 and 8.8.8.8 carry 50/s), and a lookup goes to whichever can go soonest. They check each other: one
# that fails what another one can answer is at fault, and after a few of those in a row it is set aside for a while.
from Huginn.HuginnEngine import EngineResult
from Huginn.HuginnPacer import Pacer
from Huginn.HuginnResolverPool import ResolverPool, ResolverState, failure_kind
from dataclasses import dataclass
import asyncio
import time

TRUSTED_MIN_RATE = 1        # the slowest a trusted resolver's pacer goes; one that stops answering then gets almost nothing. A run passes HuginnConfig's trusted_min_rate
FAULTS_IN_A_ROW = 5         # faults, with no answer between, that set a trusted resolver aside. A run passes trusted_faults_in_a_row
BENCH_SECONDS = 60.0        # how long until it gets a question again. A run passes trusted_bench_seconds
SILENT_SECONDS = 2.0        # and those faults have to be spread over at least this long. A run passes resolver_timeout


@dataclass
class Standing:
    """How a trusted resolver is doing, compared with the others."""
    faults: int = 0                     # questions it failed and another trusted resolver answered
    faults_in_a_row: int = 0            # ... since its last answer
    failing_since: float = 0.0          # when the first of those was
    aside_until: float | None = None    # set aside: no questions before this time (the clock). None: it takes part
    trying: bool = False                # set aside, and its one question is out: only the answer to that one brings it back
    times_aside: int = 0


class TrustedResolvers(ResolverPool):
    """The trusted resolvers: taken as they are (no canaries, never dropped), counted like the pool (record, describe_each).
    Each has its own Pacer, from max_rate down to min_rate: it slows down on its own failures and speeds up again,
    like the run's pacer. A lookup goes to whichever can go soonest (take_turn), so one that has to go slowly doesn't hold
    the others back, and takes most of the work off it.
    Slowing down isn't enough for one that answers nothing at all: when few questions go out, even its lowest rate is a large
    share of them. So one that is at fault again and again is set aside, and gets a single question every bench_seconds until
    it answers one (decision HF4). All of them set aside: then nobody is, there is nobody better to ask."""

    def __init__(self, servers: list[str], max_rate: float, report=None, context=None, clock=time.monotonic, sleep=asyncio.sleep,
                 min_rate: float = TRUSTED_MIN_RATE, pacer_settings: dict | None = None,
                 faults_in_a_row: int = FAULTS_IN_A_ROW, bench_seconds: float = BENCH_SECONDS, silent_seconds: float = SILENT_SECONDS, event=None):
        # report(message): where the pacers' rate changes go, each prefixed with its resolver; context(): where the run is.
        # event(message): told when one is set aside, and when it is back.
        # pacer_settings: the pacer thresholds (window_size, slow_down_share, ...), the same as the run's pacer
        super().__init__(servers, max_rate, ask=None, clock=clock, sleep=sleep)
        self.active = list(self.states)
        self.passed = len(self.active)
        report = report if report is not None else (lambda message: None)
        self.event = event if event is not None else (lambda message: None)
        self.faults_in_a_row, self.bench_seconds, self.silent_seconds = faults_in_a_row, bench_seconds, silent_seconds
        self.standings = {server: Standing() for server in self.states}
        self.since = clock()      # when they were set up, for average_rate
        self.pacers = {server: Pacer(max_rate, min_rate, report=self._prefixed(report, server), context=context,
                                     clock=clock, sleep=sleep, **(pacer_settings or {}))
                       for server in self.states}

    @staticmethod
    def _prefixed(report, server: str):
        return lambda message: report(f"trusted {server}: {message}")

    # --- who gets a question ---

    def is_aside(self, server: str) -> bool:
        # its time being over doesn't bring it back, only an answer does: until then it gets one question at a time (take_turn)
        until = self.standings[server].aside_until
        return until is not None and self.clock() < until

    def second_opinions(self, server: str) -> list[str]:
        # who can be asked what this one failed to answer
        return [each for each in self.active if each != server and not self.is_aside(each)]

    async def take_turn(self, instead_of: str | None = None) -> tuple[str, int]:
        # the trusted resolver whose next free slot comes first (the first in list order on a tie), and its turn: waits for
        # it, and returns the server with what its pacer's wait_turn returned (hand that back to record). No await between
        # choosing and claiming the slot, so two lookups can't both count on the same free slot.
        # instead_of: this one failed the question. Then it goes to the one that has been failing least (another address of
        # the same company often fails along with it), and of those to the one that can go soonest
        if instead_of is not None:
            others = self.second_opinions(instead_of) or [each for each in self.active if each != instead_of]    # all set aside since it was asked
            server = min(others, key=lambda each: (self.standings[each].faults_in_a_row, self.pacers[each].next_start))
        else:
            taking_part = [each for each in self.active if not self.is_aside(each)]
            server = min(taking_part or self.active, key=lambda each: self.pacers[each].next_start)
        standing = self.standings[server]
        if standing.aside_until is not None:
            standing.aside_until = self.clock() + self.bench_seconds       # this is its one question; the next one after another wait
            standing.trying = True
        started_with = await self.pacers[server].wait_turn()
        return server, started_with

    def record(self, result: EngineResult, started_with: int | None = None, judge: bool = True) -> None:
        # counted like the pool's, and told to that resolver's pacer: an answer (NOERROR, NXDOMAIN) or not.
        # judge False: counted, but not part of its rate decisions (see Pacer.record)
        super().record(result)
        if failure_kind(result) is None and result.server in self.standings:
            self._answered(result.server)
        pacer = self.pacers.get(result.server)
        if pacer is not None and started_with is not None:
            pacer.record(failure_kind(result) is None, started_with, judge=judge)

    # --- who is at fault ---

    def at_fault(self, result: EngineResult, judge: bool = True) -> None:
        # another trusted resolver answered the question this one failed (result), so the failure was its own, not the target's.
        # Never dropped, as one of the pool would be: there are few of them, and a block passes.
        # Faults in a row can be a few milliseconds apart: one that gets more than it allows drops everything for the rest of the
        # second. Its pacer finds the rate it can carry, so only one that stays silent for silent_seconds is set aside
        # judge False: a retry of a name that failed before, so probably a broken corner of the zone: counted, nothing more
        standing = self.standings[result.server]
        now = self.clock()
        standing.faults += 1
        if not judge:
            return
        if not standing.faults_in_a_row:
            standing.failing_since = now
        standing.faults_in_a_row += 1
        silent = now - standing.failing_since >= self.silent_seconds
        if standing.faults_in_a_row >= self.faults_in_a_row and silent and standing.aside_until is None:
            standing.aside_until, standing.trying = now + self.bench_seconds, False
            standing.times_aside += 1
            self.event(f"trusted {result.server} set aside: it failed {standing.faults_in_a_row} questions in a row that another one answered. "
                       f"It gets one every {self.bench_seconds:g} s until it answers")

    def _answered(self, server: str) -> None:
        standing = self.standings[server]
        if standing.aside_until is not None and not standing.trying:
            return      # to a question from before it was set aside: on 8451.com one brought Google back after 8 milliseconds
        standing.faults_in_a_row = 0
        if standing.aside_until is not None:
            standing.aside_until = None
            self.event(f"trusted {server} answers again")

    def restart(self) -> None:
        # a new phase: every trusted resolver's pacer back to its full rate (decision K4). One that is set aside stays so: a new
        # phase says nothing about the resolver
        for pacer in self.pacers.values():
            pacer.restart()

    def average_rate(self, server: str) -> float:
        # lookups per second this resolver handled on average, since the trusted resolvers were set up (decision Q4: the
        # rate it "ended at" said little, the last phase restarts every pacer at the full rate)
        seconds = self.clock() - self.since
        return self.states[server].asked / seconds if seconds > 0 else 0.0

    def _describe_one(self, state: ResolverState) -> str:
        # e.g. "9.9.9.9: 3,987 lookups, 3% unanswered (120 no answer), average 12.3/s", and when another one had to answer for it:
        # ", 98 answered by another, set aside 2 times"
        standing = self.standings[state.server]
        faults = f", {standing.faults:,} answered by another" if standing.faults else ""
        aside = f", set aside {standing.times_aside:,} times" if standing.times_aside else ""
        return f"{super()._describe_one(state)}, average {self.average_rate(state.server):.3g}/s{faults}{aside}"
