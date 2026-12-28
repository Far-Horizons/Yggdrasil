import asyncio
import os
import subprocess
import sys
import time
import pytest
from Bifrost.BifrostLimit import MOST_PROCESSES, SharedLimit, Turns, take
from Bifrost.BifrostRate import FixedRate
from tests.separate_process import REPO_ROOT, environment


def about(moments):
    # to the millisecond: pytest's own margin is a share of the number, which is a whole second here
    return pytest.approx(moments, rel=0, abs=0.001)


class Time:
    # a clock that only moves when somebody sleeps
    def __init__(self, now=1_000_000.0):
        self.now, self.slept = now, []

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


def limit(tmp_path, rate, at):
    return SharedLimit(tmp_path / "limits" / "http", rate, clock=at.clock, sleep=at.sleep)


def turns(one, count):
    async def go():
        moments = []
        for _ in range(count):
            await one.wait()
            moments.append(one.clock())
        return moments
    return asyncio.run(go())


def test_the_first_turn_is_right_away_and_the_next_ones_are_spaced(tmp_path):
    at = Time()
    assert turns(limit(tmp_path, 4, at), 4) == about([1_000_000.0, 1_000_000.25, 1_000_000.5, 1_000_000.75])


def test_turns_that_werent_used_are_gone(tmp_path):
    # after a quiet minute there's no burst to catch up
    at = Time()
    one = limit(tmp_path, 4, at)
    turns(one, 1)
    at.now += 60
    assert turns(one, 2) == about([1_000_060.0, 1_000_060.25])


def test_two_that_use_the_same_file_share_one_limit(tmp_path):
    at = Time()
    one, other = limit(tmp_path, 4, at), limit(tmp_path, 4, at)
    moments = [turns(who, 1)[0] for who in (one, other, one, other)]
    assert moments == about([1_000_000.0, 1_000_000.25, 1_000_000.5, 1_000_000.75])


def test_a_shorter_number_leaves_nothing_of_the_longer_one(tmp_path):
    at = Time(9.5)
    one = limit(tmp_path, 1, at)
    (tmp_path / "limits" / "http").write_text("12.123456789012345\n")
    turns(one, 1)
    assert (tmp_path / "limits" / "http").read_text() == "13.123457\n"


@pytest.mark.parametrize("held", ["", "nonsense", "nan", "inf", "99999999999", "-5"])
def test_a_file_that_makes_no_sense_or_a_clock_that_was_changed_starts_again(tmp_path, held):
    at = Time()
    one = limit(tmp_path, 4, at)
    (tmp_path / "limits" / "http").write_text(held)
    assert turns(one, 2) == about([1_000_000.0, 1_000_000.25])


def test_a_moment_that_others_could_have_claimed_is_waited_for(tmp_path):
    at = Time()
    one = limit(tmp_path, 4, at)
    far = at.now + (MOST_PROCESSES - 1) / 4
    (tmp_path / "limits" / "http").write_text(str(far))
    assert turns(one, 1) == about([far])


@pytest.mark.parametrize("rate, ahead", [(0.5, 1), (10, 1), (300, 30)])
def test_few_turns_are_taken_in_advance(tmp_path, rate, ahead):
    # a run that's stopped while a thousand lookups wait must not leave the others waiting for a thousand turns
    async def go():
        async def forever(seconds):
            await asyncio.Event().wait()
        one = SharedLimit(tmp_path / "http", rate, clock=lambda: 1_000_000.0, sleep=forever)
        waiting = [asyncio.create_task(one.wait()) for _ in range(1000)]
        for _ in range(5):
            await asyncio.sleep(0)
        for task in waiting:
            task.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)
        # the first turn was free; after it, `ahead` are taken but not used yet
        return round((float((tmp_path / "http").read_text()) - 1_000_000.0) * rate)
    assert asyncio.run(go()) == ahead + 1


WORKER = """
import asyncio, pathlib, sys, time
from Bifrost.BifrostLimit import SharedLimit
async def main():
    limit = SharedLimit(pathlib.Path(sys.argv[1]), float(sys.argv[2]))
    print("ready", flush=True); sys.stdin.readline()
    end, count = time.monotonic() + 1.0, 0
    async def worker():
        nonlocal count
        while True:
            await limit.wait()
            if time.monotonic() >= end: return
            count += 1
    await asyncio.gather(*(worker() for _ in range(50)))
    print(count)
asyncio.run(main())
"""


