import asyncio
import re
import os
import time
import dns.message
import dns.rcode
import dns.rdatatype
import dns.rrset
import pytest
from Bifrost.BifrostGate import Gate
from Heimdall.HeimdallDecision import Rules
from Huginn import HuginnResolverPool as pool_module
from Huginn.HuginnResolverPool import ResolverPool, CANARY_PARENT, CANARY_LABEL_LENGTH, KNOWN_NAME, TIMEOUTS_IN_A_ROW, ERROR, NO_ANSWER, REFUSED, INVENTED, WRONG_KNOWN, NOT_RECURSIVE, CLAIMS_EXISTS, SERVER_FAILURE, OTHER_FAILURE
from Huginn.HuginnTrusted import TrustedResolvers, TRUSTED_MIN_RATE
from Huginn.HuginnEngine import EngineResult, Outcome

A = dns.rdatatype.A


# --- a fake way of asking, and a fake clock ---

def message(name, ips=(), rcode=dns.rcode.NOERROR, cname=None):
    query = dns.message.make_query(name, "A")
    response = dns.message.make_response(query)
    response.set_rcode(rcode)
    if cname:
        response.answer.append(dns.rrset.from_text(name, 60, "IN", "CNAME", cname))
    if ips:
        response.answer.append(dns.rrset.from_text(name, 60, "IN", "A", *ips))
    return response


class FakeResolvers:
    """ask(server, name, rtype) for a pool: each server behaves as its kind says.
    honest: the made-up name is NXDOMAIN, the known name 1.1.1.1 + 1.0.0.1. hijack: an IP for the made-up name.
    wrong: a wrong IP for the known name. only_one: just 1.1.1.1 for the known name. timeout, bug, chain, extra, empty."""

    def __init__(self, kinds):
        self.kinds = dict(kinds)
        self.asked = []

    async def ask(self, server, name, rtype):
        self.asked.append((server, name))
        await asyncio.sleep(0)
        kind = self.kinds[server]
        if kind == "timeout":
            return EngineResult(Outcome.TIMEOUT, None, server)
        if kind == "refused":
            return EngineResult(Outcome.FAILED, None, server, rcode=5)
        if kind == "servfail":
            return EngineResult(Outcome.FAILED, None, server, rcode=2)
        if kind == "unreachable":
            return EngineResult(Outcome.FAILED, None, server)              # no answer code: the server couldn't be reached
        if kind == "notimp":
            return EngineResult(Outcome.FAILED, None, server, rcode=4)     # NOTIMP, an error code without a label of its own
        if kind == "refused_known":
            # the made-up name is answered, the known one refused
            return EngineResult(Outcome.FAILED, None, server, rcode=5) if name == KNOWN_NAME else EngineResult(Outcome.NXDOMAIN, None, server)
        if kind == "half_timeout" and name == KNOWN_NAME:
            return EngineResult(Outcome.TIMEOUT, None, server)      # the made-up name is answered, the known one isn't
        if kind == "not_recursive":
            # a server that only answers for its own zones: RA off, an empty NOERROR (a referral) for anything
            return EngineResult(Outcome.NOERROR, message(name), server, recursive=False)
        if kind == "nodata":
            # a resolver that says the made-up name exists, without records
            if name != KNOWN_NAME:
                return EngineResult(Outcome.NOERROR, message(name), server)
        if kind == "right_without_ra":
            # both answers right, but RA left off: passes, the flag only labels failures
            if name == KNOWN_NAME:
                return EngineResult(Outcome.NOERROR, message(name, ["1.1.1.1"]), server, recursive=False)
            return EngineResult(Outcome.NXDOMAIN, None, server, recursive=False)
        if kind == "timeout_and_refused":
            # the known name times out, the made-up one is refused
            return EngineResult(Outcome.TIMEOUT if name == KNOWN_NAME else Outcome.FAILED, None, server)
        if kind == "bug":
            raise ValueError("simulated bug")
        if name == KNOWN_NAME:
            ips = {"wrong": ["203.0.113.9"], "only_one": ["1.1.1.1"], "extra": ["1.1.1.1", "1.0.0.1", "203.0.113.9"], "empty": []}.get(kind, ["1.1.1.1", "1.0.0.1"])
            return EngineResult(Outcome.NOERROR, message(name, ips), server)
        if kind == "hijack":
            return EngineResult(Outcome.NOERROR, message(name, ["198.51.100.7"]), server)
        if kind == "chain":
            return EngineResult(Outcome.NXDOMAIN, message(name, rcode=dns.rcode.NXDOMAIN, cname="gone.test."), server)
        return EngineResult(Outcome.NXDOMAIN, None, server)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds
        await asyncio.sleep(0)


def make_pool(kinds, rate=10, **kwargs):
    # the turn order stays the list order (no shuffle), so tests can check it; test_the_turn_order_is_shuffled covers the shuffle
    kwargs.setdefault("shuffle", lambda servers: None)
    fake = FakeResolvers(kinds)
    clock = FakeClock()
    pool = ResolverPool(list(kinds), rate, ask=fake.ask, clock=clock, sleep=clock.sleep, **kwargs)
    return pool, fake, clock


def run(coroutine):
    return asyncio.run(coroutine)


# --- the canaries ---

@pytest.mark.parametrize("kind, reason", [
    ("honest", None),
    ("only_one", None),         # one of the two known addresses is enough
    ("hijack", INVENTED),       # invents an address for a name that doesn't exist
    ("nodata", CLAIMS_EXISTS),  # says the made-up name exists, without any records
    ("not_recursive", NOT_RECURSIVE),   # RA off: not a resolver, whatever it answered
    ("right_without_ra", None), # RA off, but both answers right: the flag only labels failures
    ("chain", INVENTED),        # a CNAME for the made-up name: no wildcard there, so that's made up too
    ("wrong", WRONG_KNOWN),     # the known name with a wrong address
    ("extra", WRONG_KNOWN),     # the right addresses plus one that isn't
    ("empty", WRONG_KNOWN),     # the known name without any address
    ("timeout", NO_ANSWER),
    ("half_timeout", NO_ANSWER),    # one of the two unanswered is enough
    ("timeout_and_refused", NO_ANSWER),     # a timeout counts first: no answer at all says the most about the connection
    ("refused", REFUSED),
    ("refused_known", REFUSED),     # one of the two refused is enough
    ("servfail", SERVER_FAILURE),
    ("unreachable", OTHER_FAILURE),
    ("notimp", OTHER_FAILURE),
    ("bug", ERROR),
])
def test_canaries(kind, reason):
    pool, _, _ = make_pool({"192.0.2.1": kind})
    assert run(pool.canary_failure("192.0.2.1")) == reason


def test_the_canaries_ask_only_a_made_up_name_under_example_com_and_the_known_name():
    pool, fake, _ = make_pool({"192.0.2.1": "honest"})
    run(pool.canary_failure("192.0.2.1"))
    names = [name for _, name in fake.asked]
    assert KNOWN_NAME in names and len(names) == 2
    other = next(name for name in names if name != KNOWN_NAME)
    label, _, parent = other.partition(".")
    assert parent == CANARY_PARENT and len(label) == CANARY_LABEL_LENGTH


def test_each_check_makes_up_a_new_name():
    pool, fake, _ = make_pool({"192.0.2.1": "honest"})
    run(pool.canary_failure("192.0.2.1"))
    run(pool.canary_failure("192.0.2.1"))
    made_up = [name for _, name in fake.asked if name != KNOWN_NAME]
    assert len(set(made_up)) == 2


def test_check_all_keeps_the_ones_that_pass_in_list_order():
    kinds = {"192.0.2.1": "honest", "192.0.2.2": "hijack", "192.0.2.3": "honest", "192.0.2.4": "timeout"}
    pool, _, _ = make_pool(kinds)
    checked = []
    assert run(pool.check_all(on_checked=checked.append)) == 2
    assert pool.active == ["192.0.2.1", "192.0.2.3"]
    assert set(pool.states) == {"192.0.2.1", "192.0.2.3"}     # the failing ones are gone for good
    assert sorted(checked, key=str) == sorted([None, None, INVENTED, NO_ANSWER], key=str)


def test_check_all_counts_the_failures_by_reason():
    kinds = {"192.0.2.1": "honest", "192.0.2.2": "hijack", "192.0.2.3": "timeout", "192.0.2.4": "timeout",
             "192.0.2.5": "wrong", "192.0.2.6": "refused", "192.0.2.7": "servfail", "192.0.2.8": "servfail", "192.0.2.9": "unreachable"}
    pool, _, _ = make_pool(kinds)
    run(pool.check_all())
    assert dict(pool.failures) == {INVENTED: 1, NO_ANSWER: 2, WRONG_KNOWN: 1, REFUSED: 1, SERVER_FAILURE: 2, OTHER_FAILURE: 1}
    # the summary order is fixed, and only reasons that occurred are listed
    assert pool.describe_failures() == ("2 no answer, 1 refused, 2 server failure, 1 other failure, 1 invented an answer, "
                                        "1 wrong known answer")


def test_nothing_failed_means_nothing_to_describe():
    pool, _, _ = make_pool({"192.0.2.1": "honest"})
    run(pool.check_all())
    assert (dict(pool.failures), pool.describe_failures()) == ({}, "")


# --- taking turns ---

