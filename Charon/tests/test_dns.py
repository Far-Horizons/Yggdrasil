import asyncio
import pytest
from Bifrost import BifrostDNS
from Bifrost.BifrostGate import IN_SCOPE, Gate, ThirdParty
from Charon import CharonDNS, CharonResults
from Charon.CharonDNS import DnsChecker, registrable_domain
from Charon.CharonNames import is_own_name
from Charon.CharonResults import Candidate, Finding, Kind, Record
from Charon.tests.helpers import FakeDns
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
    assert is_own_name(candidate.target, candidate, scope) is expected


# --- the checks, with a stand-in for the lookups ---

def checker(answers, resolvers=("192.0.2.1",), concurrency=10, chains=None):
    fake = FakeDns()
    fake.answers, fake.chains = dict(answers), dict(chains or {})
    checker = DnsChecker(Gate(Rules(scope=SCOPE)), list(resolvers), timeout=1, concurrency=concurrency)
    checker.asked, checker.reasons = fake.asked, fake.reasons
    return checker, fake


def run_check(monkeypatch, candidate, answers, at_service=False, **settings):
    # the name still leads where the file says, unless `chains` says otherwise
    dns_checker, fake = checker(answers, **settings)
    fake.as_in(candidate)
    monkeypatch.setattr(CharonDNS, "chain", fake.chain)
    return asyncio.run(dns_checker.check(candidate, at_service)), dns_checker


def test_a_target_still_missing_under_a_free_domain(monkeypatch):
    check, used = run_check(monkeypatch, dangling("cdn.example.com", "x.oldcdn-company.net"), {})
    assert (check.target, check.domain, check.domain_status, check.own_zone) == ("nxdomain", "oldcdn-company.net", "unregistered", False)
    assert used.asked == [("cdn.example.com", "A", "192.0.2.1"), ("oldcdn-company.net", "NS", "192.0.2.1")]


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
    assert used.asked == [("dangling.example.com", "A", "192.0.2.1")]


def test_a_failed_domain_lookup_is_failed_not_unregistered(monkeypatch):
    check, _ = run_check(monkeypatch, dangling("cdn.example.com", "x.oldcdn-company.net"), {("oldcdn-company.net", "NS"): "failed"})
    assert check.domain_status == "failed"


def test_a_failed_target_lookup_asks_nothing_more(monkeypatch):
    check, used = run_check(monkeypatch, dangling("cdn.example.com", "x.oldcdn-company.net"), {("x.oldcdn-company.net", "A"): "failed"})
    assert (check.target, check.domain_status) == ("failed", None)
    assert [name for name, _, _ in used.asked] == ["cdn.example.com", "x.oldcdn-company.net"]     # the name, and then the target by itself


def test_each_resolver_is_tried_in_turn_until_one_answers(monkeypatch):
    answers = {("x.provider.net", "A", "192.0.2.1"): "failed", ("x.provider.net", "A", "192.0.2.2"): "exists"}
    check, used = run_check(monkeypatch, dangling("cdn.example.com", "x.provider.net"), answers, resolvers=("192.0.2.1", "192.0.2.2", "192.0.2.3"))
    assert check.target == "exists"
    assert [resolver for _, _, resolver in used.asked] == ["192.0.2.1", "192.0.2.2"]


def test_when_every_resolver_fails_the_lookup_failed(monkeypatch):
    check, used = run_check(monkeypatch, dangling("cdn.example.com", "x.provider.net"), {("x.provider.net", "A"): "failed"}, resolvers=("192.0.2.1", "192.0.2.2"))
    assert check.target == "failed" and used.lookups == 4


def test_check_all_looks_at_every_candidate(monkeypatch):
    dns_checker, fake = checker({})
    monkeypatch.setattr(CharonDNS, "chain", fake.chain)
    resolves = Candidate(name="docs.example.com", source="input", kind=Kind.RESOLVES, records=[Record("docs.example.com", "CNAME", "x.github.io")], target="x.github.io")
    findings = [Finding(candidate=dangling("a.example.com", "x.provider.net")), Finding(candidate=resolves),
                Finding(candidate=dangling("*.dwild.example.com", "y.provider.net", Kind.DANGLING_WILDCARD))]
    dns_checker.run(findings)
    assert [f.dns is not None for f in findings] == [True, True, True]


