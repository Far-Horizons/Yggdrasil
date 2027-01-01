import asyncio
import pytest
from Bifrost.BifrostPage import Page
from Modgud.ModgudConfig import ModgudConfig
from Modgud.ModgudKnowledge import Knowledge
from Bifrost.BifrostServers import Server, Servers, retry_after


def servers(*hosts):
    return Servers({name: tuple(addresses) for name, addresses in hosts}, lambda: Server(2, 30, 3, 90))


def test_names_that_share_an_address_are_on_one_server():
    of = servers(("a", ["1", "2"]), ("b", ["3"]), ("c", ["2", "4"]), ("d", ["4"]), ("e", []), ("f", []))
    assert of.of("a") is of.of("c") is of.of("d") and of.count == 4
    assert len({id(of.of(name)) for name in "abef"}) == 4


def test_two_groups_become_one_when_a_name_is_in_both():
    of = servers(("a", ["1"]), ("b", ["2"]), ("c", ["1", "2"]))
    assert of.of("a") is of.of("b") is of.of("c") and of.count == 1


def test_an_unknown_name_is_a_server_of_its_own_and_stays_it():
    of = servers(("a", ["1"]))
    assert of.of("x") is of.of("x") and of.of("x") is not of.of("a")


class Clock:
    def __init__(self):
        self.now, self.slept = 100.0, []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def server(**settings):
    clock = Clock()
    return Server(**({"at_once": 2, "pause": 30, "max_pauses": 3, "longest_wait": 90} | settings), clock=clock, sleep=clock.sleep), clock


@pytest.mark.parametrize("retry_after, wait", [(None, 30), (5, 30), (60, 60), (90, 90)])
def test_a_pause_is_as_long_as_the_setting_or_longer_when_it_asks_for_that(retry_after, wait):
    one, clock = server()
    asyncio.run(one.wait())
    assert clock.slept == []
    one.pushed_back(clock.now, retry_after)
    asyncio.run(one.wait())
    assert clock.slept == [wait] and not one.given_up


def test_asking_for_more_than_we_wait_is_a_no():
    one, clock = server()
    one.pushed_back(clock.now, 91)
    assert one.given_up


@pytest.mark.parametrize("rest, left, given_up", [(0, 0, False), (40, 40, False), (90, 90, False), (91, 0, True)])
def test_what_never_left_because_of_a_rest_waits_for_it_and_is_no_refusal(rest, left, given_up):
    one, clock = server()
    one.heard(Page("https://www.example.com/", refused=True, rest=rest), clock.now)
    assert (one.left, one.given_up, one.pauses) == (left, given_up, 0)


def test_what_came_back_is_heard():
    one, clock = server()
    one.heard(Page("https://www.example.com/", status=429, headers={"retry-after": "60"}), clock.now)
    assert (one.left, one.pauses) == (60, 1)
    one.heard(Page("https://www.example.com/", refused=True, rest=20), clock.now)         # never shorter than it was
    one.heard(Page("https://www.example.com/", status=200), clock.now)
    assert (one.left, one.pauses) == (60, 1)


def test_several_at_the_same_time_are_one_pause():
    one, clock = server()
    for _ in range(5):
        one.pushed_back(clock.now, None)
    assert (one.pauses, one.open_from, one.given_up) == (1, 130, False)


def test_after_the_last_pause_it_is_given_up():
    one, clock = server(max_pauses=2)
    for pauses in (1, 2):
        one.pushed_back(clock.now, None)
        assert (one.pauses, one.given_up) == (pauses, False)
        asyncio.run(one.wait())
    one.pushed_back(clock.now, None)
    assert one.given_up
    none, clock = server(max_pauses=0)
    none.pushed_back(clock.now, None)
    assert none.given_up


@pytest.mark.parametrize("headers, seconds", [({}, None), ({"retry-after": "7"}, 7), ({"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}, None), ({"retry-after": "-3"}, None), ({"retry-after": "1.5"}, None)])
def test_how_long_a_busy_server_asks_us_to_wait(headers, seconds):
    assert retry_after(Page("https://www.example.com/", status=429, headers=headers)) == seconds


# --- what the same server said to another module (Gna's decision RQ15) ---

def told(tmp_path, *who, seconds=300):
    clock = Clock()
    knowledge = Knowledge(tmp_path, ModgudConfig(), clock)
    knowledge.refused(who, 0, seconds)
    return clock, lambda *hosts: Servers({name: tuple(addresses) for name, addresses in hosts}, lambda: Server(2, 30, 3, 90, clock, clock.sleep), knowledge)


@pytest.mark.parametrize("who", ["192.0.2.1", "192.0.2.2"])
def test_a_server_that_wants_a_long_rest_isnt_asked_by_anybody(tmp_path, who):
    clock, servers = told(tmp_path, who)
    of = servers(("b", ["192.0.2.1", "192.0.2.2"]), ("a", ["192.0.2.1"]), ("c", ["192.0.2.3"]))
    assert of.of("a") is of.of("b") and of.of("a").given_up and of.of("a").paused and not of.of("c").paused
    asyncio.run(of.of("a").wait())
    assert clock.slept == []            # nobody waits five minutes
    clock.now += 300
    assert not of.of("a").paused        # and after that it may be asked again


def test_a_short_rest_is_waited_for(tmp_path):
    clock, servers = told(tmp_path, "192.0.2.1", seconds=40)
    one = servers(("a", ["192.0.2.1"])).of("a")
    assert one.paused and not one.given_up
    asyncio.run(one.wait())
    assert clock.slept == [40] and not one.paused


def test_exactly_all_pauses_together_is_still_waited_for(tmp_path):
    _, servers = told(tmp_path, "192.0.2.1", seconds=90)
    assert not servers(("a", ["192.0.2.1"])).of("a").given_up


def test_a_name_without_an_address_goes_by_itself(tmp_path):
    _, servers = told(tmp_path, "a", "elsewhere")
    of = servers(("a", []), ("b", ["192.0.2.1"]))
    assert of.of("a").paused and of.of("elsewhere").paused and not of.of("b").paused and not of.of("unknown").paused


def test_the_longer_of_its_own_pause_and_the_others_counts(tmp_path):
    clock, servers = told(tmp_path, "192.0.2.1", seconds=10)
    one = servers(("a", ["192.0.2.1"])).of("a")
    one.pushed_back(clock.now, None)
    asyncio.run(one.wait())
    assert clock.slept == [30]
