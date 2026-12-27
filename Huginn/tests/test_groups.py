# How fast a target's own nameservers are asked (HuginnGroups), the queue per group, and how a question finds its way there (HuginnLookup).
# The clock is a fake one, and the engine a table; at the end a whole run with nameservers on this machine.
import asyncio
import time
import dns.message
import dns.rdatatype
import dns.rrset
import pytest
from contextlib import ExitStack
from types import SimpleNamespace
from Bifrost.BifrostGate import IN_SCOPE, Gate, ThirdParty
from Heimdall.HeimdallDecision import Rules
from Huginn import HuginnResolver as resolver_module
from Huginn.HuginnConfig import HuginnConfig
from Huginn.HuginnEngine import EngineResult, HuginnEngine, Outcome
from Huginn.HuginnGroups import FIRST_LOOK, Group, Groups, Lanes
from Huginn.HuginnLookup import Lookups
from Huginn.HuginnPacer import Pacer
from Huginn.HuginnReport import RunReport
from Huginn.HuginnResolver import HuginnResolver
from Huginn.HuginnResults import ResolverResult, StopReason
from Huginn.HuginnTrusted import TrustedResolvers
from Huginn.HuginnZones import Zone, Zones
from Huginn.tests.nameserver import Nameserver, PublicResolver

A, AAAA, CNAME = dns.rdatatype.A, dns.rdatatype.AAAA, dns.rdatatype.CNAME
ONE, TWO = "192.0.2.1", "192.0.2.2"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds
        await asyncio.sleep(0)


# --- the speed ---

def make_group(addresses=(ONE, TWO), max_rate=200, start_rate=25, **settings):
    clock, told = Clock(), []
    group = Group(max_rate, start_rate, clock=clock, sleep=clock.sleep, report=told.append, **settings)
    group.join("example.com", addresses)
    return group, clock, told


def good(server=ONE, seconds=0.2, outcome=Outcome.NXDOMAIN, cut=False):
    return EngineResult(outcome, None, server, cut=cut, seconds=seconds)


def silence(server=ONE):
    return EngineResult(Outcome.TIMEOUT, None, server)


def go_on(group, seconds, answer=lambda at: good()):
    # asks as fast as the group lets it, for this long; every answer is there at once
    async def ask():
        end, at = group.clock.now + seconds, 0
        while group.clock.now < end:
            turn = await group.turn()
            result = answer(at)
            result.server = group.server("example.com") if group.directly else ""
            group.record(result, turn)
            at += 1
        return at
    return asyncio.run(ask())


def test_it_starts_slowly_and_climbs_to_the_most_and_no_further():
    group, _, told = make_group()
    assert group.pacer.rate == 25 and 240 <= go_on(group, 10) <= 260
    go_on(group, 300)
    assert group.pacer.rate == 200 and group.pacer.rate_history == [25, 45, 65, 85, 105, 125, 145, 165, 185, 200]
    assert told[0].startswith("nameservers of example.com: speeding up") and go_on(group, 10) <= 2010


@pytest.mark.parametrize("trouble", [lambda: silence(), lambda: good(outcome=Outcome.FAILED), lambda: good(cut=True), lambda: good(seconds=0.41)])
def test_the_first_trouble_halves_the_speed(trouble):
    group, _, _ = make_group()
    go_on(group, 60)
    go_on(group, 25, lambda at: trouble() if at % 16 == 0 else good())      # 6%, in at least one whole window
    assert any(later == earlier / 2 for earlier, later in zip(group.pacer.rate_history, group.pacer.rate_history[1:]))


@pytest.mark.parametrize("answer", [lambda at: silence() if at % 50 == 0 else good(), lambda at: good(seconds=0.39)])
def test_a_lost_packet_now_and_then_or_a_little_later_is_no_trouble(answer):
    group, _, _ = make_group()
    go_on(group, 60)
    go_on(group, 100, answer)
    assert group.pacer.rate == 200


def test_a_nameserver_close_by_isnt_slow_because_of_a_few_milliseconds():
    group, _, _ = make_group()
    go_on(group, 60, lambda at: good(seconds=0.002))
    go_on(group, 200, lambda at: good(seconds=0.04))
    assert group.pacer.rate == 200


@pytest.mark.parametrize("wrong", [silence, lambda: good(outcome=Outcome.FAILED)])
def test_what_is_lost_at_the_start_is_usual_there(wrong):
    # one in ten questions is about a broken corner of the zone, however slowly it is asked
    group, _, _ = make_group()
    go_on(group, 200, lambda at: wrong() if at % 10 == 0 else good())
    assert all(later > earlier for earlier, later in zip(group.pacer.rate_history, group.pacer.rate_history[1:])) and group.pacer.rate == 200
    go_on(group, 30, lambda at: wrong() if at % 5 == 0 else good())         # but twice as much is not
    assert group.pacer.rate < 200


def test_what_is_usual_is_known_after_the_first_questions():
    group, _, _ = make_group()
    for _ in range(FIRST_LOOK - 1):
        group.record(good(), 0)
    assert group.usual is None
    group.record(good(), 0)
    assert group.usual == 0.2 and group.first == []


def test_after_trouble_it_stays_below_that_speed_for_a_while():
    # a nameserver that drops everything above 100 per second: once is enough to know
    def limited(at):
        return silence() if group.pacer.rate > 100 else good()
    group, clock, told = make_group()
    go_on(group, 300, limited)
    assert max(group.pacer.rate_history) == 105 and group.pacer.rate == 85 and group.pacer.rate_history.count(105) == 1
    assert "were unanswered, refused, cut short or slow" in next(line for line in told if "slowing" in line)
    go_on(group, 200, limited)          # after five minutes it tries again, and learns the same
    assert group.pacer.rate_history.count(105) == 2
    clock.now += 300
    go_on(group, 300)                   # was it something else, then it gets there after all
    assert group.pacer.rate == 200


def test_trouble_at_the_start_leaves_it_the_speed_of_the_start():
    group, _, _ = make_group()
    go_on(group, 5)
    group.pacer.slow_down_share = 0.05
    go_on(group, 15, lambda at: silence())
    assert group.pacer.rate < 25 and group.pacer.max_rate == 25


