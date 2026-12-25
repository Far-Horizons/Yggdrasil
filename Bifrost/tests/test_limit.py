import asyncio
import os
import subprocess
import sys
import time
import pytest
from Bifrost.BifrostLimit import MOST_PROCESSES, SharedLimit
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
    one.close()
    with pytest.raises(OSError):
        os.fstat(one._file)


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
