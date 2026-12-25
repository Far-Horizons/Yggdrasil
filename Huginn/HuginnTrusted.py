# The few trusted resolvers: for the wildcard probes, for what a pool resolver couldn't answer, and to confirm what the pool says. No
# canaries, never dropped; each has its own pacer, because each can have its own limit (9.9.9.9 drops our queries past roughly
# 20-30/s, while 1.1.1.1 and 8.8.8.8 carry 50/s), and a lookup goes to whichever can go soonest.
from Huginn.HuginnEngine import EngineResult
from Huginn.HuginnPacer import Pacer
from Huginn.HuginnResolverPool import ResolverPool, ResolverState, failure_kind
import asyncio
import time

TRUSTED_MIN_RATE = 1        # the slowest a trusted resolver's pacer goes; one that stops answering then gets almost nothing. A run passes HuginnConfig's trusted_min_rate


class TrustedResolvers(ResolverPool):
    """The trusted resolvers: taken as they are (no canaries, never dropped), counted like the pool (record, describe_each).
    Each has its own Pacer, from max_rate down to min_rate: it slows down on its own failures and speeds up again,
    like the run's pacer. A lookup goes to whichever can go soonest (take_turn), so one that has to go slowly doesn't hold
    the others back, and takes most of the work off it."""

    def __init__(self, servers: list[str], max_rate: float, report=None, context=None, clock=time.monotonic, sleep=asyncio.sleep,
                 min_rate: float = TRUSTED_MIN_RATE, pacer_settings: dict | None = None):
        # report(message): where the pacers' rate changes go, each prefixed with its resolver; context(): where the run is.
        # pacer_settings: the pacer thresholds (window_size, slow_down_share, ...), the same as the run's pacer
        super().__init__(servers, max_rate, ask=None, clock=clock, sleep=sleep)
        self.active = list(self.states)
        self.passed = len(self.active)
        report = report if report is not None else (lambda message: None)
        self.since = clock()      # when they were set up, for average_rate
        self.pacers = {server: Pacer(max_rate, min_rate, report=self._prefixed(report, server), context=context,
                                     clock=clock, sleep=sleep, **(pacer_settings or {}))
                       for server in self.states}

    @staticmethod
    def _prefixed(report, server: str):
        return lambda message: report(f"trusted {server}: {message}")

    async def take_turn(self) -> tuple[str, int]:
        # the trusted resolver whose next free slot comes first (the first in list order on a tie), and its turn: waits for
        # it, and returns the server with what its pacer's wait_turn returned (hand that back to record). No await between
        # choosing and claiming the slot, so two lookups can't both count on the same free slot
        server = min(self.active, key=lambda each: self.pacers[each].next_start)
        started_with = await self.pacers[server].wait_turn()
        return server, started_with

    def record(self, result: EngineResult, started_with: int | None = None, judge: bool = True) -> None:
        # counted like the pool's, and told to that resolver's pacer: an answer (NOERROR, NXDOMAIN) or not.
        # judge False: counted, but not part of its rate decisions (see Pacer.record)
        super().record(result)
        pacer = self.pacers.get(result.server)
        if pacer is not None and started_with is not None:
            pacer.record(failure_kind(result) is None, started_with, judge=judge)

    def restart(self) -> None:
        # a new phase: every trusted resolver's pacer back to its full rate (decision K4)
        for pacer in self.pacers.values():
            pacer.restart()

    def average_rate(self, server: str) -> float:
        # lookups per second this resolver handled on average, since the trusted resolvers were set up (decision Q4: the
        # rate it "ended at" said little, the last phase restarts every pacer at the full rate)
        seconds = self.clock() - self.since
        return self.states[server].asked / seconds if seconds > 0 else 0.0

    def _describe_one(self, state: ResolverState) -> str:
        # e.g. "9.9.9.9: 3,987 lookups, 3% unanswered (120 no answer), average 12.3/s"
        return f"{super()._describe_one(state)}, average {self.average_rate(state.server):.3g}/s"