def test_a_retry_counts_but_isnt_judged():
    group, _, _ = make_group()
    for _ in range(100):
        group.record(good(outcome=Outcome.FAILED), 0, judge=False)
    assert (group.asked, group.unanswered, group.usual, group.pacer.window) == (100, 100, None, [])


def test_a_question_that_was_never_sent_doesnt_count():
    group, _, _ = make_group()
    group.record(EngineResult(Outcome.REFUSED, None, ONE), 0)
    assert group.asked == 0


def test_a_referral_is_an_answer():
    group, _, _ = make_group()
    group.record(good(outcome=Outcome.REFERRAL), 0)
    assert (group.asked, group.unanswered, group.pacer.window) == (1, 0, [True])


# --- one that is gone, and all of them ---

def fall_silent(group, clock, server, times, seconds):
    # spread over just more than that many seconds: adding up fractions comes out a little short
    for at in range(times):
        if at:
            clock.now += (seconds + 0.001) / (times - 1)
        group.record(silence(server), 0, judge=False)


def test_one_that_says_nothing_any_more_is_left_alone():
    group, clock, told = make_group()
    fall_silent(group, clock, ONE, 20, 30)
    assert group.addresses == [TWO] and group.directly and {group.server("example.com", at) for at in range(9)} == {TWO}
    assert told == ["nameservers of example.com: 192.0.2.1 doesn't give an answer any more, and is left alone"]
    group.record(silence(ONE), 0)       # a late one of its own changes nothing
    assert group.addresses == [TWO] and group.directly


@pytest.mark.parametrize("times, seconds", [(19, 60), (200, 29)])
def test_a_moment_of_silence_isnt_enough(times, seconds):
    group, clock, _ = make_group()
    fall_silent(group, clock, ONE, times, seconds)
    assert group.addresses == [ONE, TWO]


def test_what_still_comes_in_of_one_that_is_left_alone_isnt_judged():
    group, clock, _ = make_group()
    fall_silent(group, clock, ONE, 20, 30)
    for _ in range(100):
        group.record(silence(ONE), 0)
    assert group.pacer.window == [] and group.first == [] and group.asked == 120


def test_an_answer_ends_the_silence():
    group, clock, _ = make_group()
    fall_silent(group, clock, ONE, 19, 60)
    group.record(good(ONE), 0)
    clock.now += 1
    fall_silent(group, clock, ONE, 19, 29)
    assert group.addresses == [ONE, TWO]


def test_when_nobody_answers_any_more_it_goes_back_to_the_resolvers_slowly():
    group, clock, told = make_group([ONE])
    go_on(group, 120)
    assert group.pacer.rate == 200
    fall_silent(group, clock, ONE, 20, 30)
    assert not group.directly and group.why == "they don't give an answer any more" and group.pacer.rate == 25 and group.addresses == [ONE]
    assert told[-1] == "nameservers of example.com: they don't give an answer any more. From here on through the resolvers, at most 25 per second"
    before = len(told)
    fall_silent(group, clock, ONE, 50, 60)
    for _ in range(50):         # what was still on its way: about the time before
        clock.now += 1
        group.record(silence(ONE), group.pacer.rate_changes)
    go_on(group, 100)
    assert group.pacer.rate == 25 and len(told) == before


@pytest.mark.parametrize("one_in", [2, 3, 4])
def test_one_that_answers_everything_with_an_error_doesnt_keep_the_others_slow(one_in):
    addresses = [f"192.0.2.{at + 1}" for at in range(one_in)]
    group, _, told = make_group(addresses)

    def answer(at):
        return good()
    record = group.record
    group.record = lambda result, turn: record(result if result.server != ONE else good(ONE, outcome=Outcome.FAILED), turn)
    go_on(group, 300, answer)
    assert group.addresses == addresses[1:] and group.directly and group.pacer.rate == 200 and any("left alone" in line for line in told)
    assert group.pacer.slow_down_share == 0.05          # and what was usual with that one isn't any more


@pytest.mark.parametrize("one_in", [3, 8, 12])
def test_it_never_goes_on_forever_at_a_crawl(one_in):
    # from some moment on this share goes wrong, at whichever one is asked: at one question per second a run would never end
    group, _, _ = make_group(forget_seconds=0)
    go_on(group, 60)
    go_on(group, 600, lambda at: silence() if at % one_in == 0 else good())
    assert not group.directly and "however slowly" in group.why and group.pacer.rate == group.pacer.max_rate == 25


def test_when_the_trouble_is_over_it_climbs_again_also_with_a_little_loss():
    group, _, _ = make_group()
    go_on(group, 60)
    go_on(group, 40, lambda at: silence() if at % 8 == 0 else good())
    slow = group.pacer.rate
    go_on(group, 150, lambda at: silence() if at % 28 == 0 else good())     # 3.6%: too much to go above the start, too little to be trouble
    assert slow < 25 <= group.pacer.rate


@pytest.mark.parametrize("usual", [True, False])
def test_answers_that_are_always_long_are_no_trouble(usual):
    # a signed zone can have a proof with every answer that doesn't fit in one packet; over TCP it is fine
    group, _, _ = make_group()
    go_on(group, 60, lambda at: good(cut=usual))
    go_on(group, 100, lambda at: good(cut=True))
    assert (group.directly and group.pacer.rate == 200) if usual else group.pacer.rate < 100


def test_when_most_goes_wrong_from_the_start_it_looks_once_more_and_then_goes_back():
    group, clock, _ = make_group()
    go_on(group, 4, lambda at: silence() if at % 3 else good())
    assert group.directly and group.usual is None               # a moment without wifi
    go_on(group, 60, lambda at: silence() if at % 3 else good())
    assert not group.directly and group.why == "most questions go wrong, also slowly"


def test_when_most_is_refused_however_slowly_it_goes_back_too():
    group, _, _ = make_group(forget_seconds=0)
    go_on(group, 60)
    go_on(group, 400, lambda at: good(outcome=Outcome.FAILED))
    assert not group.directly and group.why and group.pacer.rate == group.pacer.max_rate == 25


