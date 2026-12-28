import asyncio
import pytest
from Bifrost.BifrostLimit import Turns
from Bifrost.BifrostRate import FixedRate


class FakeTime:
    # a clock that only moves when someone sleeps, so the test sees exactly when each turn starts
    def __init__(self):
        self.now = 100.0

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds
        await asyncio.sleep(0)


def starts(rate, count, time, turns=None, idle=0.0):
    turns, times = turns or Turns(time.clock, time.sleep), []

    async def go():
        for _ in range(count):
            await turns.wait([rate])
            times.append(round(time.now - 100.0, 6))
            time.now += idle
    asyncio.run(go())
    return times


def test_the_first_starts_right_away_and_the_rest_one_interval_apart():
    assert starts(FixedRate(10), 4, FakeTime()) == [0.0, 0.1, 0.2, 0.3]
    assert starts(FixedRate(0.5), 3, FakeTime()) == [0.0, 2.0, 4.0]


def test_an_idle_spell_doesnt_save_up_turns_for_a_burst():
    time, rate = FakeTime(), FixedRate(10)
    assert starts(rate, 2, time, idle=5.0) == [0.0, 5.0]
    assert starts(rate, 2, time) == [10.0, 10.1]


def test_a_clock_that_was_set_back_doesnt_stop_everything():
    time, rate = FakeTime(), FixedRate(10)
    starts(rate, 1, time)
    time.now -= 3600
    assert starts(rate, 2, time) == [-3600.0, -3599.9]


@pytest.mark.parametrize("rate", [0, -1])
def test_a_rate_of_zero_or_less_is_refused(rate):
    with pytest.raises(ValueError, match="above 0"):
        FixedRate(rate)