def start(path, rate):
    return subprocess.Popen([sys.executable, "-c", WORKER, str(path), str(rate)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=environment(), cwd=REPO_ROOT)


def test_three_processes_at_once_stay_under_one_limit(tmp_path):
    processes = [start(tmp_path / "http", 300) for _ in range(3)]
    for process in processes:
        assert process.stdout.readline() == "ready\n"
    for process in processes:
        process.stdin.write("\n")
        process.stdin.flush()
    counts = [int(process.communicate(timeout=30)[0]) for process in processes]
    # never more than the limit (a turn at each end of the second); how close it gets depends on how busy the machine is
    assert 200 <= sum(counts) <= 303 and all(counts), counts


def test_a_process_that_dies_while_it_has_the_lock_lets_go_of_it(tmp_path):
    path = tmp_path / "http"
    code = "import fcntl, os, sys; f = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT); fcntl.flock(f, fcntl.LOCK_EX); print('locked', flush=True); sys.stdin.readline()"
    holder = subprocess.Popen([sys.executable, "-c", code, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=environment())
    assert holder.stdout.readline() == "locked\n"
    holder.kill()
    holder.communicate()
    started = time.monotonic()
    asyncio.run(SharedLimit(path, 10).wait())
    assert time.monotonic() - started < 1


def test_closing_gives_the_file_back(tmp_path):
    one = SharedLimit(tmp_path / "http", 10)
    file = one._file
    one.close()
    with pytest.raises(OSError):
        os.fstat(file)
    one.close()         # twice is fine


def test_a_run_with_a_phase_after_another_can_wait_in_both(tmp_path):
    # Charon does every phase in an event loop of its own (common.stopping), and crashed in the second one
    from common.stopping import StopSwitch
    one, done = SharedLimit(tmp_path / "dns", 200), []

    async def phase():
        async def turn():
            await one.wait()
            done.append(1)
        await asyncio.gather(*(turn() for _ in range(40)))
    for _ in range(2):
        StopSwitch().run(phase())
    assert len(done) == 80


# --- several limits at once ---

def run_turns(at, *requests):
    """Requests that all come at the same time, each (its name, its limits): when each one left, in that order."""
    turns, left = Turns(at.clock, at.sleep), []

    async def one(name, limits):
        await turns.wait(limits)
        left.append((name, round(at.now - 1_000_000.0, 3)))

    async def go():
        await asyncio.gather(*(one(name, limits) for name, limits in requests))
    asyncio.run(go())
    return left


class Steps(Time):
    # as Time, but several can sleep at once: the clock goes to the first one that wakes up
    def __init__(self):
        super().__init__()
        self.sleepers = []

    async def sleep(self, seconds):
        until, up = self.now + seconds, asyncio.get_running_loop().create_future()
        self.sleepers.append((until, len(self.slept), up))
        self.slept.append(seconds)
        asyncio.get_running_loop().call_soon(asyncio.get_running_loop().call_soon, self.wake)
        await up

    def wake(self):
        self.sleepers = [one for one in self.sleepers if not one[2].done()]
        if self.sleepers:
            until, _, up = min(self.sleepers)
            self.now = max(self.now, until)
            up.set_result(None)
            asyncio.get_running_loop().call_soon(asyncio.get_running_loop().call_soon, self.wake)


def spaced(left, limits_of, limit, interval):
    # every two that fall under this limit are at least its interval apart
    times = [when for name, when in left if limit in limits_of[name]]
    return all(later - earlier >= interval - 0.002 for earlier, later in zip(times, times[1:]))


def test_every_limit_holds_and_a_busy_website_doesnt_keep_the_others(tmp_path):
    at = Steps()
    general, busy, quiet = SharedLimit(tmp_path / "http", 10), SharedLimit(tmp_path / "busy", 2), SharedLimit(tmp_path / "quiet", 2)
    others = [SharedLimit(tmp_path / f"other{n}", 2) for n in range(8)]
    requests = [(f"busy{n}", [general, busy]) for n in range(6)] + [("quiet", [general, quiet])] + [(f"other{n}", [general, one]) for n, one in enumerate(others)]
    left, limits_of = run_turns(at, *requests), dict(requests)
    when = dict(left)
    assert spaced(left, limits_of, general, 0.1) and spaced(left, limits_of, busy, 0.5)
    # nine others at 10 per second are gone within a second, though six came before them that need three
    assert max(when[name] for name in when if not name.startswith("busy")) <= 1.1
    assert [name for name, _ in left if name.startswith("busy")] == [f"busy{n}" for n in range(6)] and 2.4 <= when["busy5"] <= 2.7


def test_nothing_is_taken_while_one_of_them_is_full(tmp_path):
    general, website = SharedLimit(tmp_path / "http", 10), SharedLimit(tmp_path / "website", 1)
    assert take([general, website], 100.0) == (100.0, None)
    assert take([general, website], 100.2) == (101.0, website)
    assert (tmp_path / "http").read_text() == "100.100000\n" and (tmp_path / "website").read_text() == "101.000000\n"
    assert take([general], 100.2) == (100.2, None)
    assert take([general, website], 101.0) == (101.0, None)


def test_a_turn_is_only_taken_in_advance_for_the_widest_limit_and_not_far(tmp_path):
    general, website = SharedLimit(tmp_path / "http", 20), SharedLimit(tmp_path / "website", 12)
    take([general], 100.0)
    assert take([general], 100.0) == (100.05, None)                 # general says: a moment from now
    take([website], 100.1)
    assert take([general, website], 100.12)[1] is website           # 0.06 from now, but that would leave a gap for all the others
    slow = FixedRate(5)
    slow.claim(100.0)
    assert take([slow], 100.05) == (pytest.approx(100.1), slow) and take([slow], 100.11) == (100.2, None)


def test_of_two_that_say_the_same_the_widest_counts():
    general, website = FixedRate(10), FixedRate(10)
    general.moment = website.moment = 100.05
    assert take([general, website], 100.0) == (100.05, None)


def test_a_long_line_isnt_gone_through_every_time():
    asked = []

    class Counted(FixedRate):
        def next_free(self, now):
            asked.append(now)
            return super().next_free(now)
    run_turns(Steps(), *((f"r{n}", [limit]) for limit in [Counted(5)] for n in range(100)))
    assert len(asked) <= 400        # the first in line is asked about, not everybody behind it: that would be 5,000 times


def test_it_wakes_for_the_first_that_can_go_and_not_for_the_last_in_line():
    near, far = FixedRate(5), FixedRate(0.5)
    far.claim(1_000_000.0)
    left = run_turns(Steps(), ("near1", [near]), ("near2", [near]), ("near3", [near]), ("far", [far]))
    assert left == [("near1", 0.0), ("near2", 0.2), ("near3", 0.4), ("far", 2.0)]


def test_a_phase_that_was_cut_off_hard_leaves_nothing_behind():
    turns, limit = Turns(), FixedRate(5)
    first = asyncio.new_event_loop()
    waiting = [first.create_task(turns.wait([limit])) for _ in range(3)]
    first.run_until_complete(asyncio.sleep(0.01))
    first.close()               # with somebody still in line, and its next try never coming

    async def go():
        await asyncio.wait_for(asyncio.gather(turns.wait([limit]), turns.wait([limit])), 3)
    asyncio.run(go())
    for one in waiting:
        one._log_destroy_pending = False


def test_who_had_the_last_turn_lets_the_others_try_first(tmp_path):
    one, other = SharedLimit(tmp_path / "http", 5), SharedLimit(tmp_path / "http", 5)
    take([one], 100.0)
    assert take([one], 100.05) == (pytest.approx(100.12), one) and take([other], 100.05) == (pytest.approx(100.1), other)
    assert take([one], 100.11)[1] is one and take([other], 100.11) == (100.2, None)
    assert take([one], 100.31) == (100.4, None)         # nobody else wanted it


def test_what_is_waited_for_is_the_latest_of_them(tmp_path):
    one, two, three = FixedRate(1), FixedRate(1), FixedRate(1)
    for limit, moment in ((one, 100.2), (two, 100.9), (three, 100.5)):
        limit.moment = moment
    assert take([one, two, three], 100.0) == (100.9, two)
    assert take([two, one, three], 100.0) == (pytest.approx(100.8), two)        # the widest: tried again when it can be taken in advance


def test_the_own_rate_of_a_module_holds_as_well(tmp_path):
    at, own, general = Steps(), FixedRate(4), SharedLimit(tmp_path / "http", 100)
    left = run_turns(at, *((f"r{n}", [general, own]) for n in range(5)))
    assert [when for _, when in left] == [0.0, 0.25, 0.5, 0.75, 1.0]


def test_somebody_who_gives_up_waiting_doesnt_hold_up_the_rest():
    async def go():
        turns, limit, left = Turns(), FixedRate(20), []

        async def one(name):
            await turns.wait([limit])
            left.append(name)
        first = [asyncio.create_task(one(name)) for name in range(3)]
        slow = [asyncio.create_task(one(name)) for name in range(3, 6)]
        await asyncio.sleep(0)
        for task in slow[:2]:
            task.cancel()
        await asyncio.wait_for(asyncio.gather(*first, slow[2]), 5)
        return left, turns._waiting
    assert asyncio.run(go()) == ([0, 1, 2, 5], [])


def test_one_that_comes_later_and_can_go_earlier_wakes_it_earlier(tmp_path):
    async def go():
        turns, far, near, left = Turns(), FixedRate(1), FixedRate(5), []
        far.claim(time.time())
        near.claim(time.time())

        async def one(name, limits):
            await turns.wait(limits)
            left.append((name, time.monotonic()))
        started = time.monotonic()
        first = asyncio.create_task(one("far", [far]))
        await asyncio.sleep(0.02)
        await asyncio.gather(first, asyncio.create_task(one("near", [near])))
        return [(name, when - started) for name, when in left]
    (first, after), (second, _) = asyncio.run(go())
    assert (first, second) == ("near", "far") and after < 0.6


def test_a_limit_that_cant_be_read_any_more_is_heard_by_everyone_who_waits(tmp_path):
    class Broken(FixedRate):
        def next_free(self, now):
            if self.moment:
                raise OSError("the disk is full")
            return now + 0.2

    async def go():
        turns, limit = Turns(), Broken(1)
        waiting = [asyncio.create_task(turns.wait([FixedRate(1), limit])) for _ in range(2)]
        await asyncio.sleep(0.01)
        limit.moment = 1.0
        return await asyncio.wait_for(asyncio.gather(*waiting, return_exceptions=True), 5)
    assert [str(problem) for problem in asyncio.run(go())] == ["the disk is full"] * 2


def test_several_limits_in_a_phase_after_another(tmp_path):
    turns, limits, done = Turns(), [SharedLimit(tmp_path / "http", 200), FixedRate(200)], []

    async def phase(cut_off):
        async def turn():
            await turns.wait(limits)
            done.append(1)
        waiting = [asyncio.create_task(turn()) for _ in range(20)]
        if cut_off:
            await asyncio.sleep(0.01)       # the run is stopped while most of them wait
            for one in waiting:
                one.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)
    asyncio.run(phase(True))
    before = len(done)
    asyncio.run(phase(False))
    assert before < 20 and len(done) == before + 20


WEB_WORKER = """
import asyncio, pathlib, sys, time
from Bifrost.BifrostLimit import SharedLimit, Turns
folder = pathlib.Path(sys.argv[1])
async def main():
    turns, general = Turns(), SharedLimit(folder / "http", 40)
    sites = [SharedLimit(folder / f"site{n}", 10, keep_open=False) for n in range(8)]
    print("ready", flush=True); sys.stdin.readline()
    end = time.monotonic() + 2.0
    async def worker(site):
        while True:
            await turns.wait([general, sites[site]])
            if time.monotonic() >= end: return
            print(site, time.time(), flush=True)
    # half of everything is about one website
    await asyncio.gather(*(worker(0 if n % 2 else n % 8) for n in range(16)))
asyncio.run(main())
"""


def test_three_processes_hold_every_limit_together_and_all_get_their_share(tmp_path):
    processes = [subprocess.Popen([sys.executable, "-c", WEB_WORKER, str(tmp_path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=environment(), cwd=REPO_ROOT) for _ in range(3)]
    for process in processes:
        assert process.stdout.readline() == "ready\n"
    for process in processes:
        process.stdin.write("\n")
        process.stdin.flush()
    said = [process.communicate(timeout=30)[0].splitlines() for process in processes]
    left = sorted((float(when), int(site)) for lines in said for site, when in map(str.split, lines))
    # never more than each limit, with a turn at both ends; how close it gets depends on how busy the machine is
    assert 55 <= len(left) <= 82, len(left)
    for site in {site for _, site in left}:
        assert sum(one == site for _, one in left) <= 22
    assert min(map(len, said)) >= len(left) / 3 / 3, [len(lines) for lines in said]       # nobody is left out