def test_who_waits_at_a_crawl_doesnt_have_to_when_it_goes_back():
    # in real time: a fake clock moves on for everybody at once
    group = Group(1, 1)
    group.join("example.com", [ONE])
    group.start_rate = 100

    async def scenario():
        waiting = [asyncio.create_task(group.turn()) for _ in range(6)]
        await asyncio.sleep(0.01)
        group._give_up("a reason")
        await asyncio.wait_for(asyncio.gather(*waiting), 1.5)       # at 1 per second the last one would have waited 5 seconds
    asyncio.run(scenario())
    assert group.pacer.max_rate == group.pacer.rate == 100


def test_a_retry_goes_to_another_one():
    group, _, _ = make_group()
    first = group.server("example.com", 0)
    assert group.server("example.com", 0) != first
    group.next = 0
    assert group.server("example.com", 1) != first


def test_the_start_is_never_above_the_most():
    group, _, _ = make_group(max_rate=10)
    assert (group.pacer.rate, group.start_rate) == (10, 10)


# --- groups ---

def make_groups(*zones):
    found = Zones(ask=None, companies=[], public=None)
    found.zones = {zone.name: zone for zone in zones}
    return Groups(found, max_rate=200, start_rate=25)


def test_domains_with_the_same_nameservers_are_one_group():
    groups = make_groups(Zone("a.test", (), (ONE, TWO)), Zone("b.test", (), (TWO, ONE)), Zone("c.test", (), (TWO, ONE)), Zone("e.test", (), (), "at a company"))
    first = groups.of("www.a.test")
    assert first.name == "a.test" and groups.of("x.b.test") is first is groups.of("b.test") and first.name == "a.test and b.test"
    assert groups.of("c.test") is first and first.name == "a.test and b.test and 1 more"
    assert groups.of("e.test") is None and groups.of("f.test") is None and len(groups.groups) == 1


def test_an_address_is_only_ever_in_one_group():
    # otherwise it would get the speed of both. A lost packet at the start is enough to make {one, two} of one domain and {one} of the other
    groups = make_groups(Zone("a.test", (), (ONE,)), Zone("b.test", (), (TWO, ONE)), Zone("c.test", (), ("192.0.2.3",)), Zone("d.test", (), ("192.0.2.3", TWO)))
    first = groups.of("a.test")
    assert groups.of("b.test") is first and first.servers("a.test") == [ONE] and first.servers("b.test") == [TWO, ONE]      # and nobody is asked about a zone it doesn't have
    other = groups.of("c.test")
    assert other is not first and groups.of("d.test") is other and other.servers("d.test") == ["192.0.2.3"] and [groups.at(each) for each in (ONE, TWO, "192.0.2.3", "192.0.2.4")] == [first, first, other, None]
    first.addresses.remove(ONE)
    assert first.servers("a.test") == [] and first.servers("b.test") == [TWO]


def test_every_group_has_a_queue_of_its_own():
    groups = make_groups(Zone("a.test", (), (ONE,)), Zone("b.test", (), (TWO,)))
    lanes, started = Lanes(groups), []

    async def scenario():
        lanes.put_nowait(SimpleNamespace(name="1.a.test"))
        lanes.start(lambda lane, group: started.append(group))
        for name in ("2.a.test", "1.b.test", "1.c.test", "2.b.test"):
            lanes.put_nowait(SimpleNamespace(name=name))
        waiting = {group: [(await lane.get()).name for _ in range(lane.qsize())] for group, lane in lanes.lanes.items()}
        done = asyncio.create_task(lanes.join())
        lane = lanes.lanes[None]
        for left in (4, 3, 2, 1):
            lane.task_done()
            await asyncio.sleep(0)
            assert not done.done() and lanes.unfinished == left
        lane.put_nowait(SimpleNamespace(name="3.a.test"))           # what a worker puts back goes where it belongs
        lane.task_done()
        lane.task_done()
        await done
        return waiting
    waiting = asyncio.run(scenario())
    first, second = groups.of("a.test"), groups.of("b.test")
    assert waiting == {first: ["1.a.test", "2.a.test"], second: ["1.b.test", "2.b.test"], None: ["1.c.test"]}
    assert started == [first, second, None] and lanes.lanes[first].qsize() == 1


def test_the_names_are_split_in_their_order():
    groups = make_groups(Zone("a.test", (), (ONE,)))
    names = ["2.a.test", "x.b.test", "1.a.test", "a.b.test"]
    split = asyncio.run(Lanes(groups).split(names))
    assert split == {groups.of("a.test"): ["2.a.test", "1.a.test"], None: ["x.b.test", "a.b.test"]}
    assert asyncio.run(Lanes().split(names)) == {None: names}


# --- the way a question goes ---

OWN = Zone("example.com", ("ns1.example.com",), (ONE,))


def message(*records, soa=None):
    answer = dns.message.make_response(dns.message.make_query("x.example.com", "A"))
    answer.answer = [dns.rrset.from_text(owner + ".", 60, "IN", kind, value + "." if kind == "CNAME" else value) for owner, kind, value in records]
    if soa:
        answer.authority.append(dns.rrset.from_text(soa + ".", 60, "IN", "SOA", "ns.invalid. admin.invalid. 1 2 3 4 5"))
    return answer


class Table:
    """The engine: what each server says. plan: (name, server or "direct") -> an outcome, a message, or a list with one for every time it is asked."""
    pool = None

    def __init__(self, plan):
        self.plan, self.asked, self.reasons = plan, [], []

    async def query(self, name, rtype, attempt=0, server=None, besides=None, reason=IN_SCOPE, direct=False, before_tcp=None):
        who = "direct" if direct else server
        self.asked.append((name, who))
        self.reasons.append(reason)
        await asyncio.sleep(0)
        said = self.plan.get((name, who), Outcome.NXDOMAIN)
        if isinstance(said, list):
            said = said.pop(0) if len(said) > 1 else said[0]
        if isinstance(said, Exception):
            raise said
        if isinstance(said, EngineResult):
            return said
        if isinstance(said, Outcome):
            return EngineResult(said, message() if said == Outcome.NOERROR else None, server or "", seconds=0.1)
        return EngineResult(Outcome.NXDOMAIN if said.rcode() else Outcome.NOERROR, said, server or "", seconds=0.1)


T = "192.0.2.99"        # the trusted resolver