def test_at_most_dns_concurrency_lookups_wait_at_once(monkeypatch):
    dns_checker = DnsChecker(Gate(Rules(scope=SCOPE)), ["192.0.2.1"], timeout=1, concurrency=3)
    waiting = []
    most = []

    async def slow_chain(gate, name, rtype, resolver_ip, timeout, reason):
        waiting.append(name)
        most.append(len(waiting))
        await asyncio.sleep(0.01)
        waiting.remove(name)
        return "exists", [name.replace("n", "t", 1).replace("example.com", "provider.net")]

    monkeypatch.setattr(CharonDNS, "chain", slow_chain)
    dns_checker.run([Finding(candidate=dangling(f"n{i}.example.com", f"t{i}.provider.net")) for i in range(10)])
    assert max(most) == 3


# --- why it asks (Bifrost's gate) ---

def test_somebody_elses_name_is_asked_about_because_of_the_name_that_led_there(monkeypatch):
    _, used = run_check(monkeypatch, dangling("cdn.example.com", "x.oldcdn-company.net"), {})
    assert used.reasons == [IN_SCOPE, ThirdParty("cdn.example.com")]        # the name itself, and the domain its target is under
    _, used = run_check(monkeypatch, dangling("*.dwild.example.com", "x.oldcdn-company.net", Kind.DANGLING_WILDCARD), {})
    assert used.reasons == [IN_SCOPE, ThirdParty("*.dwild.example.com")]


def test_a_name_in_scope_needs_no_other_reason(monkeypatch):
    _, used = run_check(monkeypatch, dangling("cdn.example.com", "gone.example.com"), {})
    assert used.reasons == [IN_SCOPE]


def test_a_lookup_the_gate_refuses_failed_and_isnt_tried_elsewhere(monkeypatch):
    # the name that led there isn't in scope: Charon drops those earlier, and the gate would still notice
    warnings, asked = [], []
    dns_checker = DnsChecker(Gate(Rules(scope=SCOPE), warn=warnings.append), ["192.0.2.1", "192.0.2.2"], timeout=1, concurrency=1)
    real = BifrostDNS.chain

    async def counting(*args):
        asked.append(args[1])
        return await real(*args)
    monkeypatch.setattr(CharonDNS, "chain", counting)
    check = asyncio.run(dns_checker.check(dangling("cdn.example.org", "x.provider.net")))
    assert (check.target, asked, dns_checker.lookups) == ("failed", ["cdn.example.org", "x.provider.net"], 0) and "neither is cdn.example.org" in warnings[1]


def test_bifrosts_answers_are_the_ones_charon_knows():
    # Charon writes them in takeover.json, so they can't change without it
    assert (BifrostDNS.EXISTS, BifrostDNS.NXDOMAIN, BifrostDNS.FAILED) == (CharonResults.EXISTS, CharonResults.NXDOMAIN, CharonResults.FAILED)


# --- the logic review of 2026-12-25: does the name still lead there? ---

def test_a_record_that_was_removed_or_changed_is_noticed(monkeypatch):
    # Charon went by Huginn's file, which can be days old when it comes from the store
    def changed(now, answers=()):
        check, used = run_check(monkeypatch, dangling("cdn.example.com", "x.provider.net"), dict(answers), chains={"cdn.example.com": now})
        return check.changed, check.dead, check.domain_status, [rtype for _, rtype, _ in used.asked]
    assert changed([]) == ("doesn't exist any more", None, None, ["A", "CNAME"])
    assert changed([], {("cdn.example.com", "A"): "exists"}) == ("has no CNAME any more", None, None, ["A", "CNAME"])
    assert changed(["new.provider.org"], {("new.provider.org", "A"): "exists"}) == ("leads to new.provider.org now", None, None, ["A"])
    assert changed(["dead.provider.org"]) == ("leads to dead.provider.org now", "dead.provider.org", None, ["A"])


