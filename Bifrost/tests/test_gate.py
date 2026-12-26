import asyncio
import os
import pytest
from Bifrost.BifrostGate import IN_SCOPE, MOST_WARNINGS, OWN_CHECK, SERVICE, Gate, PagePart, ThirdParty, described
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallTarget import ACTIVE_TESTING, DNS, HTTP, PORT_SCAN


def gate(warnings=None, **fields):
    rules = Rules(**({"scope": ["*.example.com"], "scope_exclude": ["*.corp.example.com"]} | fields))
    return Gate(rules, warn=(warnings if warnings is not None else []).append)


# --- may it leave? ---

@pytest.mark.parametrize("name, kind, reason", [
    ("www.example.com", DNS, IN_SCOPE), ("www.example.com", HTTP, IN_SCOPE),
    ("x.provider.org", DNS, ThirdParty("cdn.example.com")),
    ("data.iana.org", HTTP, SERVICE),
    ("one.one.one.one", DNS, OWN_CHECK),
    ("fonts.provider.org", HTTP, PagePart("www.example.com")),
])
def test_a_name_in_scope_and_the_four_other_reasons(name, kind, reason):
    one = gate()
    assert one.stops(name, kind, reason) is None and one.refused == 0


@pytest.mark.parametrize("name, kind, reason, why", [
    ("example.org", HTTP, IN_SCOPE, "example.org isn't in scope"),
    ("x.corp.example.com", DNS, IN_SCOPE, "isn't in scope"),
    ("x.provider.org", DNS, ThirdParty("cdn.example.org"), "neither is cdn.example.org"),
    ("x.provider.org", HTTP, ThirdParty("cdn.example.com"), "only a DNS lookup"),
    # a reason only opens the gate for what's on its own list
    ("example.org", HTTP, SERVICE, "isn't one of the listed services"),
    ("www.example.com", HTTP, SERVICE, "isn't one of the listed services"),
    ("example.org", DNS, OWN_CHECK, "isn't a name Yggdrasil's own checks ask about"),
    # and only for its own kind of traffic
    ("data.iana.org", DNS, SERVICE, "no reason to send dns"),
    ("one.one.one.one", HTTP, OWN_CHECK, "isn't a host Yggdrasil's own checks ask for a page"),
    ("connectivitycheck.gstatic.com", DNS, OWN_CHECK, "isn't a name Yggdrasil's own checks ask about"),
    ("connectivitycheck.gstatic.com", PORT_SCAN, OWN_CHECK, "no reason to send port_scan"),
    ("data.iana.org", PORT_SCAN, SERVICE, "no reason to send port_scan"),
    ("fonts.provider.org", DNS, PagePart("www.example.com"), "no reason to send dns"),
    ("fonts.provider.org", HTTP, PagePart("www.example.org"), "neither is www.example.org"),
    ("x.corp.example.com", HTTP, PagePart("www.example.com"), "excluded"),
    ("www.example.com", HTTP, "because I want to", "no reason to send http"),
    ("www.example.com", HTTP, None, "no reason to send http"),
])
def test_everything_else_is_refused_with_why(name, kind, reason, why):
    one = gate()
    assert why in one.stops(name, kind, reason) and one.refused == 1


def test_a_targets_rules_hold_for_its_names_and_for_testing_but_not_for_services():
    one = gate(target="acme", allowed=frozenset({DNS}))
    assert one.stops("www.example.com", HTTP) == "acme's rules don't allow http traffic"
    assert one.stops("data.iana.org", HTTP, SERVICE) is None
    two = gate(target="acme", allowed=frozenset({DNS, HTTP}))
    assert two.stops("www.example.com", HTTP) is None
    assert "active_testing" in two.stops("www.example.com", HTTP, testing=True)
    assert "active_testing" in two.stops("x.provider.org", DNS, ThirdParty("cdn.example.com"), testing=True)


def test_a_service_is_only_asked_over_https():
    assert "over https" in gate().stops("data.iana.org", HTTP, SERVICE, https=False)