def make_lookups(plan, *zones, companies=()):
    lookups = Lookups(Table(plan), [A, AAAA])
    lookups.trusted = TrustedResolvers([T], 1_000_000)
    pacer = Pacer(1_000_000, 1, report=lambda text: None)
    lookups.pacer = pacer

    async def ask(name, rtype, because_of, server=None):
        return await lookups.ask_about_zone(pacer, name, rtype, because_of, server)
    found = Zones(ask, companies, public=lambda address: True)
    found.zones = {zone.name: zone for zone in zones or [OWN]}
    lookups.groups = Groups(found, max_rate=1_000_000, start_rate=1_000_000)
    return lookups


def look_up(lookups, name="x.example.com", rtypes=(A,), **how):
    return asyncio.run(lookups.lookup(name, list(rtypes), lookups.pacer, **how))


def test_a_name_goes_to_its_own_nameserver_and_nobody_else():
    lookups = make_lookups({("x.example.com", "direct"): message(("x.example.com", "A", "192.0.2.7"))})
    found, gone = look_up(lookups, rtypes=(A, AAAA)), look_up(lookups, "y.example.com")
    assert [record.value for record in found.records] == ["192.0.2.7"] and found.answered_types == [A, AAAA] and gone.nxdomain
    assert found.straight_from_trusted and gone.straight_from_trusted and gone.denied_by is None and not found.claimed_by        # so nothing is confirmed
    assert lookups.engine.asked == [("x.example.com", "direct")] * 2 + [("y.example.com", "direct")]


def test_other_names_go_as_before():
    lookups = make_lookups({})
    look_up(lookups, "x.example.org", trusted=True)
    look_up(lookups, "x.example.org")
    assert lookups.engine.asked == [("x.example.org", T), ("x.example.org", None)]


def test_a_wildcard_probe_is_asked_there_too():
    lookups = make_lookups({})
    look_up(lookups, trusted=True)
    assert lookups.engine.asked == [("x.example.com", "direct")]


def test_what_it_keeps_failing_is_asked_at_a_trusted_resolver():
    lookups = make_lookups({("x.example.com", "direct"): Outcome.TIMEOUT})
    results = [look_up(lookups, attempt=attempt) for attempt in range(3)]
    assert [result.failed_types for result in results] == [[A], [A], []] and results[2].nxdomain and results[2].straight_from_trusted
    assert lookups.engine.asked == [("x.example.com", "direct")] * 2 + [("x.example.com", T)]


def test_back_at_the_resolvers_it_still_waits_for_the_groups_turn():
    lookups = make_lookups({})
    group = lookups.groups.of("x.example.com")
    group._give_up("a reason")
    turns = []

    async def turn():
        turns.append(1)
        return 0
    group.turn = turn
    look_up(lookups)
    assert lookups.engine.asked == [("x.example.com", None)] and turns == [1] and group.asked == 0


def test_the_runs_pacer_counts_but_doesnt_judge_what_a_nameserver_does():
    lookups = make_lookups({("x.example.com", "direct"): Outcome.TIMEOUT})
    look_up(lookups)
    group = lookups.groups.of("x.example.com")
    assert (lookups.pacer.lookups, lookups.pacer.unanswered, lookups.pacer.window) == (1, 1, []) and group.pacer.window == [False]
    look_up(lookups, attempt=1)
    look_up(lookups, unreachable=True)
    look_up(lookups, again=True)
    assert group.pacer.window == [False] and group.asked == 4       # a retry, or a silent corner of the zone: the group doesn't slow down for it
    look_up(lookups, "y.example.com", unreachable=True)
    assert group.pacer.window == [False, True]                      # an answer always counts


def test_where_a_cname_leaves_the_zone_a_trusted_resolver_goes_on():
    lookups = make_lookups({("x.example.com", "direct"): message(("x.example.com", "CNAME", "shop.provider.test")), ("shop.provider.test", T): message(("shop.provider.test", "A", "192.0.2.8"))})
    result = look_up(lookups, rtypes=(A,))
    assert [(record.owner, record.value) for record in result.records] == [("x.example.com", "shop.provider.test"), ("shop.provider.test", "192.0.2.8")]
    assert result.answered_types == [A] and result.straight_from_trusted and lookups.engine.asked == [("x.example.com", "direct"), ("shop.provider.test", T)]
    assert lookups.engine.reasons == [IN_SCOPE, ThirdParty("x.example.com")]


def test_a_cname_to_a_name_that_doesnt_exist_is_dangling():
    lookups = make_lookups({("x.example.com", "direct"): message(("x.example.com", "CNAME", "gone.provider.test"))})
    result = look_up(lookups)
    assert result.dangling_target == "gone.provider.test" and [record.value for record in result.records] == ["gone.provider.test"]


def test_the_same_target_is_asked_about_once():
    # below pages.8451.com every guess leads to the same one
    names = [f"{at}.example.com" for at in range(30)]
    plan = {(name, "direct"): message((name, "CNAME", "pages.provider.test")) for name in names} | {("pages.provider.test", T): message(("pages.provider.test", "A", "192.0.2.8"))}
    lookups = make_lookups(plan)

    async def scenario():
        return await asyncio.gather(*[lookups.lookup(name, [A], lookups.pacer) for name in names])
    results = asyncio.run(scenario())
    assert all(result.answered_types == [A] and len(result.records) == 2 for result in results) and lookups.engine.asked.count(("pages.provider.test", T)) == 1


def test_a_target_nobody_answers_for_is_asked_again_the_next_time():
    plan = {(f"{at}.example.com", "direct"): message((f"{at}.example.com", "CNAME", "slow.provider.test")) for at in range(2)}
    lookups = make_lookups(plan | {("slow.provider.test", T): [Outcome.FAILED, message(("slow.provider.test", "A", "192.0.2.8"))]})

    async def scenario():
        return [await lookups.lookup(f"{at}.example.com", [A], lookups.pacer) for at in range(2)]
    first, second = asyncio.run(scenario())
    assert first.failed_types == [A] and [record.value for record in first.records] == ["slow.provider.test"] and second.answered_types == [A]


