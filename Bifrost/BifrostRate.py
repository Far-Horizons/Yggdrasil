# A rate of a run's own, kept in memory: a module's http_rate, or what one outside service gets. At most `rate` starts per second, spaced
# evenly. Unlike Huginn's pacer it never speeds up or slows down. Waiting for it, together with a program's limits, is BifrostLimit's work.
AHEAD_AT_MOST = 1.0     # seconds. Well above what is ever claimed in advance (BifrostLimit's AHEAD)


class FixedRate:
    def __init__(self, rate: float):
        if rate <= 0:
            raise ValueError(f"rate ({rate}) needs to be above 0 per second")
        self.interval = 1 / rate
        self.moment = 0.0           # when the next one may start

    def next_free(self, now: float) -> float:
        # further away than one interval was never claimed: the clock was changed
        return self.moment if self.moment - now <= self.interval + AHEAD_AT_MOST else now

    def claim(self, start: float) -> None:
        self.moment = start + self.interval
