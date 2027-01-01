import subprocess
import sys
import time
import pytest
from Modgud.ModgudConfig import ModgudConfig
from Modgud.ModgudKnowledge import Knowledge
from Modgud.ModgudMemory import Memory
from tests.separate_process import REPO_ROOT, environment

ONE, TWO = "192.0.2.1", "192.0.2.2"
DAY, NOON = 86_400, 1_798_545_600.0


class Clock:
    def __init__(self, now=NOON):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture(params=["folder", "run"])
def knows(request, tmp_path):
    clock = Clock()
    made = Knowledge(tmp_path / "limits" if request.param == "folder" else None, ModgudConfig(), clock)
    made.now = clock
    return made


def ask(knows, many, every, who=(ONE,)):
    for _ in range(many):
        knows.now.now += every
        knows.sent(who)


def test_from_a_refusal_to_a_limit_that_every_address_of_it_has(knows):
    assert knows.pace([TWO, ONE]) == (ONE, None)
    ask(knows, 40, 2, (TWO, ONE))
    assert knows.refused([TWO, ONE], knows.now.now, 300, "www.example.com") == pytest.approx(0.4)      # 30 of the 40 were in the last minute
    assert knows.pace([TWO]) == knows.pace([ONE, "192.0.2.9"]) == (ONE, pytest.approx(0.4)) and knows.pace(["192.0.2.9"]) == ("192.0.2.9", None)


def test_the_rest_it_asks_for_is_for_its_name_too(tmp_path):
    clock = Clock()
    Knowledge(tmp_path, ModgudConfig(), clock).refused([ONE], NOON, 300, "www.example.com")
    other = Knowledge(tmp_path, ModgudConfig(), clock)
    assert other.rest_left([ONE]) == other.rest_left(["www.example.com"]) == 300 and other.rest_left([TWO]) == 0
    other.refused([TWO], NOON, None)
    assert other.rest_left([TWO]) == 0


def test_a_refusal_after_a_few_requests_teaches_nothing(knows):
    ask(knows, 4, 1)
    assert knows.refused([ONE], knows.now.now, 300) is None and knows.pace([ONE]) == (ONE, None)


def test_two_answers_of_the_same_moment_are_one_refusal(knows):
    ask(knows, 30, 2)
    sent = knows.now.now
    first = knows.refused([ONE], sent, 300)
    knows.now.now += 1
    assert knows.refused([ONE], sent, 300) is None and knows.pace([ONE])[1] == first and knows.memory.read([ONE]).wait == 3


def test_an_address_that_turns_out_to_be_of_the_same_server_joins_it(knows):
    ask(knows, 30, 2)
    knows.refused([ONE], knows.now.now, None)
    ask(knows, 10, 3, (ONE, TWO))
    knows.refused([ONE, TWO], knows.now.now, None)
    assert knows.memory.read([TWO]).addresses == (ONE, TWO) and knows.pace([TWO]) == knows.pace([ONE])


def slowed(knows):
    ask(knows, 30, 2)
    knows.refused([ONE], knows.now.now, None)
    return knows.pace([ONE])[1]


@pytest.mark.parametrize("gap, many, good", [(1.0, 6, 1), (1.09, 6, 1), (1.2, 20, 0), (1.0, 5, 0)])
def test_a_good_day_is_one_on_which_the_limit_held_us_back(knows, gap, many, good):
    rate = slowed(knows)
    knows.now.now += DAY
    ask(knows, many, gap / rate)
    knows.now.now += DAY
    assert knows.pace([ONE]) == (ONE, rate) and knows.memory.read([ONE]).good == good


def test_after_three_good_days_it_is_faster(knows):
    rate, seen = slowed(knows), []
    for _ in range(4):
        knows.now.now += DAY
        seen.append(round(knows.pace([ONE])[1] / rate, 3))
        ask(knows, 10, 1 / knows.pace([ONE])[1])
    assert seen == [1, 1, 1, 1.25]


