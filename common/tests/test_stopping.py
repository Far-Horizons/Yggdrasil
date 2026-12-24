import asyncio
import os
import signal
import threading
import time
import pytest
from common.stopping import StopSwitch


async def finish_after(seconds, done):
    await asyncio.sleep(seconds)
    done.append(seconds)


def test_work_that_isnt_stopped_runs_to_its_end():
    done, beats = [], []
    StopSwitch().run(finish_after(0.25, done), heartbeat=lambda: beats.append(1))
    assert done == [0.25] and len(beats) >= 2


def test_a_stop_during_the_work_cuts_it_off_and_keeps_what_was_done():
    stop, done = StopSwitch(), []

    async def work():
        await asyncio.gather(finish_after(0.01, done), finish_after(30, done))
    threading.Timer(0.15, stop.ask).start()
    started = time.monotonic()
    stop.run(work())
    assert done == [0.01] and time.monotonic() - started < 5


def test_after_a_stop_nothing_new_is_started():
    stop, done = StopSwitch(), []
    stop.ask()
    stop.run(finish_after(0, done))
    assert done == []


def test_an_error_in_the_work_isnt_swallowed():
    async def broken():
        raise RuntimeError("a bug")
    with pytest.raises(RuntimeError, match="a bug"):
        StopSwitch().run(broken())


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_signals_ask_for_a_stop_and_the_old_handlers_come_back(sig):
    before = signal.getsignal(sig)
    stop = StopSwitch()
    restore = stop.catch_signals()
    try:
        os.kill(os.getpid(), sig)
        deadline = time.monotonic() + 5
        while not stop.asked and time.monotonic() < deadline:
            time.sleep(0.01)
        assert stop.asked
    finally:
        restore()
    assert signal.getsignal(sig) == before