def test_resolvers_take_turns():
    pool, _, _ = make_pool({"192.0.2.1": "honest", "192.0.2.2": "honest", "192.0.2.3": "honest"}, rate=1000)
    run(pool.check_all())

    async def picks():
        return [await pool.pick() for _ in range(7)]

    assert run(picks()) == ["192.0.2.1", "192.0.2.2", "192.0.2.3"] * 2 + ["192.0.2.1"]


def test_a_resolver_gets_at_most_its_rate():
    # rate 10/s: once every resolver had its turn, the next turn waits until the first one may be asked again (0.1 s later)
    pool, _, clock = make_pool({"192.0.2.1": "honest", "192.0.2.2": "honest"}, rate=10)
    run(pool.check_all())
    start = clock.now

    async def picks():
        return [(await pool.pick(), clock.now - start) for _ in range(5)]

    assert [(server, round(moment, 3)) for server, moment in run(picks())] == \
        [("192.0.2.1", 0.0), ("192.0.2.2", 0.0), ("192.0.2.1", 0.1), ("192.0.2.2", 0.1), ("192.0.2.1", 0.2)]



def test_the_turn_order_is_shuffled_after_the_canaries():
    # a real shuffle: the list's order (often sorted by address, so network by network) is not the turn order
    servers = [f"192.0.2.{i}" for i in range(1, 51)]
    fake = FakeResolvers({server: "honest" for server in servers})
    clock = FakeClock()
    pool = ResolverPool(servers, 10, ask=fake.ask, clock=clock, sleep=clock.sleep)
    run(pool.check_all())
    assert sorted(pool.active) == sorted(servers) and pool.active != servers   # same 50 (1 in 50! to fail by chance)


def test_only_the_ones_that_passed_are_shuffled():
    pool, _, _ = make_pool({"192.0.2.1": "honest", "192.0.2.2": "hijack", "192.0.2.3": "honest", "192.0.2.4": "honest"},
                           shuffle=lambda servers: servers.reverse())
    run(pool.check_all())
    assert pool.active == ["192.0.2.4", "192.0.2.3", "192.0.2.1"]


# --- the referee's verdicts: dropping resolvers ---

def checked_pool(count=2, **kwargs):
    pool, fake, clock = make_pool({f"192.0.2.{i}": "honest" for i in range(1, count + 1)}, **kwargs)
    run(pool.check_all())
    return pool, fake, clock


def failed(server, rcode=None, ede=None):
    return EngineResult(Outcome.FAILED, None, server, rcode=rcode, ede=ede)


def timeout(server):
    return EngineResult(Outcome.TIMEOUT, None, server)


@pytest.mark.parametrize("rcode", [5, 2, 4, None])     # refused, server failure, another code, unreachable
def test_an_error_answer_the_referee_answered_drops_a_resolver_at_once(rcode):
    pool, _, _ = checked_pool()
    pool.at_fault(failed("192.0.2.1", rcode=rcode))
    assert pool.active == ["192.0.2.2"] and pool.states["192.0.2.1"].dropped
    assert pool.dropped() == 1


def test_two_timeouts_are_forgiven_the_third_in_a_row_drops():
    # with two, a whole run of guesses wore out the pool: every resolver loses a question now and then
    assert TIMEOUTS_IN_A_ROW == 3
    pool, _, _ = checked_pool()
    pool.at_fault(timeout("192.0.2.1"))
    pool.at_fault(timeout("192.0.2.1"))
    assert "192.0.2.1" in pool.active
    pool.at_fault(timeout("192.0.2.1"))
    assert pool.active == ["192.0.2.2"]


def test_an_answered_query_between_timeouts_starts_the_count_over():
    pool, _, _ = checked_pool(timeouts_in_a_row=2)
    pool.at_fault(timeout("192.0.2.1"))
    pool.record(EngineResult(Outcome.NXDOMAIN, None, "192.0.2.1"))
    pool.at_fault(timeout("192.0.2.1"))
    assert "192.0.2.1" in pool.active
    pool.at_fault(timeout("192.0.2.1"))
    assert "192.0.2.1" not in pool.active


def test_a_failure_the_referee_could_not_answer_either_neither_counts_nor_resets():
    pool, _, _ = checked_pool(timeouts_in_a_row=2)
    pool.at_fault(timeout("192.0.2.1"))
    pool.record(timeout("192.0.2.1"))                       # the referee failed too: no verdict, and not an answer
    pool.record(failed("192.0.2.1", rcode=2))
    assert pool.states["192.0.2.1"].timeouts_in_a_row == 1 and "192.0.2.1" in pool.active
    pool.at_fault(timeout("192.0.2.1"))
    assert "192.0.2.1" not in pool.active


def test_failures_alone_never_drop_a_resolver():
    # without the referee's verdict a failure could be the target's: only at_fault drops
    pool, _, _ = checked_pool()
    for _ in range(100):
        pool.record(timeout("192.0.2.1"))
        pool.record(failed("192.0.2.1", rcode=5))
    assert pool.active == ["192.0.2.1", "192.0.2.2"]


def test_a_fault_after_the_drop_is_counted_and_nothing_more():
    # an answer still on its way when the resolver was dropped
    warnings = []
    pool, _, _ = checked_pool(warn=warnings.append)
    pool.at_fault(failed("192.0.2.1", rcode=5))
    pool.at_fault(failed("192.0.2.1", rcode=5))
    pool.at_fault(timeout("192.0.2.1"))
    pool.at_fault(timeout("192.0.2.1"))
    assert pool.states["192.0.2.1"].faults == 4 and pool.active == ["192.0.2.2"] and warnings == []


def test_answers_for_a_resolver_not_in_the_pool_are_ignored():
    pool, _, _ = checked_pool()
    pool.record(timeout("203.0.113.1"))       # not on the list
    assert pool.active == ["192.0.2.1", "192.0.2.2"] and pool.unanswered == {}


def test_warnings_when_fewer_than_a_tenth_are_left_and_when_none_are():
    warnings = []
    pool, _, _ = checked_pool(count=30, warn=warnings.append)
    for server in [f"192.0.2.{i}" for i in range(1, 28)]:       # 27 dropped, 3 left: 10%, not fewer yet
        pool.at_fault(failed(server, rcode=5))
    assert warnings == []
    pool.at_fault(failed("192.0.2.28", rcode=5))                # 2 left
    assert len(warnings) == 1 and warnings[0].startswith("only 2 of the 30 resolvers that passed the canaries are left")
    pool.at_fault(failed("192.0.2.29", rcode=5))                # 1 left: warned once already
    assert len(warnings) == 1
    pool.at_fault(failed("192.0.2.30", rcode=5))                # none left
    assert len(warnings) == 2
    assert warnings[1] == ("every one of the 30 resolvers that passed the canaries has been dropped (failures the trusted "
                           "resolvers could answer, or lies); carrying on through the trusted resolvers alone")


def test_picking_from_an_empty_pool_is_a_bug():
    # the resolver goes to the trusted resolvers before it would ever ask an empty pool
    pool, _, _ = checked_pool(count=1)
    pool.at_fault(failed("192.0.2.1", rcode=5))
    with pytest.raises(RuntimeError, match="no resolver left"):
        run(pool.pick())


# --- the usage summary ---

def test_every_query_is_counted_per_resolver_and_failures_by_kind():
    pool, _, _ = checked_pool()
    for result in [EngineResult(Outcome.NOERROR, None, "192.0.2.1"), EngineResult(Outcome.NXDOMAIN, None, "192.0.2.1"),
                   EngineResult(Outcome.TIMEOUT, None, "192.0.2.1"), EngineResult(Outcome.TIMEOUT, None, "192.0.2.1"),
                   failed("192.0.2.1", rcode=5), failed("192.0.2.2", rcode=2), failed("192.0.2.2"), failed("192.0.2.2", rcode=4)]:
        pool.record(result)
    assert (pool.states["192.0.2.1"].asked, pool.states["192.0.2.1"].unanswered) == (5, 3)
    assert (pool.states["192.0.2.2"].asked, pool.states["192.0.2.2"].unanswered) == (3, 3)
    assert dict(pool.unanswered) == {NO_ANSWER: 2, REFUSED: 1, SERVER_FAILURE: 1, OTHER_FAILURE: 2}


def test_reasons_are_counted_for_error_answers_only():
    pool, _, _ = checked_pool()
    pool.record(failed("192.0.2.1", rcode=5, ede=15))
    pool.record(failed("192.0.2.1", rcode=5, ede=15))
    pool.record(failed("192.0.2.2", rcode=5))
    pool.record(failed("192.0.2.2", rcode=2, ede=22))
    pool.record(EngineResult(Outcome.TIMEOUT, None, "192.0.2.1"))      # a timeout has no reason to give
    assert dict(pool.reasons_given) == {(REFUSED, 15): 2, (REFUSED, None): 1, (SERVER_FAILURE, 22): 1}
    assert pool.describe_reasons() == "refused: 2 blocked, 1 none; server failure: 1 no reachable authority"