def test_what_follows_after_the_targets_own_record_may_differ(monkeypatch):
    # the service leads every resolver to another place: the same record, and the target is asked by itself
    candidate = Candidate(name="cdn.example.com", source="input", kind=Kind.DANGLING, target="eu.provider.net",
                          records=[Record("cdn.example.com", "CNAME", "x.provider.net"), Record("x.provider.net", "CNAME", "eu.provider.net")])
    check, used = run_check(monkeypatch, candidate, {("us.provider.net", "A"): "exists", ("provider.net", "NS"): "exists"}, chains={"cdn.example.com": ["x.provider.net", "us.provider.net"]})
    assert (check.changed, check.target) == (None, "nxdomain") and [name for name, _, _ in used.asked] == ["cdn.example.com", "eu.provider.net", "provider.net"]


def test_a_resolver_that_leaves_the_chain_out_is_asked_for_it(monkeypatch):
    fake_answers = {("cdn.example.com", "A"): "nxdomain"}
    dns_checker, fake = checker(fake_answers)
    real = fake.chain

    async def without_chain(gate, name, rtype, *args):
        answer, hops = await real(gate, name, rtype, *args)
        return answer, hops if rtype == "CNAME" else []
    fake.chains = {"cdn.example.com": ["x.provider.net"]}
    monkeypatch.setattr(CharonDNS, "chain", without_chain)
    check = asyncio.run(dns_checker.check(dangling("cdn.example.com", "x.provider.net")))
    assert (check.changed, check.target, check.dead) == (None, "nxdomain", "x.provider.net")


def test_a_wildcard_is_asked_about_through_a_made_up_name_below_it(monkeypatch):
    names = []

    async def answering(gate, name, rtype, *args):
        names.append(name)
        return "nxdomain", ["x.provider.net"]
    dns_checker, _ = checker({})
    monkeypatch.setattr(CharonDNS, "chain", answering)
    wildcard = dangling("*.dwild.example.com", "x.provider.net", Kind.DANGLING_WILDCARD)
    asyncio.run(dns_checker.check(wildcard))
    asyncio.run(dns_checker.check(wildcard))
    assert names[0].endswith(".dwild.example.com") and len(names[0].split(".")[0]) == 12 and names[0] != names[2]


def test_a_wildcard_that_is_gone_or_leads_somewhere_else_too(monkeypatch):
    wildcard = dangling("*.dwild.example.com", "x.provider.net", Kind.DANGLING_WILDCARD)
    assert run_check(monkeypatch, wildcard, {}, chains={"*.dwild.example.com": []})[0].changed == "doesn't exist any more"
    # it can lead to more than one place, and its own record isn't in the file: the target decides
    check, _ = run_check(monkeypatch, wildcard, {("y.provider.net", "A"): "exists"}, chains={"*.dwild.example.com": ["y.provider.net"]})
    assert (check.changed, check.target) == (None, "nxdomain")


def test_a_name_that_resolves_is_only_looked_up_itself(monkeypatch):
    resolves = Candidate(name="app.example.com", source="input", kind=Kind.RESOLVES, records=[Record("app.example.com", "CNAME", "x.provider.net")], target="x.provider.net")
    check, used = run_check(monkeypatch, resolves, {("x.provider.net", "A"): "nxdomain"})
    assert (check.target, check.dead, check.domain_status, len(used.asked)) == ("nxdomain", "x.provider.net", None, 1)
    check, used = run_check(monkeypatch, resolves, {("x.provider.net", "A"): "failed"})
    assert (check.target, check.dead, check.changed, len(used.asked)) == ("failed", None, None, 1)


def test_a_host_at_a_known_service_isnt_in_the_own_zone(monkeypatch):
    assert run_check(monkeypatch, dangling("a.example.com", "gone.example.com"), {})[0].own_zone
    assert not run_check(monkeypatch, dangling("a.example.com", "gone.example.com"), {}, at_service=True)[0].own_zone