def test_what_another_process_learned_counts_at_once(tmp_path):
    clock = Clock()
    one, other = (Knowledge(tmp_path, ModgudConfig(), clock) for _ in range(2))
    one.now = other.now = clock
    ask(one, 15, 2)
    ask(other, 15, 2)           # together 30 in the last minute
    assert other.refused([ONE], clock.now, None) == pytest.approx(0.4) and one.pace([ONE])[1] == pytest.approx(0.4)
    clock.now += DAY
    ask(one, 10, 2.5)
    clock.now += DAY
    one.pace([ONE]), other.pace([ONE])
    assert one.memory.read([ONE]).good == 1         # that day counts once


def test_what_another_process_learned_just_before_us_isnt_written_over(tmp_path, monkeypatch):
    clock = Clock()
    one, other = (Knowledge(tmp_path, ModgudConfig(), clock) for _ in range(2))
    one.now = other.now = clock
    rate = slowed(one)
    clock.now += DAY
    ask(one, 10, 1 / rate)
    clock.now += DAY
    alone = one.memory.alone

    def refused_meanwhile():        # right between our looking and our turn
        monkeypatch.undo()
        ask(other, 10, 1)
        other.refused([ONE], clock.now, None)
        return alone()
    monkeypatch.setattr(one.memory, "alone", refused_meanwhile)
    assert one.pace([ONE])[1] == other.pace([ONE])[1] < rate and one.memory.read([ONE]).refusals == 2


WRITER = """
import pathlib, sys
from Modgud.ModgudConfig import ModgudConfig
from Modgud.ModgudKnowledge import Knowledge
knows = Knowledge(pathlib.Path(sys.argv[1]), ModgudConfig())
for _ in range(50):
    knows.sent(["192.0.2.1"])
"""


def test_several_processes_lose_no_request(tmp_path):
    writers = [subprocess.Popen([sys.executable, "-c", WRITER, str(tmp_path)], cwd=REPO_ROOT, env=environment()) for _ in range(4)]
    assert [one.wait(timeout=60) for one in writers] == [0] * 4
    assert Memory(tmp_path).count([ONE], time.time()) == 200


# --- a server that counts, and a module that keeps to what Modgud says (the seven runs on Kroger, with made-up names) ---

# when Muninn wanted to ask that server something, in seconds after the first: few, then 24 https front pages in 20 seconds, then the rest
WANTED = [0, 0.1, 25, 25.2, 35.2, 35.4, *(37.5 + 0.8 * n for n in range(21)), *(54.5 + 0.35 * n for n in range(40))]


def run(knows, window, most):
    """One run: every request at its own time, or later when its server's limit says so. Returns how often it was refused."""
    start, free, sent, refusals = knows.now.now, 0.0, [], 0
    for wanted in WANTED:
        rate = knows.pace([ONE])[1]
        knows.now.now = max(knows.now.now, start + wanted, free, *([knows.now.now + knows.rest_left([ONE])] if knows.rest_left([ONE]) else []))
        free = knows.now.now + (1 / rate if rate else 0)
        knows.sent([ONE])
        sent.append(knows.now.now)
        if sum(knows.now.now - window < moment for moment in sent) > most:
            refusals += 1
            knows.refused([ONE], knows.now.now, 300)
            sent = []           # its ban is over when we come back
            free = 0.0
    return refusals


@pytest.mark.parametrize("window, most", [(5, 6), (10, 11), (10, 13), (15, 15), (20, 17), (30, 19), (60, 22)])
def test_one_refusal_and_then_it_passes_whatever_time_it_counts_in(window, most):
    knows = Knowledge(None, ModgudConfig(), Clock())
    knows.now = knows.clock
    assert run(knows, window, most) == 1
    refusals = []
    for day in range(1, 61):
        knows.now.now = NOON + day * DAY
        refusals.append(run(knows, window, most))
    assert refusals[:3] == [0, 0, 0] and sum(refusals) <= 5