def test_the_usage_summary_splits_the_unanswered_by_resolver():
    pool, _, _ = checked_pool(count=4)
    for result in [EngineResult(Outcome.TIMEOUT, None, "192.0.2.1"), failed("192.0.2.1", rcode=5, ede=15),
                   EngineResult(Outcome.TIMEOUT, None, "192.0.2.1")]:          # never answered: 3 unanswered
        pool.record(result)
    for outcome in [Outcome.NOERROR, Outcome.TIMEOUT, Outcome.NXDOMAIN]:     # answered some: 1 unanswered
        pool.record(EngineResult(outcome, None, "192.0.2.2"))
    for outcome in [Outcome.NOERROR, Outcome.NXDOMAIN]:                      # answered every lookup
        pool.record(EngineResult(outcome, None, "192.0.2.3"))
    # 192.0.2.4 was never asked: left out
    assert pool.describe_usage() == [
        "resolver pool: 8 lookups to 3 resolvers (about 2.7 each); 4 unanswered (50%: 3 no answer, 1 refused, 0 server failure, 0 other failure)",
        "resolver pool: 1 resolvers never answered (3 of the unanswered), 1 answered some (1), 1 answered every lookup",
        "resolver pool: reasons given: refused: 1 blocked",
    ]


def test_the_usage_summary_without_unanswered_lookups_is_one_line():
    pool, _, _ = checked_pool()
    pool.record(EngineResult(Outcome.NOERROR, None, "192.0.2.1"))
    pool.record(EngineResult(Outcome.NXDOMAIN, None, "192.0.2.2"))
    assert pool.describe_usage() == ["resolver pool: 2 lookups to 2 resolvers (about 1.0 each); 0 unanswered (0%: 0 no answer, 0 refused, 0 server failure, 0 other failure)"]


def test_no_usage_summary_when_the_pool_was_never_asked():
    pool, _, _ = checked_pool()
    assert pool.describe_usage() == []


# --- the referee's verdicts ---

def test_a_fault_is_counted_for_the_resolver_and_by_kind():
    pool, _, _ = checked_pool()
    pool.at_fault(failed("192.0.2.1", rcode=5))
    pool.at_fault(failed("192.0.2.1", rcode=5))
    pool.at_fault(EngineResult(Outcome.TIMEOUT, None, "192.0.2.2"))
    assert (pool.states["192.0.2.1"].faults, pool.states["192.0.2.2"].faults) == (2, 1)
    assert dict(pool.faults) == {REFUSED: 2, NO_ANSWER: 1}
    assert pool.describe_faults() == "1 no answer, 2 refused"


def test_a_fault_for_a_resolver_not_in_the_pool_is_ignored():
    pool, _, _ = checked_pool()
    pool.at_fault(failed("203.0.113.1", rcode=5))
    assert pool.faults == {} and pool.describe_faults() == ""


# --- whole runs with a resolver list, on real sockets against stubs on 127.0.0.x (all on one port) ---

from contextlib import ExitStack
from Huginn.HuginnStub import StubServer, DANGLING_TARGET
from Huginn.HuginnConfig import HuginnConfig
from Huginn.HuginnResolver import HuginnResolver


def stubs(stack, behaviours):
    # behaviours: one per stub, on 127.0.0.1, 127.0.0.2, ...; "dead" drops everything, "limited" answers at most
    # LIMITED_RATE queries a second (honestly) and drops the rest
    first = None
    for index, behaviour in enumerate(behaviours, start=1):
        loss = 1.0 if behaviour == "dead" else 0.0
        stub = stack.enter_context(StubServer(host=f"127.0.0.{index}", port=first.port if first else 0, loss=loss,
                                              behaviour="honest" if behaviour in ("dead", "limited") else behaviour,
                                              rate_limit=LIMITED_RATE if behaviour == "limited" else None))
        first = first or stub
        yield stub


LIMITED_RATE = 20


def pool_run(tmp_path, behaviours, names, extra_lines=(), input_names=(), unlisted=0, gate=None, **settings):
    # unlisted: the first stubs are only there as trusted resolvers, not on the list
    resolvers = tmp_path / "resolvers.txt"
    resolvers.write_text("\n".join(list(extra_lines) + [f"127.0.0.{i}" for i in range(unlisted + 1, len(behaviours) + 1)]) + "\n")
    with ExitStack() as stack:
        servers = list(stubs(stack, behaviours))
        # a per-resolver rate as high as the total, so even one resolver can carry it (only the capacity test lowers it)
        settings = {"scope": ["example.com", "*.example.com"], "resolvers_path": resolvers, "resolver_rate": 1_000_000, "resolver_workers": 20,
                    "per_resolver_rate": 1_000_000, "resolver_timeout": 0.3, "trusted_resolvers": ["127.0.0.1"], **settings}
        resolver = HuginnResolver(HuginnConfig(**settings), gate)
        resolver.engine.port = servers[0].port      # the stubs listen on a high port, not 53
        resolver.retry_cooldown = 0
        try:
            result = resolver.resolve_all(names, input_names=input_names)
        finally:
            pass
    return result, servers


NAMES = [f"hit-{i}.bench.example.com" for i in range(3)] + [f"n{i}.bench.example.com" for i in range(20)] + ["dangle-1.bench.example.com"]


def test_a_run_through_a_pool_uses_only_resolvers_that_passed(tmp_path, capsys):
    result, servers = pool_run(tmp_path, ["honest", "hijack", "honest", "wrong_known", "dead"], NAMES)
    honest_1, hijack, honest_2, wrong, dead = servers
    # the bad ones got their two canary questions and nothing else; the honest ones shared the work
    assert (hijack.counts["received"], wrong.counts["received"], dead.counts["received"]) == (2, 2, 2)
    assert honest_1.counts["received"] > 10 and honest_2.counts["received"] > 10
    # and the results are the honest ones: no hijacked address turned a made-up name into a hit
    assert {d.name for d in result.resolved} == {f"hit-{i}.bench.example.com" for i in range(3)}
    assert [(d.name, d.target) for d in result.dangling] == [("dangle-1.bench.example.com", DANGLING_TARGET)]
    err = capsys.readouterr().err
    assert "2 of 5 resolvers passed the canary checks; failed: 1 no answer, 1 invented an answer, 1 wrong known answer" in err
    assert "failed the canary checks;" not in err      # a share of failures alone is no reason to warn
    assert "resolvers: 2 in use, 0 dropped" in err
    assert "resolver checks" in err.splitlines()[-1]                           # its own timer in the summary brackets



def test_a_run_through_a_pool_ends_with_the_usage_summary(tmp_path, capsys):
    # every stub answers fail- names with SERVFAIL, noauth- with SERVFAIL plus a reason, refused- with REFUSED plus "blocked";
    # spread over both resolvers (they answer the rest). Each of the 3 names is tried 3 times: 9 error answers
    names = NAMES + ["fail-1.bench.example.com", "noauth-1.bench.example.com", "refused-1.bench.example.com"]
    pool_run(tmp_path, ["honest", "honest"], names, resolver_rtypes=["A"])
    lines = capsys.readouterr().err.splitlines()
    usage = [line for line in lines if line.startswith("resolver pool: ")]
    assert len(usage) == 3
    assert "to 2 resolvers" in usage[0] and usage[0].endswith(": 0 no answer, 3 refused, 6 server failure, 0 other failure)")
    assert "0 resolvers never answered" in usage[1] and "2 answered some" in usage[1]
    assert usage[2] == "resolver pool: reasons given: refused: 3 blocked; server failure: 3 no reachable authority, 3 none"
    # the trusted resolver (127.0.0.1, the same stub) fails them too: the referee can't blame the pool
    assert lines[-4] == "referee: 9 pool failures asked again through the trusted resolvers: 0 answered there, 9 failed there too"
    # the hits and the dangling name were confirmed by the trusted resolver, which agreed
    assert lines[-3] == ("confirmed: 4 names the pool said exist or are gone, asked through the trusted resolvers: 4 agreed, "
                         "0 contradicted (0 resolvers dropped for lying)")
    # the trusted resolver: its 9 referee lookups failed (SERVFAIL, the same stub), plus every probe and confirmation it answered
    # kinds in the summary's order: refused before server failure
    assert re.fullmatch(r"trusted resolvers: 127\.0\.0\.1: [\d,]+ lookups, \d+% unanswered \(3 refused, 6 server failure\), average [\d.]+/s", lines[-2])
    assert lines[-1].startswith("done in ")         # the summary line stays last
    assert lines[-7:-4] == usage


def test_the_trusted_checks_status_line_shows_the_share_without_an_answer(tmp_path, capsys):
    # a known name that fails everywhere (SERVFAIL from every stub) gets the late try at the end: the phase with this line
    pool_run(tmp_path, ["honest"], NAMES, input_names=["fail-9.bench.example.com"])
    confirming = [line for line in capsys.readouterr().err.splitlines() if line.startswith("confirming with trusted resolvers:")]
    assert confirming and re.search(r", no answer: \d+%, ", confirming[-1])      # it fails there too: 100%

