# What a refusal teaches, and how it is forgotten again bit by bit (decisions MO4, MO5, MO6). Only rules: it gets what is known about a server and
# what happened, and gives back what is known from then on. Keeping it is ModgudMemory's, and holding to it Bifrost's.
#
#   refused        it gets 80% of what it got in the last minute, evenly spread. That is below its limit whatever time it counts in
#   a good day     the limit really held us back that day, and it refused nobody
#   3 good days    25% faster. When it refuses us again, the next try is after twice as many good days
from Modgud.ModgudConfig import ModgudConfig
from dataclasses import dataclass, replace
from datetime import datetime, timezone

MINUTE = 60.0


@dataclass(frozen=True)
class Known:
    """One server."""
    addresses: tuple[str, ...]          # who it is
    rate: float | None = None           # requests per second it gets at most; None: it never said anything about our speed
    refused_at: float = 0.0             # when it refused us last, in seconds since 1970
    asked: int = 0                      # how many it got in the minute before that
    name: str = ""                      # one of its names: what was asked for then
    refusals: int = 0
    wait: int = 0                       # how many good days it takes before it gets more
    good: int = 0                       # and how many there were
    busy_on: str | None = None          # the last day the limit held us back, until that day is over and counted


def day_of(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).date().isoformat()


def refused(known: Known, asked: int, asked_at: float, now: float, config: ModgudConfig, name: str = "") -> Known:
    """asked: how many requests it got in the last minute, this one included. asked_at: when the one that was refused was sent."""
    if asked_at <= known.refused_at:
        return known                    # it was on its way already when the server said so the last time: the same refusal
    if asked < config.least_requests:
        return replace(known, refused_at=now, busy_on=None, name=name or known.name)         # not because of our speed. But no good day either
    rate = config.stay_below * asked / MINUTE
    return Known(known.addresses, min(rate, known.rate or rate), now, asked, name, known.refusals + 1, config.days_before_more if known.rate is None else known.wait * 2)


def held_back(known: Known, now: float) -> Known:
    """Its limit made us wait."""
    today = day_of(now)
    return known if known.rate is None or known.busy_on == today or day_of(known.refused_at) == today else replace(known, busy_on=today)


def caught_up(known: Known, now: float, config: ModgudConfig) -> Known:
    """Counts the day that is over, and lets it go faster when there were enough of them."""
    if known.rate is None or known.busy_on is None or known.busy_on >= day_of(now):
        return known
    good = known.good + 1
    if good < known.wait:
        return replace(known, good=good, busy_on=None)
    return replace(known, rate=known.rate * config.more, good=0, busy_on=None)
