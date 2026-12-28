import asyncio
import subprocess
import sys
import pytest
from Gna.GnaLock import LOCK_FILE, GnaLock, place_of
from tests.separate_process import REPO_ROOT, environment

HOLDER = """
import asyncio, sys, pathlib
from Gna.GnaLock import GnaLock
async def hold():
    async with GnaLock(pathlib.Path(sys.argv[1])).of(sys.argv[2]):
        print("held", flush=True)
        sys.stdin.readline()
asyncio.run(hold())
"""


@pytest.fixture
def holder(tmp_path):
    held = subprocess.Popen([sys.executable, "-c", HOLDER, str(tmp_path), "the page"], cwd=REPO_ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=environment())
    assert held.stdout.readline() == "held\n"
    yield held
    held.kill()
    held.wait()


async def gets_it(locks, key, seconds=0.2) -> bool:
    async def take():
        async with locks.of(key):
            return True
    try:
        return await asyncio.wait_for(take(), seconds)
    except TimeoutError:
        return False


def test_another_process_waits_for_the_same_page_only(tmp_path, holder):
    locks = GnaLock(tmp_path)
    assert (asyncio.run(gets_it(locks, "the page")), asyncio.run(gets_it(locks, "another page"))) == (False, True)
    holder.stdin.write("\n")
    holder.stdin.flush()
    assert asyncio.run(gets_it(locks, "the page", 10)) is True
    assert (tmp_path / LOCK_FILE).stat().st_size == 0


def test_a_killed_process_holds_nothing(tmp_path, holder):
    holder.kill()
    holder.wait()
    assert asyncio.run(gets_it(GnaLock(tmp_path), "the page")) is True


def test_it_is_let_go_after_an_error(tmp_path):
    locks = GnaLock(tmp_path)

    async def goes_wrong():
        async with locks.of("the page"):
            1 / 0
    with pytest.raises(ZeroDivisionError):
        asyncio.run(goes_wrong())
    held = subprocess.Popen([sys.executable, "-c", HOLDER, str(tmp_path), "the page"], cwd=REPO_ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=environment())
    assert held.stdout.readline() == "held\n"
    held.communicate("\n")


def test_every_key_has_a_place_of_its_own_that_a_file_can_have():
    places = [place_of(f"key {n}") for n in range(1000)]
    assert len(set(places)) == 1000 and all(0 <= place < 2 ** 62 for place in places) and place_of("key 1") == places[1]