def test_a_resolver_that_refuses_the_target_is_overruled_by_the_referee(tmp_path, capsys):
    # 127.0.0.2 passes the canaries but refuses every name of the target ("blocked"); 127.0.0.1 is honest and also the
    # trusted resolver. The referee answers what it refused, so the results are right, the pacer never hears of a failure
    # (no slowing down; 150 names: more than a pacer window), and its first refusal drops it
    names = NAMES + [f"m{i}.bench.example.com" for i in range(150)]
    result, (honest, refusing) = pool_run(tmp_path, ["honest", "refuse_target"], names, resolver_rtypes=["A"])
    assert {d.name for d in result.resolved} == {f"hit-{i}.bench.example.com" for i in range(3)}
    assert [(d.name, d.target) for d in result.dangling] == [("dangle-1.bench.example.com", DANGLING_TARGET)]
    assert result.failed == [] and result.unverified == []
    lines = capsys.readouterr().err.splitlines()
    assert not any(line.startswith("slowing down") for line in lines)
    referee = next(line for line in lines if line.startswith("referee: "))
    refused = refusing.counts["received"] - 2           # all but its two canaries
    # dropped at its first refusal; the queries already on their way to it (at most one per worker) are refused too
    assert 1 <= refused <= 20
    assert referee == (f"referee: {refused} pool failures asked again through the trusted resolvers: {refused} answered there "
                       f"(the pool resolver's fault: {refused} refused; 1 resolvers dropped), 0 failed there too")
    assert any("resolvers: 1 in use, 1 dropped" in line for line in lines)
    assert f"reasons given: refused: {refused} blocked" in "\n".join(lines)



def test_when_every_pool_resolver_is_dropped_the_run_carries_on_through_the_trusted_resolvers(tmp_path, capsys):
    # the list holds only 127.0.0.2, which refuses the target; 127.0.0.1 (honest) is only the trusted resolver
    names = NAMES + [f"m{i}.bench.example.com" for i in range(150)]
    result, (trusted, refusing) = pool_run(tmp_path, ["honest", "refuse_target"], names, resolver_rtypes=["A"], unlisted=1)
    assert result.complete and result.failed == [] and result.unverified == []
    assert {d.name for d in result.resolved} == {f"hit-{i}.bench.example.com" for i in range(3)}
    assert [(d.name, d.target) for d in result.dangling] == [("dangle-1.bench.example.com", DANGLING_TARGET)]
    # its canaries, then only what was on its way when it was dropped: at the start, and once more for each time it came back
    lines = capsys.readouterr().err.splitlines()
    came_back = next(int(found[1]) for line in lines if (found := re.search(r"of which (\d+) came back", line)))
    assert came_back <= 3 and refusing.counts["received"] - 2 <= 20 * (1 + came_back)
    assert ["warning: every one of the 1 resolvers that passed the canaries has been dropped (failures the trusted resolvers "
            "could answer, or lies); carrying on through the trusted resolvers alone, until some come back"] == [line for line in lines if line.startswith("warning:")]
    assert not any(line.startswith("slowing down") for line in lines)
    assert any("resolvers: 0 in use, 1 dropped" in line for line in lines)



def test_a_resolver_that_drops_cname_chains_is_caught_under_a_dangling_wildcard(tmp_path, capsys):
    # the list holds only 127.0.0.2, which answers dangling CNAMEs with a plain NXDOMAIN; 127.0.0.1 (honest) is the trusted
    # resolver. Probing finds *.dwild.bench through it. The x*.dwild names the stripper calls NXDOMAIN are checked, the
    # trusted resolver gives the chain: the stripper is dropped, and every x*.dwild name is rejected as the wildcard's
    # answer, none lost (before checkpoint G-c, each one it answered was silently dropped)
    dwild = [f"x{i}.dwild.bench.example.com" for i in range(30)]
    hits = [f"hit-{i}.bench.example.com" for i in range(3)]
    names = dwild + hits + [f"n{i}.bench.example.com" for i in range(20)]
    result, _ = pool_run(tmp_path, ["honest", "strip_chains"], names, resolver_rtypes=["A"], unlisted=1)
    assert result.wildcards["dwild.bench.example.com"].rejected == len(dwild)
    assert {d.name for d in result.resolved} == set(hits)
    assert (result.unverified, result.failed, result.dangling) == ([], [], [])
    lines = capsys.readouterr().err.splitlines()
    checks = next(line for line in lines if line.startswith("under known wildcards: "))
    assert re.fullmatch(r"under known wildcards: (\d+) pool NXDOMAINs asked again through the trusted resolvers: 0 agreed, \1 contradicted", checks)
    assert next(line for line in lines if line.startswith("confirmed: ")).endswith("(1 resolvers dropped for lying)")

def test_a_run_where_no_resolver_passes_stops_before_the_target_hears_anything(tmp_path):
    with pytest.raises(RuntimeError, match="none of the 2 resolvers"):
        pool_run(tmp_path, ["hijack", "dead"], NAMES)


def test_lines_that_are_not_an_address_are_skipped_and_counted(tmp_path, capsys):
    pool_run(tmp_path, ["honest"], NAMES[:3], extra_lines=["# public resolvers", "", "not-an-ip", "dns.example.com"])
    assert "Skipped 2 lines in" in capsys.readouterr().err


def test_an_old_list_gets_a_warning(tmp_path, capsys):
    resolvers = tmp_path / "resolvers.txt"
    resolvers.write_text("127.0.0.1\n")
    ten_days_ago = time.time() - 10 * 86400
    os.utime(resolvers, (ten_days_ago, ten_days_ago))
    with StubServer() as stub:
        resolver = HuginnResolver(HuginnConfig(scope=["example.com", "*.example.com"], resolvers_path=resolvers, resolver_rate=1_000_000,
                                               resolver_workers=20, per_resolver_rate=10_000, resolver_timeout=0.3,
                                               trusted_resolvers=["127.0.0.1"]))
        resolver.engine.port = stub.port
        resolver.resolve_all(NAMES[:2])
    assert "is 10 days old; public resolver lists go stale quickly" in capsys.readouterr().err


def test_a_fresh_list_that_mostly_passes_gets_no_warning(tmp_path, capsys):
    pool_run(tmp_path, ["honest", "honest", "honest"], NAMES[:3])
    err = capsys.readouterr().err
    assert "warning" not in err
    assert "3 of 3 resolvers passed the canary checks\n" in err      # no "failed:" part when nothing failed


def test_a_list_without_any_address_is_refused_at_startup(tmp_path):
    resolvers = tmp_path / "resolvers.txt"
    resolvers.write_text("# nothing here\nnot-an-ip\n")
    with pytest.raises(ValueError, match="holds no resolver IP addresses"):
        HuginnResolver(HuginnConfig(scope=["example.com", "*.example.com"], resolvers_path=resolvers))


# --- the trusted resolvers as a fixed pool ---

def test_a_fixed_pool_takes_turns_without_canaries():
    clock = FakeClock()
    pool = ResolverPool.fixed(["192.0.2.1", "192.0.2.2"], 10, clock=clock, sleep=clock.sleep)
    start = clock.now

    async def picks():
        return [(await pool.pick(), round(clock.now - start, 3)) for _ in range(3)]

    assert run(picks()) == [("192.0.2.1", 0.0), ("192.0.2.2", 0.0), ("192.0.2.1", 0.1)]
    assert pool.passed == 2


# --- a liar on the pool, an honest trusted resolver: whole runs on real sockets ---

def test_lies_from_the_pool_are_caught_by_the_trusted_resolver(tmp_path, capsys):
    # 127.0.0.1 is the honest trusted resolver, 127.0.0.2 the pool: it passes both canaries, but claims lie-* names exist
    # and denies hit-* names
    resolvers = tmp_path / "resolvers.txt"
    resolvers.write_text("127.0.0.2\n")
    with StubServer(host="127.0.0.1") as trusted:
        with StubServer(host="127.0.0.2", port=trusted.port, behaviour="liar") as liar:
            resolver = HuginnResolver(HuginnConfig(scope=["example.com", "*.example.com"], resolvers_path=resolvers, trusted_resolvers=["127.0.0.1"],
                                                   resolver_rate=1_000_000, resolver_workers=20, per_resolver_rate=10_000, resolver_timeout=0.3))
            resolver.engine.port = trusted.port
            resolver.retry_cooldown = 0
            result = resolver.resolve_all(["lie-1.bench.example.com", "hit-1.bench.example.com"],
                                          input_names=["hit-2.bench.example.com", "nope.bench.example.com", "lie-2.bench.example.com"])
    # the invented one is no find and not even unverified: the trusted resolver denies it, so it's dropped like any miss.
    # The generated hit the liar denied is lost (generated misses aren't asked again: the price of speed)
    assert result.unverified == []
    assert result.resolved and [(d.name, d.source.value) for d in result.resolved] == [("hit-2.bench.example.com", "input")]
    # known names: the one the liar denied is back, the ones that really don't exist are gone
    assert sorted(result.gone) == ["lie-2.bench.example.com", "nope.bench.example.com"]
    # its first lie confirmed as one dropped it; then the run carried on through the trusted resolver alone
    lines = capsys.readouterr().err.splitlines()
    confirmed = next(line for line in lines if line.startswith("confirmed: "))
    assert confirmed.endswith("(1 resolvers dropped for lying)") and " 0 contradicted" not in confirmed
    assert any("resolvers: 0 in use, 1 dropped" in line for line in lines)
    # it never got a wildcard probe (probes only go to the trusted resolver), and nothing after it was dropped: at most
    # 2 canaries, A and AAAA for its two invented names, and one A for each of the three it calls NXDOMAIN
    assert liar.counts["received"] <= 2 + 2 * 2 + 3


def test_trusted_resolvers_must_be_ip_addresses():
    with pytest.raises(ValueError, match="isn't an IP address"):
        HuginnConfig(scope=["example.com", "*.example.com"], trusted_resolvers=["dns.google"])
    with pytest.raises(ValueError, match="at least one"):
        HuginnConfig(scope=["example.com", "*.example.com"], trusted_resolvers=[])
    with pytest.raises(ValueError, match="trusted_rate"):
        HuginnConfig(scope=["example.com", "*.example.com"], trusted_rate=0)


