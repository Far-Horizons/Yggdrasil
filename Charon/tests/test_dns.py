import asyncio
import pytest
from Bifrost import BifrostDNS
from Bifrost.BifrostGate import IN_SCOPE, Gate, ThirdParty
from Charon import CharonDNS, CharonResults
from Charon.CharonDNS import DnsChecker, in_own_zone, registrable_domain
from Charon.CharonResults import Candidate, Finding, Kind, Record
from Heimdall.HeimdallDecision import Rules

SCOPE = ["example.com", "*.example.com"]


# --- names ---

@pytest.mark.parametrize("name, expected", [
    ("x.oldcdn-company.net", "oldcdn-company.net"),
    ("a.b.example.co.uk", "example.co.uk"),
    ("bucket.s3.amazonaws.com", "amazonaws.com"),
    ("co.uk", None),
])
def test_registrable_domain(name, expected):
    assert registrable_domain(name) == expected


def dangling(name, target, kind=Kind.DANGLING):
    records = [] if kind == Kind.DANGLING_WILDCARD else [Record(name, "CNAME", target)]
    return Candidate(name=name, source="input", kind=kind, records=records, target=target)


@pytest.mark.parametrize("candidate, scope, expected", [
    (dangling("shop.example.com", "gone.example.com"), SCOPE, True),                 # inside the scope
    (dangling("shop.example.com", "gone.example.net"), SCOPE, False),                # someone else's domain
    (dangling("shop.dev.example.com", "x.example.com", ), ["dev.example.com"], True),  # outside the scope, but the same registrable domain
    (dangling("*.dwild.example.com", "nothing.example.com", Kind.DANGLING_WILDCARD), SCOPE, True),
    (dangling("shop.example.com", "x.azurewebsites.net"), SCOPE, False),
    (dangling("shop.example.com", "x.example-cdn.net"), ["*.example.com", "*.example-cdn.net"], True),   # another domain, but in the scope
    # owning a name isn't the same as it being in scope: whoever has an exact host, or a wildcard's own domain, decides what lies below it
    (dangling("shop.example.com", "x.shop.example-cdn.net"), ["*.example.com", "shop.example-cdn.net"], True),
    (dangling("shop.example.com", "example-cdn.net"), ["*.example.com", "*.example-cdn.net"], True),
    (dangling("shop.example.com", "other.example-cdn.net"), ["*.example.com", "shop.example-cdn.net"], False),
])
def test_own_zone(candidate, scope, expected):
    assert in_own_zone(candidate, scope) is expected


# --- the checks, with a stand-in for the lookups ---

def checker(answers, resolvers=("192.0.2.1",), concurrency=10):
    # answers: (name, type) -> "exists" / "failed"; everything else NXDOMAIN. Never sends a query
    checker = DnsChecker(Gate(Rules(scope=SCOPE)), list(resolvers), timeout=1, concurrency=concurrency)
    checker.asked, checker.reasons = [], []

    async def fake_lookup(gate, name, rtype, resolver_ip, timeout, reason):
        checker.asked.append((name, rtype, resolver_ip))
        checker.reasons.append(reason)
        return answers.get((name, rtype, resolver_ip), answers.get((name, rtype), "nxdomain"))
    return checker, fake_lookup


def run_check(monkeypatch, candidate, answers, **settings):
    dns_checker, fake = checker(answers, **settings)
    monkeypatch.setattr(CharonDNS, "lookup", fake)
    return asyncio.run(dns_checker.check(candidate)), dns_checker


def test_a_target_still_missing_under_a_free_domain(monkeypatch):
    check, used = run_check(monkeypatch, dangling("cdn.example.com", "x.oldcdn-company.net"), {})
    assert (check.target, check.domain, check.domain_status, check.own_zone) == ("nxdomain", "oldcdn-company.net", "unregistered", False)
    assert used.asked == [("x.oldcdn-company.net", "A", "192.0.2.1"), ("oldcdn-company.net", "NS", "192.0.2.1")]


def test_a_target_under_a_registered_domain(monkeypatch):
    check, _ = run_check(monkeypatch, dangling("app.example.com", "app.azurewebsites.net"), {("azurewebsites.net", "NS"): "exists"})
    assert check.domain_status == "registered"


def test_a_target_that_exists_now_needs_no_domain_check(monkeypatch):
    check, used = run_check(monkeypatch, dangling("app.example.com", "app.azurewebsites.net"), {("app.azurewebsites.net", "A"): "exists"})
    assert (check.target, check.domain_status) == ("exists", None)
    assert len(used.asked) == 1


def test_a_target_in_the_own_zone_needs_no_domain_check(monkeypatch):
    check, used = run_check(monkeypatch, dangling("dangling.example.com", "gone.example.com"), {})
    assert (check.target, check.own_zone, check.domain, check.domain_status) == ("nxdomain", True, "example.com", None)
    assert used.asked == [("gone.example.com", "A", "192.0.2.1")]