def test_a_cname_that_leads_nowhere_on_purpose_is_a_name_without_an_address():
    lookups = make_lookups({("x.example.com", "direct"): message(("x.example.com", "CNAME", ""))})
    result = look_up(lookups)
    assert (result.answered_types, result.dangling_target, len(lookups.engine.asked)) == ([A], None, 1)


def test_a_target_with_odd_characters_is_left_to_a_resolver():
    whole = message(("x.example.com", "CNAME", "my\\032shop.provider.test"), ("my\\032shop.provider.test", "A", "192.0.2.8"))
    lookups = make_lookups({("x.example.com", "direct"): message(("x.example.com", "CNAME", "my\\032shop.provider.test")), ("x.example.com", T): whole})
    result = look_up(lookups)
    assert result.answered_types == [A] and "192.0.2.8" in [record.value for record in result.records] and lookups.engine.asked == [("x.example.com", "direct"), ("x.example.com", T)]


def test_a_mistake_while_following_is_for_one_name_only():
    plan = {(f"{at}.example.com", "direct"): message((f"{at}.example.com", "CNAME", "odd.provider.test")) for at in range(2)}
    lookups = make_lookups(plan | {("odd.provider.test", T): [ValueError("a bug"), message(("odd.provider.test", "A", "192.0.2.8"))]})

    async def scenario():
        with pytest.raises(ValueError):
            await lookups.lookup("0.example.com", [A], lookups.pacer)
        return await lookups.lookup("1.example.com", [A], lookups.pacer)
    assert asyncio.run(scenario()).answered_types == [A]


def test_the_target_of_a_cname_waits_for_the_turn_of_its_own_nameservers():
    plan = {("x.example.com", "direct"): message(("x.example.com", "CNAME", "y.example.org")), ("y.example.org", T): message(("y.example.org", "A", "192.0.2.8"))}
    lookups = make_lookups(plan, OWN, Zone("example.org", (), (TWO,)))
    look_up(lookups)
    assert [len(lookups.groups.of(name).pacer.started) for name in ("x.example.com", "x.example.org")] == [1, 1]


def test_back_at_the_resolvers_every_question_waits_for_the_groups_turn():
    # the pool fails, then a trusted one, then another: three questions, and the nameservers get all three
    lookups = make_lookups({("x.example.com", None): Outcome.FAILED, ("x.example.com", T): Outcome.FAILED, ("x.example.com", "192.0.2.98"): Outcome.NXDOMAIN})
    lookups.trusted = TrustedResolvers([T, "192.0.2.98"], 1_000_000)
    lookups.engine.pool = SimpleNamespace(active=[1], refill=lambda: None, at_fault=lambda result: None)
    group = lookups.groups.of("x.example.com")
    group._give_up("a reason")
    assert look_up(lookups).nxdomain and len(lookups.engine.asked) == 3 == len(group.pacer.started)


def test_a_question_about_another_zone_at_the_same_address_waits_for_a_turn_too():
    lookups = make_lookups({("other.example.com", "direct"): Outcome.NOERROR})
    group = lookups.groups.of("x.example.com")
    asyncio.run(lookups.ask_about_zone(lookups.pacer, "other.example.com", dns.rdatatype.SOA, "x.example.com", ONE))
    asyncio.run(lookups.ask_about_zone(lookups.pacer, "other.example.com", dns.rdatatype.SOA, "x.example.com", TWO))
    assert len(group.pacer.started) == 1


def test_a_cname_within_the_zone_needs_nobody_else():
    nothing_more = message(("x.example.com", "CNAME", "y.example.com"), soa="example.com")
    whole = message(("x.example.com", "CNAME", "y.example.com"), ("y.example.com", "A", "192.0.2.7"))
    gone = message(("x.example.com", "CNAME", "y.example.com"), soa="example.com")
    gone.set_rcode(3)
    for said, dangling in ((nothing_more, None), (whole, None), (gone, "y.example.com")):
        lookups = make_lookups({("x.example.com", "direct"): said})
        assert look_up(lookups).dangling_target == dangling and lookups.engine.asked == [("x.example.com", "direct")]


def test_its_word_about_the_end_only_counts_in_its_own_zone_and_when_it_says_so():
    elsewhere = message(("x.example.com", "CNAME", "y.example.org"), soa="example.org")     # an old copy of somebody else's zone
    elsewhere.set_rcode(3)
    handed_over = message(("x.example.com", "CNAME", "y.idp.example.com"))                 # a part that others have: it just stops
    for said, target in ((elsewhere, "y.example.org"), (handed_over, "y.idp.example.com")):
        lookups = make_lookups({("x.example.com", "direct"): said, (target, T): message((target, "A", "192.0.2.8"))})
        assert look_up(lookups).answered_types == [A] and lookups.engine.asked[1] == (target, T)


def test_the_cname_question_itself_needs_nothing_more():
    lookups = make_lookups({("x.example.com", "direct"): message(("x.example.com", "CNAME", "shop.provider.test"))})
    assert look_up(lookups, rtypes=(CNAME,)).answered_types == [CNAME] and len(lookups.engine.asked) == 1


# --- a part of the zone that others have ---

def handed_to(part, *nameservers):
    return EngineResult(Outcome.REFERRAL, None, ONE, referral=(part, list(nameservers)), seconds=0.1)


def test_a_part_at_a_company_goes_through_the_resolvers():
    lookups = make_lookups({("x.idp.example.com", "direct"): handed_to("idp.example.com", "ns1.big.test")}, companies=["big.test"])
    assert look_up(lookups, "x.idp.example.com").nxdomain
    assert lookups.engine.asked == [("x.idp.example.com", "direct"), ("x.idp.example.com", None)]
    look_up(lookups, "y.idp.example.com")
    assert lookups.engine.asked[2:] == [("y.idp.example.com", None)]           # known from here on
    assert lookups.groups.of("x.example.com").unanswered == 0                   # and no fault of the nameserver that said so


def test_a_part_with_nameservers_of_its_own_is_asked_there():
    plan = {("x.idp.example.com", "direct"): [handed_to("idp.example.com", "ns.idp.example.com"), message(("x.idp.example.com", "A", "192.0.2.7"))],
            ("ns.idp.example.com", T): message(("ns.idp.example.com", "A", TWO)), ("idp.example.com", "direct"): Outcome.NOERROR}
    lookups = make_lookups(plan)
    assert look_up(lookups, "x.idp.example.com").answered_types == [A]
    assert lookups.groups.of("x.idp.example.com").addresses == [TWO] and lookups.groups.of("x.example.com").addresses == [ONE]