def test_a_warning_when_the_resolvers_that_passed_cannot_carry_the_rate(tmp_path, capsys):
    # 2 resolvers pass, at 10/s each: at most 20 lookups/s, less than the 50 asked for
    pool_run(tmp_path, ["honest", "honest", "hijack"], NAMES[:3], resolver_rate=50, per_resolver_rate=10)
    assert "warning: the 2 resolvers that passed can carry at most 20 lookups/s (10 each), less than resolver_rate (50)" in capsys.readouterr().err


def test_no_capacity_warning_when_they_can(tmp_path, capsys):
    # exactly enough: 2 x 25 = 50
    pool_run(tmp_path, ["honest", "honest"], NAMES[:3], resolver_rate=50, per_resolver_rate=25)
    assert "can carry at most" not in capsys.readouterr().err


def test_the_breakdown_names_servers_that_are_not_resolvers(tmp_path, capsys):
    pool_run(tmp_path, ["honest", "not_recursive", "not_recursive"], NAMES[:3])
    assert "1 of 3 resolvers passed the canary checks; failed: 2 not recursive" in capsys.readouterr().err



# --- compact denial: resolvers in front of a zone like example.com on Cloudflare ---

def test_a_resolver_passing_on_compact_denial_passes_the_canaries(tmp_path, capsys):
    pool_run(tmp_path, ["compact", "compact"], NAMES[:3])
    assert "2 of 2 resolvers passed the canary checks" in capsys.readouterr().err


def test_a_whole_run_against_a_compact_zone(tmp_path):
    # everything on the compact stub (pool and trusted): made-up names are gone, not "exists without IP"
    names = ["nope-1.bench.example.com", "nope-2.bench.example.com", "hit-1.bench.example.com", "txt-1.bench.example.com", "dangle-1.bench.example.com"]
    result, _ = pool_run(tmp_path, ["compact"], names, input_names=["old-1.bench.example.com"])
    assert [d.name for d in result.resolved] == ["hit-1.bench.example.com"]
    assert [d.name for d in result.exist_without_ip] == ["txt-1.bench.example.com"]
    assert [(d.name, d.target) for d in result.dangling] == [("dangle-1.bench.example.com", "gone.compact.test")]
    assert result.unverified == [] and result.wildcards == {}
    assert result.gone == ["old-1.bench.example.com"]       # a known name that doesn't exist, confirmed the compact way



# --- each resolver on its own (the trusted resolvers' line) ---

def test_each_resolver_is_described_in_list_order_with_its_failures_by_kind():
    pool = ResolverPool.fixed(["1.1.1.1", "8.8.8.8", "9.9.9.9"], 50)
    for _ in range(3):
        pool.record(EngineResult(Outcome.NXDOMAIN, None, "1.1.1.1"))
    pool.record(EngineResult(Outcome.NOERROR, None, "9.9.9.9"))
    pool.record(failed("9.9.9.9", rcode=2))
    pool.record(failed("9.9.9.9", rcode=2))
    pool.record(timeout("9.9.9.9"))
    pool.record(failed("9.9.9.9"))                  # other failure: listed last, as in the summaries (not alphabetically)
    assert pool.describe_each() == ("1.1.1.1: 3 lookups, 0% unanswered; 8.8.8.8: 0 lookups; "
                                    "9.9.9.9: 5 lookups, 80% unanswered (1 no answer, 2 server failure, 1 other failure)")



# --- the trusted resolvers: a pacer each, and whoever can go soonest (checkpoint G-d) ---

def make_trusted(servers=("192.0.2.1", "192.0.2.2"), max_rate=10, messages=None, context=None):
    clock = FakeClock()
    trusted = TrustedResolvers(list(servers), max_rate, report=messages.append if messages is not None else None,
                               context=context, clock=clock, sleep=clock.sleep)
    return trusted, clock


def test_each_trusted_resolver_has_its_own_pacer_from_the_maximum_down_to_one():
    trusted, _ = make_trusted(max_rate=50)
    assert [(p.max_rate, p.min_rate, p.rate) for p in trusted.pacers.values()] == [(50, TRUSTED_MIN_RATE, 50)] * 2
    assert TRUSTED_MIN_RATE == 1 and trusted.active == ["192.0.2.1", "192.0.2.2"]


def test_a_slow_trusted_resolver_does_not_hold_the_others_back():
    # 192.0.2.2 has slowed down to 1/s: lookups go to 192.0.2.1 meanwhile, instead of waiting a second for every second one
    trusted, clock = make_trusted(max_rate=10)
    trusted.pacers["192.0.2.2"].rate = 1
    start = clock.now

    async def turns(count):
        return [(await trusted.take_turn())[0] for _ in range(count)]

    servers = run(turns(12))
    assert servers.count("192.0.2.2") <= 2 and servers.count("192.0.2.1") >= 10
    assert clock.now - start <= 1.0 + 1e-9      # in strict turns, 12 lookups would take about 6 s


def test_with_equal_rates_they_share_the_lookups():
    trusted, _ = make_trusted(max_rate=10)

    async def turns(count):
        return [(await trusted.take_turn())[0] for _ in range(count)]

    servers = run(turns(10))
    assert servers.count("192.0.2.1") == servers.count("192.0.2.2") == 5


def test_a_trusted_resolver_slows_down_on_its_own_failures():
    messages = []
    trusted, _ = make_trusted(max_rate=10, messages=messages, context=lambda: "wildcard probing 0m06s, 111/2,336")

    async def fail_on_the_second(count):
        for _ in range(count):
            server, started_with = await trusted.take_turn()
            outcome = Outcome.TIMEOUT if server == "192.0.2.2" else Outcome.NXDOMAIN
            trusted.record(EngineResult(outcome, None, server), started_with)

    run(fail_on_the_second(200))
    assert trusted.pacers["192.0.2.2"].rate == 5 and trusted.pacers["192.0.2.1"].rate == 10
    assert messages == ["trusted 192.0.2.2: slowing down (wildcard probing 0m06s, 111/2,336): 10 -> 5 lookups/s "
                        "(100% of the last 100 lookups got no answer)"]


def test_an_error_answer_counts_as_no_answer_for_a_trusted_pacer():
    trusted, _ = make_trusted(max_rate=10)
    pacer = trusted.pacers["192.0.2.1"]
    for _ in range(100):
        trusted.record(failed("192.0.2.1", rcode=2), pacer.rate_changes)
    assert pacer.rate == 5


def test_a_trusted_lookup_is_counted_like_the_pool_and_told_to_its_pacer():
    trusted, _ = make_trusted()
    trusted.record(timeout("192.0.2.1"), 0)
    trusted.record(timeout("192.0.2.1"))          # without a turn: counted, but its pacer isn't told
    state = trusted.states["192.0.2.1"]
    pacer = trusted.pacers["192.0.2.1"]
    assert (state.asked, state.unanswered, pacer.window, pacer.lookups) == (2, 2, [False], 1)


def test_the_trusted_line_ends_with_each_ones_average_rate():
    # decision Q4: the average since they were set up; the rate a pacer "ended at" said little (every phase restarts it)
    trusted, clock = make_trusted(max_rate=50)
    for _ in range(25):
        trusted.record(EngineResult(Outcome.NXDOMAIN, None, "192.0.2.1"), 0)
    clock.now = trusted.since + 2.0         # 25 lookups in 2 seconds
    assert trusted.describe_each() == ("192.0.2.1: 25 lookups, 0% unanswered, average 12.5/s; "
                                       "192.0.2.2: 0 lookups, average 0/s")


def test_a_rate_limited_trusted_resolver_slows_down_and_the_other_takes_over(tmp_path, capsys):
    # 127.0.0.1 answers at most LIMITED_RATE queries a second (like 9.9.9.9), 127.0.0.2 everything; both are trusted, at
    # up to 100/s each. 450 wildcard probes go through them: the limited one drops most of what it gets past its limit,
    # its pacer slows it down, and the other carries the rest (never set aside here: this is about the pacers). The pool (127.0.0.3) only resolves the names
    names = [f"a.p{i}.bench.example.com" for i in range(150)]
    result, (limited, honest, _) = pool_run(tmp_path, ["limited", "honest", "honest"], names, unlisted=2, resolver_rtypes=["A"],
                                            trusted_resolvers=["127.0.0.1", "127.0.0.2"], trusted_rate=100, trusted_faults_in_a_row=1000)
    assert result.complete and result.unknown_parents == set() and result.wildcards == {}
    lines = capsys.readouterr().err.splitlines()
    assert any(line.startswith("trusted 127.0.0.1: slowing down (wildcard probing ") for line in lines)
    assert not any(line.startswith("trusted 127.0.0.2: slowing down") for line in lines)
    assert honest.counts["received"] > limited.counts["received"]
    final = next(line for line in lines if line.startswith("trusted resolvers: "))
    assert re.search(r"127\.0\.0\.1: [\d,]+ lookups, \d+% unanswered \([\d,]+ no answer\), average [\d.]+/s", final)



# --- the pool's tuning values (checkpoint I) ---

def test_one_timeout_can_be_enough_to_drop():
    pool, _, _ = checked_pool(timeouts_in_a_row=1)
    pool.at_fault(timeout("192.0.2.1"))
    assert pool.active == ["192.0.2.2"]


