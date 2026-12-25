import asyncio
import pytest
from Bifrost.BifrostRate import FixedRate


class FakeTime:
    # a clock that only moves when someone sleeps, so the test sees exactly when each wait() returns
    def __init__(self):
        self.now = 100.0

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds


def starts(rate, callers, time=None):
    time = time or FakeTime()
    pace = FixedRate(rate, clock=time.clock, sleep=time.sleep)
    times = []

    async def one():
        await pace.wait()
        times.append(round(time.now - 100.0, 6))

    async def go():
        for _ in range(callers):
            await one()
    asyncio.run(go())
    return times


def test_the_first_starts_right_away_and_the_rest_one_interval_apart():
    assert starts(10, 4) == [0.0, 0.1, 0.2, 0.3]


def test_callers_arriving_together_each_get_their_own_slot():
    # a clock that stands still and a sleep that only records how long each caller was told to wait: three callers at
    # once must wait 0, 0.25 and 0.5 seconds. A slot claimed only after sleeping would give two of them the same one
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        await asyncio.sleep(0)      # let the other callers run in between, as a real sleep would

    pace = FixedRate(4, clock=lambda: 100.0, sleep=sleep)

    async def go():
        await asyncio.gather(*(pace.wait() for _ in range(3)))
    asyncio.run(go())
    assert waits == [0.25, 0.5]     # the first went right away, without sleeping


def test_an_idle_spell_doesnt_save_up_slots_for_a_burst():
    time = FakeTime()
    pace = FixedRate(10, clock=time.clock, sleep=time.sleep)

    async def go():
        await pace.wait()
        time.now += 5.0             # nothing for 5 seconds
        await pace.wait()           # right away: its slot is now
        before = time.now
        await pace.wait()           # and the next one interval later, not right away too
        return round(time.now - before, 6)
    assert asyncio.run(go()) == 0.1


@pytest.mark.parametrize("rate", [0, -1])
def test_a_rate_of_zero_or_less_is_refused(rate):
    with pytest.raises(ValueError, match="above 0"):
        FixedRate(rate)