def test_asking_ahead_counts_and_says_nothing():
    warnings = []
    one = gate(warnings)
    assert one.why_not("example.org", HTTP) is not None and (one.refused, warnings) == (0, [])


# --- what is said about it (decision BF5) ---

def test_a_refusal_is_said_once_and_the_total_at_the_end():
    warnings = []
    one = gate(warnings)
    for _ in range(3):
        one.stops("example.org", HTTP)
    assert warnings == ["warning: not sent: example.org isn't in scope (a mistake in the module that asked)"]
    one.close()
    assert warnings[1:] == ["warning: 3 requests weren't sent in total, because the gate refused them"]


def test_a_module_with_a_mistake_doesnt_fill_the_screen():
    warnings = []
    one = gate(warnings)
    for n in range(1000):
        one.stops(f"n{n}.example.org", HTTP)
    assert len(warnings) == MOST_WARNINGS and one.refused == 1000


def test_when_everything_was_said_already_the_end_adds_nothing():
    warnings = []
    one = gate(warnings)
    one.stops("example.org", HTTP)
    one.close()
    assert len(warnings) == 1


def test_warnings_go_to_stderr_unless_a_module_has_a_display(capsys):
    Gate(Rules(scope=[])).stops("example.org", HTTP)
    assert "not sent: example.org" in capsys.readouterr().err


# --- the shared limit (decisions BF10, BF11) ---

class CountingLimit:
    def __init__(self):
        self.waits = 0

    async def wait(self):
        self.waits += 1


def test_every_kind_the_program_limits_has_its_own_file_in_the_targets_folder(tmp_path):
    one = gate(target="acme", folder=tmp_path, rate_limits={HTTP: 10.0, DNS: 200.0})
    assert sorted(path.name for path in (tmp_path / "limits").iterdir()) == ["dns", "http"]
    assert (one.limits[HTTP].interval, one.limits[DNS].interval) == (1 / 10, 1 / 200)
    files = [limit._file for limit in one.limits.values()]
    one.close()
    assert one.limits == {}
    for file in files:
        with pytest.raises(OSError):
            os.fstat(file)


def test_without_a_target_there_is_nothing_to_wait_for():
    one = gate()
    asyncio.run(one.turn(HTTP))
    assert one.limits == {}


@pytest.mark.parametrize("kind, reason, testing, waits", [
    (HTTP, IN_SCOPE, False, {HTTP: 1}),
    (DNS, IN_SCOPE, False, {DNS: 1}),
    (DNS, ThirdParty("cdn.example.com"), False, {DNS: 1}),              # Charon's lookups follow the limit too
    (HTTP, IN_SCOPE, True, {HTTP: 1, ACTIVE_TESTING: 1}),
    (HTTP, PagePart("www.example.com"), False, {}),                     # another company's server (Eidolon's SH9)
    (HTTP, SERVICE, False, {}), (DNS, OWN_CHECK, False, {}),            # not the target's servers
    (PORT_SCAN, IN_SCOPE, False, {}),                                   # the program states no limit for it
])
def test_which_limits_a_request_waits_for(kind, reason, testing, waits):
    one = gate()
    one.limits = {kind: CountingLimit() for kind in (HTTP, DNS, ACTIVE_TESTING)}
    asyncio.run(one.turn(kind, reason, testing))
    assert {kind: limit.waits for kind, limit in one.limits.items() if limit.waits} == waits


def test_a_question_counts_when_it_leaves_not_when_it_may():
    # what a stop kept waiting for its turn never left (the logic review of 2026-12-25)
    one = gate()
    assert one.stops("www.example.com", DNS) is None and one.record.lookups == 0
    one.sending("www.example.com")
    assert one.record.counts == {("example.com", "in scope"): 1}


def test_the_record_says_which_page_needed_a_file():
    assert described(PagePart("www.example.com")) == {"reason": "part of a page", "because_of": "www.example.com"}