def test_the_low_pool_warning_share_can_be_set():
    warnings = []
    pool, _, _ = checked_pool(count=4, warn=warnings.append, low_share=0.6)
    pool.at_fault(failed("192.0.2.1", rcode=5))      # 3 of 4 left: not fewer than 60% yet
    assert warnings == []
    pool.at_fault(failed("192.0.2.2", rcode=5))      # 2 of 4: fewer than 60%
    assert len(warnings) == 1 and warnings[0].startswith("only 2 of the 4")


def test_the_canaries_check_at_most_canary_in_flight_at_once():
    kinds = {f"192.0.2.{i}": "honest" for i in range(1, 21)}
    fake = FakeResolvers(kinds)
    in_flight, most = 0, 0

    async def counting_ask(server, name, rtype):
        nonlocal in_flight, most
        in_flight += 1
        most = max(most, in_flight)
        try:
            await asyncio.sleep(0.001)
            return await fake.ask(server, name, rtype)
        finally:
            in_flight -= 1

    pool = ResolverPool(list(kinds), 10, ask=counting_ask, shuffle=lambda servers: None, canary_in_flight=3)
    run(pool.check_all())
    assert pool.passed == 20 and most == 3 * 2       # 3 resolvers at once, 2 canaries each


def test_trusted_resolvers_take_their_minimum_rate_and_pacer_settings():
    trusted = TrustedResolvers(["192.0.2.1"], 40, min_rate=5, pacer_settings={"window_size": 20, "slow_down_share": 0.4})
    pacer = trusted.pacers["192.0.2.1"]
    assert (pacer.max_rate, pacer.min_rate, pacer.window_size, pacer.slow_down_share) == (40, 5, 20, 0.4)


def test_a_list_younger_than_the_stale_days_gets_no_warning(tmp_path, capsys):
    resolvers = tmp_path / "resolvers.txt"
    resolvers.write_text("127.0.0.1\n")
    ten_days_ago = time.time() - 10 * 86400
    os.utime(resolvers, (ten_days_ago, ten_days_ago))
    with StubServer() as stub:
        resolver = HuginnResolver(HuginnConfig(scope=["example.com", "*.example.com"], resolvers_path=resolvers, resolver_rate=1_000_000,
                                               resolver_workers=20, per_resolver_rate=10_000, resolver_timeout=0.3,
                                               trusted_resolvers=["127.0.0.1"], resolver_list_stale_days=30))
        resolver.engine.port = stub.port
        resolver.resolve_all(NAMES[:2])
    assert "days old" not in capsys.readouterr().err


def test_the_pool_tells_who_it_drops_and_why():
    dropped = []
    pool, _, _ = checked_pool(count=3, timeouts_in_a_row=2, on_drop=lambda server, why: dropped.append((server, why)))
    pool.at_fault(failed("192.0.2.1", rcode=5))
    pool.at_fault(timeout("192.0.2.2"))         # one timeout: not dropped yet
    pool.at_fault(timeout("192.0.2.2"))
    pool.lied("192.0.2.3")
    assert dropped == [("192.0.2.1", REFUSED), ("192.0.2.2", NO_ANSWER), ("192.0.2.3", "lied")]


# --- networks left out of the pool (checkpoint Q2, decision P2 A) ---

def test_resolvers_in_excluded_networks_are_left_out():
    from Huginn.HuginnResolverPool import split_by_networks
    kept, left_out = split_by_networks(["162.159.0.10", "192.0.2.53", "2606:4700::1111", "2001:db8::53", "172.64.32.104"],
                                       ["162.158.0.0/15", "172.64.0.0/13", "2606:4700::/32"])
    assert kept == ["192.0.2.53", "2001:db8::53"]
    assert left_out == ["162.159.0.10", "2606:4700::1111", "172.64.32.104"]


def test_no_networks_leaves_everyone_in():
    from Huginn.HuginnResolverPool import split_by_networks
    assert split_by_networks(["162.159.0.10"], []) == (["162.159.0.10"], [])


def test_a_run_never_puts_an_excluded_resolver_in_its_pool(tmp_path):
    from Huginn.HuginnConfig import HuginnConfig
    from Huginn.HuginnResolver import HuginnResolver
    path = tmp_path / "resolvers.txt"
    path.write_text("162.159.0.10\n192.0.2.53\n")
    resolver = HuginnResolver(HuginnConfig(scope=["example.com", "*.example.com"], resolvers_path=path))
    assert (resolver.pool_servers, resolver.excluded_resolvers) == (["192.0.2.53"], ["162.159.0.10"])
    assert resolver.engine.servers == ["192.0.2.53"]


def test_a_list_with_only_excluded_resolvers_says_how_to_use_them_anyway(tmp_path):
    from Huginn.HuginnConfig import HuginnConfig
    from Huginn.HuginnResolver import HuginnResolver
    path = tmp_path / "resolvers.txt"
    path.write_text("162.159.0.10\n")
    with pytest.raises(ValueError, match="every resolver .* is in pool_exclude_networks.*--pool-exclude-networks with nothing after it"):
        HuginnResolver(HuginnConfig(scope=["example.com", "*.example.com"], resolvers_path=path))


# --- unconfirmable claims (checkpoint Q3, decision P2 B) ---

def unconfirmable_pool(threshold=3):
    from Huginn.HuginnResolverPool import ResolverPool
    pool = ResolverPool(["192.0.2.1", "192.0.2.2"], 10, ask=None, unconfirmed_claims=threshold)
    pool.active = list(pool.states)
    pool.passed = 2
    return pool


def test_a_resolver_is_dropped_after_too_many_claims_nobody_could_confirm():
    pool = unconfirmable_pool(threshold=3)
    pool.unconfirmed("192.0.2.1")
    pool.unconfirmed("192.0.2.1")
    assert not pool.states["192.0.2.1"].dropped          # an old cache gets some slack
    pool.unconfirmed("192.0.2.1")
    state = pool.states["192.0.2.1"]
    assert (state.dropped, state.dropped_for, pool.unconfirmable, pool.active) == (True, "unconfirmable", 1, ["192.0.2.2"])
    pool.unconfirmed("192.0.2.1")                       # counted once
    assert pool.unconfirmable == 1


def test_only_resolvers_dropped_for_what_they_claimed_are_discredited():
    pool = unconfirmable_pool(threshold=1)
    pool.unconfirmed("192.0.2.1")
    pool.lied("192.0.2.2")
    assert pool.discredited("192.0.2.1") and pool.discredited("192.0.2.2")
    other = unconfirmable_pool()
    other._drop(other.states["192.0.2.1"], "refused")
    assert not other.discredited("192.0.2.1") and not other.discredited("192.0.2.2")



def test_each_trusted_resolvers_failures_are_described_by_kind():
    trusted, _ = make_trusted()
    for outcome, rcode in [(Outcome.TIMEOUT, None), (Outcome.TIMEOUT, None), (Outcome.FAILED, dns.rcode.SERVFAIL), (Outcome.NXDOMAIN, None)]:
        trusted.record(EngineResult(outcome, None, "192.0.2.1", rcode=rcode), 0)
    assert trusted.describe_failure_kinds("192.0.2.1") == "2 no answer, 1 server failure"
    assert trusted.describe_failure_kinds("192.0.2.2") == ""


# --- the gate (Bifrost) ---

def test_every_query_the_resolvers_received_went_through_the_gate(tmp_path):
    # the canaries, the probes, the names, the referee and the confirmations: what arrived is what the gate counted
    gate = Gate(Rules(scope=["example.com", "*.example.com"]))
    _, servers = pool_run(tmp_path, ["honest", "honest", "hijack", "liar", "refuse_target"], NAMES + ["lie-1.bench.example.com"], input_names=["www.example.com"], gate=gate)
    received = sum(server.counts["received"] for server in servers)
    assert received == gate.record.lookups > 50 and gate.refused == 0
    canaries = gate.record.counts["one.one", "own check"] + gate.record.counts["example.com", "own check"]
    others = gate.record.counts["example.com", "third party"]       # who are its nameservers?
    assert canaries == 2 * len(servers) and others == 1 and gate.record.counts["example.com", "in scope"] == received - canaries - others


def test_a_name_the_gate_refuses_is_given_up_on_without_blaming_anyone(tmp_path):
    # Huginn refuses such names itself before a run starts; this is what happens if that ever goes wrong
    warnings = []
    gate = Gate(Rules(scope=["*.bench.example.com"]), warn=warnings.append)
    result, servers = pool_run(tmp_path, ["honest", "honest"], ["hit-1.bench.example.com"], input_names=["hit-2.example.com"], gate=gate, wildcard_detection=False)
    assert [d.name for d in result.resolved] == ["hit-1.bench.example.com"] and "hit-2.example.com" in {f.name for f in result.failed}
    assert (result.complete, result.liars) == (True, []) and gate.refused > 0
    assert sum(server.counts["received"] for server in servers) == gate.record.lookups


class Listener:
    # stands in for a pacer, and for the trusted resolvers: writes down what it hears about lookups
    def __init__(self):
        self.heard = []

    async def wait_turn(self):
        return 0

    async def take_turn(self, instead_of=None):
        return "192.0.2.1", 0

    def second_opinions(self, server):
        return []

    def record(self, *args, **kwargs):
        self.heard.append(args)