@pytest.mark.parametrize("part", ["", "com", "example.com", "example.org", "other.example.com"])
def test_a_referral_that_doesnt_lead_down_to_the_name_is_a_failure(part):
    lookups = make_lookups({("x.idp.example.com", "direct"): handed_to(part, "ns1.big.test")}, companies=["big.test"])
    assert look_up(lookups, "x.idp.example.com").failed_types == [A] and len(lookups.engine.asked) == 1 and list(lookups.groups.zones.zones) == ["example.com"]


def test_a_referral_that_comes_after_the_part_is_known_is_a_referral_still():
    lookups = make_lookups({("x.idp.example.com", "direct"): handed_to("idp.example.com", "ns1.big.test")}, companies=["big.test"])
    query = lookups.engine.query

    async def slow_query(name, *more, **how):
        result = await query(name, *more, **how)
        if how.get("direct"):       # another name below it was first
            await lookups.groups.zones.add("idp.example.com", ["ns1.big.test"], name)
        return result
    lookups.engine.query = slow_query
    assert look_up(lookups, "x.idp.example.com").nxdomain


def test_nameservers_given_up_while_a_name_waits_arent_asked():
    plan = {("x.idp.example.com", "direct"): handed_to("idp.example.com", "ns.idp.example.com"), ("ns.idp.example.com", T): message(("ns.idp.example.com", "A", TWO)), ("idp.example.com", "direct"): Outcome.NOERROR}
    lookups = make_lookups(plan)
    place = lookups.groups._place

    def placed(zone):
        group = place(zone)
        if zone.name == "idp.example.com":
            wait = group.turn

            async def turn():
                group._give_up("a reason")
                return await wait()
            group.turn = turn
        return group
    lookups.groups._place = placed
    assert look_up(lookups, "x.idp.example.com").nxdomain and lookups.engine.asked[-1] == ("x.idp.example.com", None)


def test_many_names_below_a_new_part_find_out_about_it_once():
    names = [f"{at}.idp.example.com" for at in range(20)]
    plan = {(name, "direct"): handed_to("idp.example.com", "ns.idp.example.com") for name in names}
    lookups = make_lookups(plan)

    async def scenario():
        await asyncio.gather(*[lookups.lookup(name, [A], lookups.pacer) for name in names])
    asyncio.run(scenario())
    assert lookups.engine.asked.count(("ns.idp.example.com", T)) == 1


def test_a_lost_packet_doesnt_decide_about_a_nameserver():
    lookups = make_lookups({("example.com", "direct"): [Outcome.TIMEOUT, Outcome.NOERROR]})
    result = asyncio.run(lookups.ask_about_zone(lookups.pacer, "example.com", dns.rdatatype.SOA, "x.example.com", ONE))
    assert result.outcome == Outcome.NOERROR and len(lookups.engine.asked) == 2 and lookups.engine.reasons == [ThirdParty("x.example.com")] * 2
    assert (lookups.pacer.lookups, lookups.pacer.window) == (2, [])


# --- a whole run, with nameservers on this machine ---

WORLD = {"own.example.net": {"NS": ["ns1.own.example.net.", "ns2.own.example.net."]}, "ns1.own.example.net": {"A": ["127.0.0.3"]}, "ns2.own.example.net": {"A": ["127.0.0.4"]},
         "cloud.example.org": {"NS": ["rose.big.test."]}, "a.cloud.example.org": {"A": ["192.0.2.20"]}, "shop.provider.test": {"A": ["192.0.2.30"]}}
OWN_RECORDS = {"www.own.example.net": {"A": ["192.0.2.10"]}, "shop.own.example.net": {"CNAME": ["shop.provider.test"]}, "old.own.example.net": {"CNAME": ["gone.provider.test"]}, "a.b.own.example.net": {"A": ["192.0.2.11"]}}


def whole_run(tmp_path, names, input_names=(), spoil=lambda name, rate: None, before=lambda resolver: None, after=lambda resolver: None, resolvers_spoil=lambda name, rate: None, **settings):
    listed = tmp_path / "resolvers.txt"
    listed.write_text("127.0.0.2\n")
    with ExitStack() as stack:
        trusted = stack.enter_context(PublicResolver(WORLD | OWN_RECORDS, spoil=resolvers_spoil))
        pool = stack.enter_context(PublicResolver(WORLD | OWN_RECORDS, host="127.0.0.2", port=trusted.port))
        own = [stack.enter_context(Nameserver("own.example.net", OWN_RECORDS, host=host, port=trusted.port, spoil=spoil)) for host in ("127.0.0.3", "127.0.0.4")]
        resolver = HuginnResolver(HuginnConfig(**{"scope": ["own.example.net", "*.own.example.net", "*.cloud.example.org"], "resolvers_path": listed, "trusted_resolvers": ["127.0.0.1"], "network_check": False,
                                                  "resolver_rate": 100_000, "per_resolver_rate": 100_000, "trusted_rate": 100_000, "nameserver_rate": 100_000, "nameserver_start_rate": 100_000,
                                                  "resolver_workers": 20, "resolver_timeout": 0.3, "dns_companies": ["big.test"], **settings}))
        resolver.engine.port, resolver.retry_cooldown, resolver.on_the_internet = trusted.port, 0, lambda address: True
        before(resolver)
        result = resolver.resolve_all(names, input_names=input_names)
        after(resolver)
    return result, trusted, pool, own


GUESSES = [f"n{at}.own.example.net" for at in range(40)] + ["www.own.example.net", "shop.own.example.net", "old.own.example.net", "a.b.own.example.net", "b.own.example.net"] + [f"n{at}.cloud.example.org" for at in range(20)] + ["a.cloud.example.org"]


