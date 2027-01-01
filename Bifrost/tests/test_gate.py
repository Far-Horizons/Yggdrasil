import asyncio
import gzip
import json
import os
import time
from types import SimpleNamespace
import pytest
from Bifrost.BifrostGate import IN_SCOPE, MOST_WARNINGS, OWN_CHECK, SERVICE, Gate, PagePart, ThirdParty, Visit, described
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallTarget import ACTIVE_TESTING, DNS, HTTP, PORT_SCAN, PartLimit
from Modgud.ModgudLearning import Known
from common.path_scope import PathScope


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

    def next_free(self, now):
        return now

    def claim(self, start):
        self.waits += 1

    async def wait(self):       # DNS lookups wait for their limit alone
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
    asyncio.run(one.turn(DNS))
    asyncio.run(one.web_turn("www.example.com", "/"))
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
    asyncio.run(one.web_turn("www.example.com", "/", reason, testing) if kind == HTTP else one.turn(kind, reason, testing))
    assert {kind: limit.waits for kind, limit in one.limits.items() if limit.waits} == waits


def test_a_question_counts_when_it_leaves_not_when_it_may():
    # what a stop kept waiting for its turn never left (the logic review of 2026-12-25)
    one = gate()
    assert one.stops("www.example.com", DNS) is None and one.record.lookups == 0
    one.sending("www.example.com")
    assert one.record.counts == {("example.com", "in scope"): 1}


def test_the_record_says_which_page_needed_a_file():
    assert described(PagePart("www.example.com")) == {"reason": "part of a page", "because_of": "www.example.com"}


# --- which part of a website ---

def test_a_visit_is_a_reason_for_http_only():
    paths = (PathScope(include=("www.example.com/app",)),)
    one, began = Gate(Rules(scope=["*.example.com"], paths=paths), warn=lambda text: None), Visit("www.example.com", "/app")
    assert one.stops("www.example.com", HTTP, began, path="/login") is None and one.stops("www.example.com", HTTP, path="/login") is not None
    assert "is no reason" in one.stops("www.example.com", DNS, began)
    assert one.stops("www.example.com", HTTP) is not None       # which page?


def test_a_programs_limit_holds_a_visit():
    one = gate()
    one.limits = {HTTP: CountingLimit()}
    asyncio.run(one.web_turn("www.example.com", "/login", Visit("www.example.com", "/app")))
    assert one.limits[HTTP].waits == 1


def test_the_record_says_which_page_needed_a_file():
    assert described(PagePart("www.example.com")) == {"reason": "part of a page", "because_of": "www.example.com"}


# --- which part of a website ---

def test_a_visit_is_a_reason_for_http_only():
    paths = (PathScope(include=("www.example.com/app",)),)
    one, began = Gate(Rules(scope=["*.example.com"], paths=paths), warn=lambda text: None), Visit("www.example.com", "/app")
    assert one.stops("www.example.com", HTTP, began, path="/login") is None and one.stops("www.example.com", HTTP, path="/login") is not None
    assert "is no reason" in one.stops("www.example.com", DNS, began)
    assert one.stops("www.example.com", HTTP) is not None       # which page?


def test_a_programs_limit_holds_a_visit(tmp_path):
    one = Gate(Rules(scope=["*.example.com"], folder=tmp_path, rate_limits={HTTP: 5}), warn=lambda text: None)
    waited = []
    async def wait(*about):
        waited.append(1)
    one.limits[HTTP].wait = wait
    asyncio.run(one.turn(HTTP, Visit("www.example.com", "/app")))
    assert waited == [1]
    one.close()


def test_the_record_says_which_parts_were_in_scope(tmp_path):
    config = SimpleNamespace(scope=["*.example.com"], scope_exclude=None, headers=[], path_scope=["*/app"], path_exclude=["*/x"])
    one = Gate.for_run("Tester", config, tmp_path / "out.json")
    one.stops("other.org", HTTP)
    one.close()
    first = json.loads(gzip.open(tmp_path / "out.traffic.jsonl.gz", "rt").readline())
    assert first["paths"] == [{"include": ["*/app"], "exclude": ["*/x"]}]


# --- limits within the general one (decision PA6 in commonPathScope) ---

def limited(tmp_path, own=None, **fields):
    # what each web request took a turn in, by the files in the target's folder
    one = gate(target="acme", folder=tmp_path, rate_limits={HTTP: 1000.0}, http_per_website=500.0,
               http_parts=(PartLimit(PathScope(exclude=("shop.example.com/api", "*/search")), 100.0), PartLimit(PathScope(exclude=("shop.example.com/api/v2",)), 50.0)), **fields)

    def took(name, path, reason=IN_SCOPE):
        files = [path for path in (tmp_path / "limits").rglob("*") if path.is_file()]
        for file in files:
            file.write_text("")
        asyncio.run(one.web_turn(name, path, reason, own=[own] if own is not None else []))
        return sorted(str(file.relative_to(tmp_path / "limits")) for file in (tmp_path / "limits").rglob("*") if file.is_file() and file.read_text())
    return one, took


@pytest.mark.parametrize("name, path, reason, files", [
    ("www.example.com", "/", IN_SCOPE, ["http", "website/www.example.com"]),
    ("shop.example.com", "/api/v1", IN_SCOPE, ["http", "part/1", "website/shop.example.com"]),
    ("shop.example.com", "/API/v2/x", IN_SCOPE, ["http", "part/1", "part/2", "website/shop.example.com"]),
    ("www.example.com", "/a/%2e%2e/search?q=1", IN_SCOPE, ["http", "part/1", "website/www.example.com"]),
    ("www.example.com", "/login", Visit("www.example.com", "/app"), ["http", "website/www.example.com"]),
    ("fonts.provider.org", "/a.woff", PagePart("www.example.com"), []), ("data.iana.org", "/rdap", SERVICE, []), ("detectportal.firefox.com", "/", OWN_CHECK, []),
])
def test_a_web_request_counts_for_every_limit_it_falls_under(tmp_path, name, path, reason, files):
    one, took = limited(tmp_path)
    assert took(name, path, reason) == files
    one.close()