@pytest.mark.parametrize("outcome, heard", [(Outcome.REFUSED, 0), (Outcome.TIMEOUT, 1)])
@pytest.mark.parametrize("trusted", [False, True])
def test_a_refusal_says_nothing_about_the_target_or_a_resolver(outcome, heard, trusted):
    # a timeout does: it slows the run down, and the trusted resolver that was asked
    class Engine:
        pool = None

        async def query(self, name, rtype, attempt=0, server=None, besides=None, reason=None, direct=False):
            return EngineResult(outcome, None, server or "")
    resolver = HuginnResolver(HuginnConfig(scope=["*.example.com"]))
    pacer, resolver.engine, resolver.trusted = Listener(), Engine(), Listener() if trusted else None
    result = asyncio.run(resolver.lookups.lookup("www.example.com", [A], pacer, trusted=trusted))
    assert result.failed_types == [A] and len(pacer.heard) == heard
    assert not trusted or len(resolver.trusted.heard) == heard



# --- the trusted resolvers check each other (HF-1) ---

ONE, TWO, THREE = "192.0.2.1", "192.0.2.2", "192.0.2.3"


def make_standing(servers=(ONE, TWO, THREE), told=None, **settings):
    clock = FakeClock()
    settings = {"faults_in_a_row": 3, "bench_seconds": 60, "silent_seconds": 2, **settings}
    trusted = TrustedResolvers(list(servers), 100, clock=clock, sleep=clock.sleep, event=told.append if told is not None else None, **settings)
    return trusted, clock


def fail_silently(trusted, clock, server=ONE, faults=3, seconds=2.0):
    # faults of one server, evenly spread over seconds
    for index in range(faults):
        if index:
            clock.now += seconds / (faults - 1)
        trusted.at_fault(timeout(server))


def next_servers(trusted, count, **how):
    async def turns():
        return [(await trusted.take_turn(**how))[0] for _ in range(count)]
    return run(turns())


def test_one_that_keeps_failing_what_others_answer_is_set_aside():
    told = []
    trusted, clock = make_standing(told=told)
    fail_silently(trusted, clock)
    assert trusted.is_aside(ONE) and not trusted.is_aside(TWO)
    assert ONE not in next_servers(trusted, 20)
    assert told == [f"trusted {ONE} set aside: it failed 3 questions in a row that another one answered. It gets one every 60 s until it answers"]


def test_fewer_faults_or_faults_close_together_dont_set_it_aside():
    trusted, clock = make_standing()
    fail_silently(trusted, clock, faults=2, seconds=30)
    assert not trusted.is_aside(ONE)
    # a burst over the limit of a resolver that only allows so many per second: that is for its pacer
    trusted, clock = make_standing()
    fail_silently(trusted, clock, faults=50, seconds=1.9)
    assert not trusted.is_aside(ONE)


def test_an_answer_ends_the_row_and_its_time():
    trusted, clock = make_standing()
    fail_silently(trusted, clock, faults=2)
    trusted.record(EngineResult(Outcome.NXDOMAIN, None, ONE))
    clock.now += 10
    trusted.at_fault(timeout(ONE))          # the first of a new row: neither the count nor the time of the old one counts
    assert (trusted.standings[ONE].faults, trusted.standings[ONE].faults_in_a_row) == (3, 1)
    clock.now += 1.9
    trusted.at_fault(timeout(ONE))
    trusted.at_fault(timeout(ONE))
    assert not trusted.is_aside(ONE)


def test_a_failure_is_no_answer():
    trusted, clock = make_standing()
    fail_silently(trusted, clock, faults=2)
    trusted.record(failed(ONE, rcode=2))
    assert trusted.standings[ONE].faults_in_a_row == 2


def test_set_aside_it_gets_one_question_per_wait_until_it_answers():
    told = []
    trusted, clock = make_standing(told=told)
    fail_silently(trusted, clock)
    clock.now += 59
    assert ONE not in next_servers(trusted, 10)
    clock.now = trusted.standings[ONE].aside_until
    assert next_servers(trusted, 10).count(ONE) == 1        # one question, and the next one 60 s after it
    trusted.at_fault(timeout(ONE))                          # no answer: still aside, and not told again
    assert trusted.is_aside(ONE) and len(told) == 1 and trusted.standings[ONE].times_aside == 1
    clock.now += 60
    assert next_servers(trusted, 10).count(ONE) == 1
    trusted.record(EngineResult(Outcome.NOERROR, None, ONE))
    assert not trusted.is_aside(ONE) and told[1:] == [f"trusted {ONE} answers again"]
    assert next_servers(trusted, 30).count(ONE) >= 9


def test_an_answer_to_an_earlier_question_doesnt_bring_it_back():
    # on 8451.com one brought Google back 8 milliseconds after it was set aside
    trusted, clock = make_standing()
    fail_silently(trusted, clock)
    trusted.record(EngineResult(Outcome.NXDOMAIN, None, ONE))
    assert trusted.is_aside(ONE)
    clock.now = trusted.standings[ONE].aside_until
    next_servers(trusted, 10)
    trusted.record(EngineResult(Outcome.NXDOMAIN, None, ONE))
    assert not trusted.is_aside(ONE)
    fail_silently(trusted, clock)           # and the next time it is the same again
    trusted.record(EngineResult(Outcome.NXDOMAIN, None, ONE))
    assert trusted.is_aside(ONE)


def test_a_retry_isnt_held_against_it():
    # a name that failed before is probably in a broken corner of the zone
    trusted, clock = make_standing()
    for _ in range(10):
        clock.now += 1
        trusted.at_fault(timeout(ONE), judge=False)
    assert not trusted.is_aside(ONE) and (trusted.standings[ONE].faults, trusted.standings[ONE].faults_in_a_row) == (10, 0)


def test_with_all_of_them_set_aside_questions_still_go_out():
    trusted, clock = make_standing(servers=(ONE, TWO))
    fail_silently(trusted, clock, ONE)
    fail_silently(trusted, clock, TWO)
    assert set(next_servers(trusted, 10)) == {ONE, TWO}


def test_a_second_opinion_comes_from_the_one_that_failed_least():
    # THREE just failed a few: often another address of the same company, which fails along with it
    trusted, clock = make_standing()
    trusted.at_fault(timeout(THREE))
    assert next_servers(trusted, 5, instead_of=ONE) == [TWO] * 5
    assert next_servers(trusted, 5, instead_of=TWO) == [ONE] * 5


def test_among_equals_the_one_that_can_go_soonest_gives_the_second_opinion():
    trusted, _ = make_standing()
    assert next_servers(trusted, 4, instead_of=ONE) == [TWO, THREE, TWO, THREE]


def test_one_set_aside_gives_no_second_opinion():
    trusted, clock = make_standing(servers=(ONE, TWO))
    assert trusted.second_opinions(ONE) == [TWO]
    fail_silently(trusted, clock, TWO)
    assert trusted.second_opinions(ONE) == []
    # set aside while the question waited for its turn: it still goes to another one than the one that failed
    assert next_servers(trusted, 1, instead_of=ONE) == [TWO]


def test_a_new_phase_leaves_it_aside():
    trusted, clock = make_standing()
    fail_silently(trusted, clock)
    trusted.restart()
    assert trusted.is_aside(ONE)


def test_the_line_says_how_often_another_answered_for_it():
    trusted, clock = make_standing(servers=(ONE, TWO))
    fail_silently(trusted, clock)
    line = trusted.describe_each()
    assert line == f"{ONE}: 0 lookups, average 0/s, 3 answered by another, set aside 1 times; {TWO}: 0 lookups, average 0/s"


def test_a_trusted_resolver_that_goes_silent_doesnt_slow_the_run_down(tmp_path, capsys):
    # the slow run of 2026-12-26 on a small scale: one trusted resolver answers nothing, the pool loses a part of its questions.
    # The silent one is set aside, the other one answers, and the run's own rate never changes
    names = [f"n{i}.bench.example.com" for i in range(400)]
    result, (silent, honest, *_) = pool_run(tmp_path, ["dead", "honest", "honest", "limited"], names, unlisted=2, resolver_rtypes=["A"],
                                            trusted_resolvers=["127.0.0.1", "127.0.0.2"], trusted_rate=1000, resolver_rate=500,
                                            pool_timeouts_in_a_row=1000, network_check=False)
    assert result.complete and result.failed == [] and result.unknown_parents == set()
    lines = capsys.readouterr().err.splitlines()
    assert any(line.startswith("trusted 127.0.0.1 set aside") for line in lines)
    assert not any(line.startswith("slowing down") for line in lines)


# --- a second opinion from another network (HF-3) ---

def picks_besides(pool, besides, count=4):
    async def picks():
        return [await pool.pick(besides) for _ in range(count)]
    return run(picks())


def test_a_second_opinion_comes_from_another_network():
    pool = ResolverPool.fixed(["192.0.2.1", "192.0.200.2", "198.51.100.1", "203.0.113.1"], 1_000_000)
    assert picks_besides(pool, "192.0.2.1") == ["198.51.100.1", "203.0.113.1"] * 2      # 192.0.200.2 is in the same /16


def test_without_another_network_there_is_nobody():
    pool = ResolverPool.fixed(["192.0.2.1", "192.0.200.2"], 1_000_000)
    assert picks_besides(pool, "192.0.2.1", 1) == [None]
    assert picks_besides(pool, None, 2) == ["192.0.2.1", "192.0.200.2"]