def test_a_run_asks_a_domains_own_nameservers_and_the_rest_through_the_pool(tmp_path, capsys):
    result, trusted, pool, own = whole_run(tmp_path, GUESSES)
    assert sorted(found.name for found in result.resolved) == ["a.b.own.example.net", "a.cloud.example.org", "shop.own.example.net", "www.own.example.net"] and result.complete
    assert [(found.name, found.target) for found in result.dangling] == [("old.own.example.net", "gone.provider.test")] and [found.name for found in result.exist_without_ip] == ["b.own.example.net"]
    asked = {name for server in own for name, _ in server.asked}
    assert set(GUESSES[:45]) <= asked and not any(name.endswith("cloud.example.org") for name in asked) and all(server.asked for server in own)
    # the pool heard nothing about the domain with its own, and the trusted resolver only who its nameservers are
    assert not any(name.endswith("own.example.net") for name, _ in pool.asked)
    assert {name for name, _ in trusted.asked if name.endswith("own.example.net")} == {"own.example.net", "ns1.own.example.net", "ns2.own.example.net"}
    err = capsys.readouterr().err
    assert "own.example.net: asked at its own nameservers (ns1.own.example.net, ns2.own.example.net)" in err and "cloud.example.org: through the resolvers (at big.test)" in err


def test_a_name_whose_cname_leads_where_nobody_answers_still_exists(tmp_path):
    result, *_ = whole_run(tmp_path, ["shop.own.example.net", "nope.own.example.net"], resolvers_spoil=lambda name, rate: "refused" if name.startswith("shop.") else None)
    assert [(found.name, [record.value for record in found.records]) for found in result.exist_without_ip] == [("shop.own.example.net", ["shop.provider.test"])]
    assert {failed.name for failed in result.failed} == {"shop.own.example.net"}


def test_a_run_starts_without_what_an_earlier_one_knew(tmp_path):
    def before(resolver):
        resolver.lookups.followed.tasks[("shop.provider.test", A)] = "an answer of last week"
    left = []
    result, *_ = whole_run(tmp_path, ["shop.own.example.net"], before=before, after=lambda resolver: left.append(resolver.lookups.groups))
    assert [found.name for found in result.resolved] == ["shop.own.example.net"] and left == [None]


def test_a_stop_while_the_nameservers_are_looked_up_ends_it_at_once(tmp_path):
    stops = []

    def before(resolver):
        catch = resolver._catch_stop_signals

        def caught(stop, display):
            loop = asyncio.get_running_loop()       # the nameserver is a thread of its own
            stops.append(lambda: loop.call_soon_threadsafe(stop.request, StopReason.INTERRUPTED))
            return catch(stop, display)
        resolver._catch_stop_signals = caught

    def spoil(name, rate):          # the first question about a nameserver: from here on nobody answers
        if name.startswith("ns1.") or name.startswith("ns2."):
            stops[0]()
            return "silent"
        return None
    started = time.monotonic()
    result, _, pool, own = whole_run(tmp_path, GUESSES, before=before, resolvers_spoil=spoil, resolver_timeout=5)
    assert result.stop_reason == StopReason.INTERRUPTED and result.unchecked == len(GUESSES) and own[0].asked == [] and time.monotonic() - started < 4


def test_at_the_end_nothing_is_asked_any_more(tmp_path):
    order = []

    def before(resolver):
        stop, close = resolver.lookups.stop, resolver.engine.close

        async def stopped():
            order.append("questions")
            await stop()

        async def closed():
            order.append("sockets")
            await close()
        resolver.lookups.stop, resolver.engine.close = stopped, closed
    whole_run(tmp_path, ["www.own.example.net"], before=before)
    assert order == ["questions", "sockets"]


def test_the_groups_get_the_settings_of_the_run(tmp_path, monkeypatch):
    given = {}

    class Watched(Groups):
        def __init__(self, zones, **settings):
            given.update(settings)
            super().__init__(zones, **settings)
    monkeypatch.setattr(resolver_module, "Groups", Watched)
    whole_run(tmp_path, ["www.own.example.net"], nameserver_rate=901, nameserver_start_rate=902, nameserver_loss_share=0.11, nameserver_slow_factor=3.5, nameserver_slow_seconds=0.07, nameserver_silent_in_a_row=33,
              nameserver_silent_seconds=44, nameserver_forget_seconds=55, pacer_speed_up_step=0.2, pacer_window_seconds=7, resolver_timeout=0.4)
    assert {name: value for name, value in given.items() if name not in ("report", "context", "clock")} == {
        "max_rate": 901, "start_rate": 902, "loss_share": 0.11, "slow_factor": 3.5, "slow_seconds": 0.07, "silent_in_a_row": 33, "silent_seconds": 44, "forget_seconds": 55, "speed_up_step": 0.2, "window_seconds": 7, "timeout": 0.4}


def test_only_addresses_on_the_internet_are_asked_directly():
    resolver = HuginnResolver(HuginnConfig(scope=["*.example.com"]))
    assert resolver.on_the_internet("93.184.215.14") and not any(map(resolver.on_the_internet, ("10.0.0.1", "127.0.0.1", "192.168.1.1", "169.254.169.254", "fd00::1")))


def test_there_are_enough_workers_for_a_group_whatever_the_runs_rate():
    resolver = HuginnResolver(HuginnConfig(scope=["*.example.com"], resolver_rate=1000, nameserver_rate=200, resolver_timeout=2.0))
    assert (resolver._in_flight(None), resolver._in_flight(make_group()[0])) == (2000, 400)


def test_turned_off_everything_goes_through_the_pool(tmp_path):
    result, _, pool, own = whole_run(tmp_path, GUESSES, ask_nameservers=False)
    assert len(result.resolved) == 4 and own[0].asked == own[1].asked == []


def test_nameservers_that_go_silent_dont_cost_a_single_name(tmp_path, capsys):
    def spoil(name, rate):
        return "silent" if name not in ("own.example.net",) else None
    result, _, pool, own = whole_run(tmp_path, GUESSES, spoil=spoil, nameserver_silent_in_a_row=5, nameserver_silent_seconds=0.2, nameserver_start_rate=1000, resolver_timeout=0.1)
    assert sorted(found.name for found in result.resolved) == ["a.b.own.example.net", "a.cloud.example.org", "shop.own.example.net", "www.own.example.net"] and result.failed == []
    assert "From here on through the resolvers" in capsys.readouterr().err and any(name.endswith("own.example.net") for name, _ in pool.asked)


