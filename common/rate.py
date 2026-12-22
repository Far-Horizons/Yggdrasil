# A fixed rate for requests: at most `rate` starts per second, spaced evenly. Unlike Huginn's pacer it never speeds up
# or slows down: it is a limit, for modules that only need to stay under one (Charon's http_rate, a program's
# rate limit through Heimdall).
import asyncio
import time


class FixedRate:
    """Each wait() returns at the next free slot: the first right away, then one every 1/rate seconds.
    The slot is claimed before waiting (no await in between), so two callers can never get the same one."""

    def __init__(self, rate: float, clock=time.monotonic, sleep=asyncio.sleep):
        if rate <= 0:
            raise ValueError(f"rate ({rate}) needs to be above 0 per second")
        self.interval = 1 / rate
        self.clock, self.sleep = clock, sleep
        self.next_start = None      # when the next slot is free; None until the first wait

    async def wait(self) -> None:
        now = self.clock()
        start = now if self.next_start is None else max(now, self.next_start)
        self.next_start = start + self.interval
        if start > now:
            await self.sleep(start - now)