def test_a_second_opinion_waits_for_its_resolvers_rate_like_any_question():
    clock = FakeClock()
    pool = ResolverPool.fixed(["192.0.2.1", "198.51.100.1"], 10, clock=clock, sleep=clock.sleep)
    start = clock.now
    assert picks_besides(pool, "192.0.2.1", 3) == ["198.51.100.1"] * 3
    assert clock.now - start == pytest.approx(0.2)


# --- which networks leave questions unanswered (HF-5) ---

def test_the_networks_without_answers_are_told_the_worst_first_and_once():
    pool = ResolverPool.fixed(["192.0.2.1", "192.0.200.2", "198.51.100.1", "203.0.113.1"], 10)
    for server, answered, silent in (("192.0.2.1", 1, 2), ("192.0.200.2", 1, 0), ("198.51.100.1", 1, 3), ("203.0.113.1", 1, 0)):
        for _ in range(answered):
            pool.record(EngineResult(Outcome.NXDOMAIN, None, server))
        for _ in range(silent):
            pool.record(timeout(server))
    assert pool.networks_lately() == "5 of 9 questions (56%) got no answer: 198.51.0.0/16 3 of 4 (75%), 192.0.0.0/16 2 of 4 (50%)"
    assert pool.networks_lately() is None


def test_only_the_worst_few_networks_are_named():
    pool = ResolverPool.fixed([f"192.{i}.0.1" for i in range(8)], 10)
    for i in range(8):
        for _ in range(i + 1):
            pool.record(failed(f"192.{i}.0.1", rcode=2))
    text = pool.networks_lately(top=2)
    assert text == "36 of 36 questions (100%) got no answer: 192.7.0.0/16 8 of 8 (100%), 192.6.0.0/16 7 of 7 (100%)"


def test_answers_alone_are_nothing_to_tell():
    pool = ResolverPool.fixed(["192.0.2.1"], 10)
    pool.record(EngineResult(Outcome.NXDOMAIN, None, "192.0.2.1"))
    assert pool.networks_lately() is None


# --- dropped resolvers come back when too few are left ---

R1, R2, R3, R4 = (f"192.0.2.{i}" for i in range(1, 5))


def refilling_pool(wanted=3, count=4, **settings):
    # wanted: the run's rate. With fewer resolvers in use, each would get more than one question a second
    return checked_pool(count=count, wanted=wanted, return_after=2.0, timeouts_in_a_row=1, **settings)


def test_with_fewer_than_the_rate_dropped_resolvers_come_back():
    pool, _, clock = refilling_pool()
    pool.at_fault(timeout(R1))
    clock.now += 100
    pool.refill()
    assert pool.active == [R2, R3, R4]              # 3 left for 3 a second: enough
    pool.at_fault(timeout(R2))
    pool.refill()
    assert pool.active == [R3, R4, R1] and pool.returned == 1       # only as many as needed, and the one that was out longest
    assert not pool.states[R1].dropped and pool.states[R1].dropped_for is None and pool.dropped() == 1


def test_a_dropped_resolver_stays_out_for_a_while_and_longer_every_time():
    pool, _, clock = refilling_pool(wanted=4)
    for wait in (2, 4, 8, 16):
        pool.at_fault(timeout(R1))
        clock.now += wait - 0.001
        pool.refill()
        assert R1 not in pool.active
        clock.now += 0.001
        pool.refill()
        assert R1 in pool.active


def test_one_that_comes_back_starts_with_a_clean_slate():
    pool, _, clock = checked_pool(count=2, wanted=2, return_after=2.0, timeouts_in_a_row=2)
    for _ in range(2):
        pool.at_fault(timeout(R1))
    clock.now += 2
    pool.refill()
    pool.at_fault(timeout(R1))
    assert R1 in pool.active


def test_a_resolver_that_refused_may_come_back_too():
    pool, _, clock = refilling_pool(wanted=4)
    pool.at_fault(failed(R1, rcode=5))
    clock.now += 2
    pool.refill()
    assert R1 in pool.active


@pytest.mark.parametrize("before", [True, False])
def test_a_liar_never_comes_back(before):
    # also when the lie only showed after it was dropped for something else
    pool, _, clock = refilling_pool(wanted=4)
    for shown in (before, not before):
        pool.lied(R1) if shown else pool.at_fault(timeout(R1))
    clock.now += 1000
    pool.refill()
    assert R1 not in pool.active and pool.returned == 0 and pool.out == []


@pytest.mark.parametrize("before", [True, False])
def test_nor_does_one_that_claims_what_nobody_can_confirm(before):
    pool, _, clock = refilling_pool(wanted=4, unconfirmed_claims=1)
    for shown in (before, not before):
        pool.unconfirmed(R1) if shown else pool.at_fault(timeout(R1))
    clock.now += 1000
    pool.refill()
    assert R1 not in pool.active


def test_an_unusable_one_doesnt_keep_the_next_one_out():
    pool, _, clock = refilling_pool(wanted=3)
    pool.at_fault(timeout(R1))
    pool.lied(R1)
    pool.at_fault(timeout(R2))
    clock.now += 2
    pool.refill()
    assert pool.active == [R3, R4, R2]


def test_without_a_rate_nobody_comes_back():
    pool, _, clock = checked_pool(timeouts_in_a_row=1)
    pool.at_fault(timeout(R1))
    clock.now += 1000
    pool.refill()
    assert pool.active == [R2]


def test_an_empty_pool_fills_up_again_and_warns_once():
    warnings = []
    pool, _, clock = refilling_pool(count=2, warn=warnings.append)
    for _ in range(3):
        for server in list(pool.active):
            pool.at_fault(timeout(server))
        assert pool.active == []
        clock.now += 100
        pool.refill()
        assert set(pool.active) == {R1, R2}
    assert len(warnings) == 1 and warnings[0].endswith("through the trusted resolvers alone, until some come back")


def test_a_pool_of_liars_promises_nothing():
    warnings = []
    pool, _, _ = refilling_pool(count=1, warn=warnings.append)
    pool.lied(R1)
    assert len(warnings) == 1 and warnings[0].endswith("through the trusted resolvers alone")


def test_a_run_brings_them_back(tmp_path, capsys):
    # the only public resolver drops a third of what it gets, and one timeout is enough to be dropped: it comes back again and again
    names = [f"n{i}.bench.example.com" for i in range(300)]
    result, _ = pool_run(tmp_path, ["honest", "limited"], names, unlisted=1, resolver_rtypes=["A"], pool_timeouts_in_a_row=1, retry_cooldown=0.05,
                         resolver_rate=300, trusted_rate=1000, network_check=False, wildcard_detection=False)
    assert result.complete and result.failed == []
    lines = capsys.readouterr().err.splitlines()
    assert any(re.search(r"\d+ resolvers dropped, of which \d+ came back", line) for line in lines)


def test_the_run_wants_as_many_as_its_rate_and_passes_the_wait(tmp_path, monkeypatch):
    seen = {}
    real = ResolverPool.__init__

    def watching(self, *args, **kwargs):
        seen.update(kwargs) if "wanted" in kwargs else None
        real(self, *args, **kwargs)
    monkeypatch.setattr(ResolverPool, "__init__", watching)
    pool_run(tmp_path, ["honest", "honest"], NAMES[:2], resolver_rate=700, retry_cooldown=0.7)
    assert (seen["wanted"], seen["return_after"]) == (700, 0.7)


def test_a_question_for_the_trusted_resolvers_doesnt_touch_the_pool():
    from Huginn.HuginnLookup import Lookups
    from Huginn.HuginnTrusted import TrustedResolvers as Trusted

    class Engine:
        pool = checked_pool(timeouts_in_a_row=1, wanted=2, return_after=0.0)[0]

        async def query(self, name, rtype, attempt=0, server=None, besides=None, reason=None, direct=False):
            return EngineResult(Outcome.NXDOMAIN, None, server or R2)
    engine = Engine()
    engine.pool.at_fault(timeout(R1))
    lookups = Lookups(engine, [A])
    lookups.trusted = Trusted([THREE], 1_000_000)
    asyncio.run(lookups.lookup("www.example.com", [A], trusted=True))
    assert R1 not in engine.pool.active
    asyncio.run(lookups.lookup("www.example.com", [A]))
    assert R1 in engine.pool.active


def test_the_report_says_how_often_they_came_back():
    from Huginn.HuginnReport import RunReport
    from Huginn.HuginnClaims import Claims
    from Huginn.HuginnLookup import Lookups
    from Huginn.HuginnResults import ResolverResult

    class Engine: pass
    pool, _, clock = refilling_pool(wanted=4)
    engine = Engine()
    engine.pool = pool
    report = RunReport(HuginnConfig(scope=["example.com"]), Lookups(engine, [A]), Claims(lambda *args, **kwargs: None), 4, 0)

    def left_at_the_end():
        _, _, sections = report.at_the_end(ResolverResult([], [], {}, []), [], 1, 1, "1s")
        return next(row for section in sections for row in section.rows if row[0] == "left at the end")
    assert left_at_the_end() == ("left at the end", "4", "")
    pool.at_fault(timeout(R1))
    clock.now += 2
    pool.refill()
    assert left_at_the_end() == ("left at the end", "4", "after dropped ones came back 1 times")