def order_of(one, tmp_path, *about, **more):
    given = []

    async def wait(limits):
        given.extend((str(limit.path.relative_to(tmp_path / "limits")), round(1 / limit.interval, 3)) for limit in limits)
    one.turns.wait = wait
    asyncio.run(one.web_turn(*about, **more))
    return given


def slow(one, who, rate):
    one.knowledge.memory.write(Known(tuple(who), rate, refusals=1, wait=3))


def test_the_programs_limit_for_a_website_holds_for_its_server_too(tmp_path):
    one, _ = limited(tmp_path)
    assert order_of(one, tmp_path, "www.example.com", "/", who={"192.0.2.2", "192.0.2.1"}) == [("http", 1000), ("on_server/192.0.2.1", 500), ("website/www.example.com", 500)]
    one.close()


def test_what_a_server_can_take_holds_within_what_the_program_allows(tmp_path):
    one, _ = limited(tmp_path)
    slow(one, ["192.0.2.1", "192.0.2.2"], 0.4)
    assert order_of(one, tmp_path, "www.example.com", "/", who=["192.0.2.2"]) == [("http", 1000), ("on_server/192.0.2.1", 0.4), ("website/www.example.com", 500)]
    slow(one, ["192.0.2.1", "192.0.2.2"], 900)         # it can take more than the program lets us send
    assert ("on_server/192.0.2.1", 500) in order_of(one, tmp_path, "www.example.com", "/", who=["192.0.2.2"])
    slow(one, ["192.0.2.9"], 0.2)
    # a file at another company falls under nothing of the program, and its server can have enough of us too. Services have limits of their own
    assert order_of(one, tmp_path, "cdn.provider.org", "/", PagePart("www.example.com"), who=["192.0.2.9"]) == [("on_server/192.0.2.9", 0.2)]
    assert order_of(one, tmp_path, "data.iana.org", "/", SERVICE, who=["192.0.2.9"]) == order_of(one, tmp_path, "one.one.one.one", "/", OWN_CHECK, who=["192.0.2.9"]) == []
    one.close()


def test_without_a_limit_for_a_website_a_server_only_has_what_it_taught(tmp_path):
    one = gate(target="acme", folder=tmp_path, rate_limits={HTTP: 1000.0})
    assert order_of(one, tmp_path, "www.example.com", "/", who=["192.0.2.1"]) == [("http", 1000)]
    slow(one, ["192.0.2.1"], 0.4)
    assert order_of(one, tmp_path, "www.example.com", "/", who=["192.0.2.1"]) == [("http", 1000), ("on_server/192.0.2.1", 0.4)]
    one.close()


def test_names_on_one_server_share_its_turns():
    one = gate()
    slow(one, ["192.0.2.1"], 20.0)

    async def took():
        started = time.monotonic()
        await asyncio.gather(*(one.web_turn(f"n{n}.example.com", "/", who=["192.0.2.1"]) for n in range(5)))
        return time.monotonic() - started
    assert 0.18 <= asyncio.run(took()) < 0.5            # four intervals of 0.05, also without a target


def test_the_modules_own_rate_holds_whatever_it_asks(tmp_path):
    own = CountingLimit()
    one, took = limited(tmp_path, own)
    for name, reason in (("www.example.com", IN_SCOPE), ("fonts.provider.org", PagePart("www.example.com")), ("data.iana.org", SERVICE)):
        took(name, "/", reason)
    assert own.waits == 3


def test_the_widest_limit_comes_first(tmp_path):
    # Turns takes a turn in advance only for the first one
    one, _ = limited(tmp_path)
    own, given = CountingLimit(), []

    async def wait(limits):
        given.extend(limits)
    one.turns.wait = wait
    asyncio.run(one.web_turn("shop.example.com", "/api", own=[own]))
    assert [str(limit.path.relative_to(tmp_path / "limits")) for limit in given[:-1]] == ["http", "website/shop.example.com", "part/1"] and given[-1] is own
    one.close()


def test_thousands_of_websites_keep_no_files_open(tmp_path):
    one, took = limited(tmp_path)
    before = len(os.listdir("/proc/self/fd"))

    async def go():
        for number in range(50):
            await one.web_turn(f"n{number}.example.com", "/")
    asyncio.run(go())
    assert len(os.listdir("/proc/self/fd")) == before and len(list((tmp_path / "limits" / "website").iterdir())) == 50
    one.close()


# --- without a target (decision PA12 in commonPathScope) ---

def test_without_a_target_the_limits_are_this_runs_alone():
    one = gate(rate_limits={HTTP: 20.0, DNS: 20.0})

    async def took(*turns):
        started = time.monotonic()
        await asyncio.gather(*turns)
        return time.monotonic() - started
    assert 0.18 <= asyncio.run(took(*(one.web_turn(f"n{n}.example.com", "/") for n in range(5)))) < 0.5       # four intervals of 0.05
    assert 0.18 <= asyncio.run(took(*(one.turn(DNS) for _ in range(5)), *(one.turn(DNS, OWN_CHECK) for _ in range(50)))) < 0.5
    one.close()
    assert one.limits == {}