def test_a_slow_domain_doesnt_hold_up_the_others(tmp_path):
    # all the workers would be waiting for the slow one's turn with one queue for everything
    names = [f"n{at}.own.example.net" for at in range(60)] + [f"n{at}.cloud.example.org" for at in range(200)]
    _, _, pool, own = whole_run(tmp_path, names, nameserver_rate=40, nameserver_start_rate=40, wildcard_detection=False, resolver_workers=5)
    fast, slow = [at for (name, _), at in zip(pool.asked, pool.times) if name.endswith("cloud.example.org")], [at for server in own for at in server.times]
    assert len(fast) >= 200 and max(fast) < sorted(slow)[len(slow) // 2]


def test_the_nameservers_never_get_more_than_their_speed_in_any_second(tmp_path):
    # the run is busy with another domain, so its own queue is long; when that empties, what waited may not go out all at once
    names = [f"n{at}.cloud.example.org" for at in range(500)] + [f"n{at}.own.example.net" for at in range(140)]
    _, _, _, own = whole_run(tmp_path, names, nameserver_rate=50, nameserver_start_rate=50, resolver_rate=400, wildcard_detection=False, resolver_workers=400, resolver_rtypes=["A"], resolver_timeout=1)
    times = sorted(at for server in own for at in server.times)
    assert len(times) >= 140 and max(sum(start <= at < start + 1 for at in times) for start in times) <= 60


def test_a_question_that_is_asked_again_over_tcp_waits_for_another_turn(tmp_path):
    with Nameserver("example.com", {"x.example.com": {"A": ["192.0.2.7"]}}, spoil=lambda name, rate: "cut") as server:
        lookups, turns = make_lookups({}), []
        lookups.engine = HuginnEngine(Gate(Rules(scope=["*.example.com"])), ["127.0.0.1"], timeout=0.3, port=server.port)
        group = lookups.groups.of("x.example.com")
        group.zones, group.addresses = {"example.com": ["127.0.0.1"]}, ["127.0.0.1"]

        async def turn():
            turns.append(1)
            return 0

        async def over_tcp(packet, address):
            turns.append("tcp")
            return server.answer(dns.message.from_wire(packet), "x.example.com").to_wire()
        group.turn, lookups.engine._tcp_exchange = turn, over_tcp
        assert look_up(lookups).answered_types == [A] and turns == [1, 1, "tcp"]


def test_a_known_name_is_gone_when_its_own_nameserver_says_so(tmp_path):
    result, _, pool, _ = whole_run(tmp_path, [], input_names=["was.own.example.net", "www.own.example.net"])
    assert result.gone == ["was.own.example.net"] and [found.name for found in result.resolved] == ["www.own.example.net"] and not any(name.endswith("own.example.net") for name, _ in pool.asked)


# --- how it is told ---

def report_of(*groups):
    lookups = SimpleNamespace(engine=SimpleNamespace(pool=None), trusted=None, refereed=0, groups=SimpleNamespace(groups=list(groups)))
    return RunReport(HuginnConfig(scope=["*.example.com"]), lookups, SimpleNamespace(), None, 0)


def told(report):
    results = ResolverResult(resolved=[], exist_without_ip=[], wildcards={}, failed=[])
    panel = next((panel for panel in report.panels(Pacer(10, 1), results) if panel.title == "own nameservers"), None)
    _, lines, sections = report.at_the_end(results, [], 0, 0, "1s")
    return panel, [line for line in lines if line.startswith("own nameservers")], next((section for section in sections if section.title == "Own nameservers"), None)


def test_the_panel_and_the_report_say_how_each_group_does():
    busy, clock, _ = make_group()
    go_on(busy, 120)
    busy.record(silence(), 0, judge=False)
    quiet, *_ = make_group()
    back, *_ = make_group([ONE])
    back.record(silence(), 0)
    back.zones = {"other.test": [ONE]}
    back._give_up("they don't give an answer any more")
    panel, lines, section = told(report_of(back, quiet, busy))
    asked = f"{busy.asked:,}"
    assert panel.rows == [("example.com", f"200/s of 200/s · 1 of {asked} unanswered", ""), ("other.test", "0/s of 25/s · through the resolvers: they don't give an answer any more", "red")]
    assert lines == [f"own nameservers of example.com: {asked} questions, 1 unanswered, at most 200/s", "own nameservers of other.test: 1 questions, 1 unanswered, at most 25/s; then through the resolvers, since they don't give an answer any more"]
    assert section.rows == [("example.com", asked, "1", "200/s", ""), ("other.test", "1", "1", "25/s", "then through the resolvers: they don't give an answer any more")]


def test_a_group_that_slowed_down_stands_out_until_it_climbs_again():
    group, *_ = make_group()
    go_on(group, 60)
    go_on(group, 22, lambda at: silence() if at % 5 == 0 else good())
    assert told(report_of(group))[0].rows[0][2] == "yellow"
    assert f"at most {max(group.pacer.rate_history):g}/s" in told(report_of(group))[1][0] and max(group.pacer.rate_history) > group.pacer.rate
    go_on(group, 30)
    assert told(report_of(group))[0].rows[0][2] == ""


def test_the_panel_stays_small_and_the_report_has_everyone():
    groups = [make_group()[0] for _ in range(9)]
    for group in groups:
        group.record(good(), 0)
    panel, lines, section = told(report_of(*groups))
    assert (len(panel.rows), len(lines), len(section.rows)) == (6, 9, 9)


def test_without_own_nameservers_nothing_is_said():
    assert told(report_of()) == (None, [], None) and told(report_of(make_group()[0])) == (None, [], None)
    report = report_of()
    report.lookups.groups = None
    assert told(report) == (None, [], None)


def test_a_run_asks_the_guesses_in_the_order_it_got_them(tmp_path):
    # the likeliest come first (Proteus), and a stop halfway should cost the least
    names = [f"{at * 7919 % 1000}.own.example.net" for at in range(200)]
    _, _, _, own = whole_run(tmp_path, names, wildcard_detection=False, resolver_workers=1, resolver_rtypes=["A"])
    asked = [name for _, name in sorted((at, name) for server in own for (name, kind), at in zip(server.asked, server.times) if kind == "A")]
    assert asked == names