def test_a_failed_domain_lookup_is_failed_not_unregistered(monkeypatch):
    check, _ = run_check(monkeypatch, dangling("cdn.example.com", "x.oldcdn-company.net"), {("oldcdn-company.net", "NS"): "failed"})
    assert check.domain_status == "failed"


def test_a_failed_target_lookup_asks_nothing_more(monkeypatch):
    check, used = run_check(monkeypatch, dangling("cdn.example.com", "x.oldcdn-company.net"), {("x.oldcdn-company.net", "A"): "failed"})
    assert (check.target, check.domain_status) == ("failed", None)
    assert len(used.asked) == 1


def test_each_resolver_is_tried_in_turn_until_one_answers(monkeypatch):
    answers = {("x.provider.net", "A", "192.0.2.1"): "failed", ("x.provider.net", "A", "192.0.2.2"): "exists"}
    check, used = run_check(monkeypatch, dangling("cdn.example.com", "x.provider.net"), answers, resolvers=("192.0.2.1", "192.0.2.2", "192.0.2.3"))
    assert check.target == "exists"
    assert [resolver for _, _, resolver in used.asked] == ["192.0.2.1", "192.0.2.2"]


def test_when_every_resolver_fails_the_lookup_failed(monkeypatch):
    check, used = run_check(monkeypatch, dangling("cdn.example.com", "x.provider.net"), {("x.provider.net", "A"): "failed"}, resolvers=("192.0.2.1", "192.0.2.2"))
    assert check.target == "failed" and used.lookups == 2


def test_check_all_fills_in_dangling_candidates_only(monkeypatch):
    dns_checker, fake = checker({})
    monkeypatch.setattr(CharonDNS, "lookup", fake)
    resolves = Candidate(name="docs.example.com", source="input", kind=Kind.RESOLVES, records=[Record("docs.example.com", "CNAME", "x.github.io")], target="x.github.io")
    findings = [Finding(candidate=dangling("a.example.com", "x.provider.net")), Finding(candidate=resolves),
                Finding(candidate=dangling("*.dwild.example.com", "y.provider.net", Kind.DANGLING_WILDCARD))]
    dns_checker.run(findings)
    assert [f.dns is not None for f in findings] == [True, False, True]


def test_at_most_dns_concurrency_lookups_wait_at_once(monkeypatch):
    dns_checker = DnsChecker(Gate(Rules(scope=SCOPE)), ["192.0.2.1"], timeout=1, concurrency=3)
    waiting = []
    most = []

    async def slow_lookup(gate, name, rtype, resolver_ip, timeout, reason):
        waiting.append(name)
        most.append(len(waiting))
        await asyncio.sleep(0.01)
        waiting.remove(name)
        return "exists"

    monkeypatch.setattr(CharonDNS, "lookup", slow_lookup)
    dns_checker.run([Finding(candidate=dangling(f"n{i}.example.com", f"t{i}.provider.net")) for i in range(10)])
    assert max(most) == 3


# --- why it asks (Bifrost's gate) ---

def test_somebody_elses_name_is_asked_about_because_of_the_name_that_led_there(monkeypatch):
    _, used = run_check(monkeypatch, dangling("cdn.example.com", "x.oldcdn-company.net"), {})
    assert used.reasons == [ThirdParty("cdn.example.com")] * 2         # the target, and the domain it is under
    _, used = run_check(monkeypatch, dangling("*.dwild.example.com", "x.oldcdn-company.net", Kind.DANGLING_WILDCARD), {})
    assert used.reasons == [ThirdParty("*.dwild.example.com")] * 2


def test_a_name_in_scope_needs_no_other_reason(monkeypatch):
    _, used = run_check(monkeypatch, dangling("cdn.example.com", "gone.example.com"), {})
    assert used.reasons == [IN_SCOPE]


def test_a_lookup_the_gate_refuses_failed_and_isnt_tried_elsewhere(monkeypatch):
    # the name that led there isn't in scope: Charon drops those earlier, and the gate would still notice
    warnings, asked = [], []
    dns_checker = DnsChecker(Gate(Rules(scope=SCOPE), warn=warnings.append), ["192.0.2.1", "192.0.2.2"], timeout=1, concurrency=1)
    real = BifrostDNS.lookup

    async def counting(*args):
        asked.append(args[1])
        return await real(*args)
    monkeypatch.setattr(CharonDNS, "lookup", counting)
    check = asyncio.run(dns_checker.check(dangling("cdn.example.org", "x.provider.net")))
    assert (check.target, asked, dns_checker.lookups) == ("failed", ["x.provider.net"], 0) and "neither is cdn.example.org" in warnings[0]


def test_bifrosts_answers_are_the_ones_charon_knows():
    # Charon writes them in takeover.json, so they can't change without it
    assert (BifrostDNS.EXISTS, BifrostDNS.NXDOMAIN, BifrostDNS.FAILED) == (CharonResults.EXISTS, CharonResults.NXDOMAIN, CharonResults.FAILED)
