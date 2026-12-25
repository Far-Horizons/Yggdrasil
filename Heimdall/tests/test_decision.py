import datetime
from dataclasses import dataclass, field
import pytest
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallDecision import Rules, limits_on, why_not
from Heimdall.HeimdallRules import rules_for
from Heimdall.HeimdallTarget import ACTIVE_TESTING, DNS, HTTP, PORT_SCAN

SCOPE = ["*.example.com", "shop.example.net"]


def rules(**fields):
    return Rules(**({"scope": SCOPE, "scope_exclude": ["corp.example.com", "*.corp.example.com"]} | fields))


# --- names in scope ---

@pytest.mark.parametrize("name", ["www.example.com", "shop.example.net", "*.dev.example.com", "WWW.Example.COM."])
@pytest.mark.parametrize("kind", [DNS, HTTP, PORT_SCAN])
def test_a_name_in_scope_may_be_asked_about(name, kind):
    assert why_not(rules(), name, kind) is None


@pytest.mark.parametrize("name", ["example.com", "x.shop.example.net", "example.org", "badexample.com", "corp.example.com", "vpn.corp.example.com",
                                  "VPN.Corp.example.com", "corp.example.com.", "192.0.2.1", ""])
def test_a_name_outside_the_scope_or_excluded_from_it_may_not(name):
    # upper case and a last dot are other ways to write the same name: neither gets around an exclusion
    assert "isn't in scope" in why_not(rules(), name, HTTP)


def test_a_gate_without_a_scope_is_refused():
    # in_scope reads "no scope" as "everything", which a gate must never do; an empty scope refuses everything
    with pytest.raises(ValueError, match="needs a scope"):
        Rules(scope=None)
    assert why_not(Rules(scope=[]), "www.example.com", DNS) == "www.example.com isn't in scope"


# --- somebody else's name (Bifrost's decision BF2) ---

def test_dns_may_ask_about_the_name_an_in_scope_name_points_at():
    assert why_not(rules(), "x.provider.org", DNS, because_of="cdn.example.com") is None
    assert why_not(rules(), "x.provider.org", DNS, because_of="*.dwild.example.com") is None


def test_the_name_that_led_there_has_to_be_in_scope_itself():
    assert why_not(rules(), "x.provider.org", DNS, because_of="cdn.example.org") == "x.provider.org isn't in scope, and neither is cdn.example.org, the name that led to it"
    assert why_not(rules(), "x.provider.org", DNS, because_of="vpn.corp.example.com") is not None


@pytest.mark.parametrize("kind", [HTTP, PORT_SCAN])
def test_nothing_but_dns_goes_to_somebody_elses_name(kind):
    assert "only a DNS lookup may be about somebody else's name" in why_not(rules(), "x.provider.org", kind, because_of="cdn.example.com")


# --- kinds of traffic ---

def test_a_kind_the_program_doesnt_allow_is_refused_also_for_a_name_in_scope():
    held = rules(target="acme", allowed=frozenset({DNS}))
    assert why_not(held, "www.example.com", DNS) is None
    assert why_not(held, "www.example.com", HTTP) == "acme's rules don't allow http traffic"
    assert why_not(held, "x.provider.org", DNS, because_of="cdn.example.com") is None
    assert why_not(rules(target="acme", allowed=frozenset({HTTP})), "x.provider.org", DNS, because_of="cdn.example.com") == "acme's rules don't allow dns traffic"


def test_testing_for_bugs_needs_its_own_permission_and_that_of_how_it_travels():
    def asked(*allowed):
        return why_not(rules(target="acme", allowed=frozenset(allowed)), "www.example.com", HTTP, testing=True)
    assert asked(HTTP, ACTIVE_TESTING) is None
    assert asked(HTTP) == "acme's rules don't allow active_testing traffic"
    assert asked(ACTIVE_TESTING) == "acme's rules don't allow http traffic"


def test_a_program_that_allows_nothing_gets_nothing():
    assert why_not(rules(target="acme", allowed=frozenset()), "www.example.com", DNS) is not None


def test_a_request_counts_for_how_it_travels_and_testing_on_top():
    # decision BF11: 10 requests per second stay 10, also when a bug module sends some of them
    assert limits_on(HTTP) == (HTTP,) and limits_on(HTTP, testing=True) == (HTTP, ACTIVE_TESTING)


# --- the rules of a run ---

@dataclass
class FakeConfig:
    scope: list
    scope_exclude: list | None = None


@dataclass
class HttpConfig(FakeConfig):
    headers: list = field(default_factory=lambda: ["X-Bug-Bounty: me", "X-Extra: 1"])


FILE = f'''rules_checked = {datetime.date.today()}
[scope]
include = ["*.example.com"]
[rules]
allowed = ["dns"]
[rules.rate_limits]
dns = 20
'''


def test_without_a_target_there_is_only_the_scope():
    made = rules_for(FakeConfig(["*.example.com"], ["x.example.com"]), None)
    assert (made.scope, made.scope_exclude, made.headers) == (["*.example.com"], ["x.example.com"], [])
    assert (made.target, made.folder, made.allowed, made.rate_limits) == (None, None, None, {})


def test_with_a_target_the_scope_and_headers_come_from_the_finished_config_and_the_rest_from_the_file(tmp_path):
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "target.toml").write_text(FILE)
    # --scope narrowed it, --header added one: the config has both already
    made = rules_for(HttpConfig(["*.dev.example.com"]), "acme", HeimdallConfig(targets_path=tmp_path))
    assert (made.scope, made.headers) == (["*.dev.example.com"], ["X-Bug-Bounty: me", "X-Extra: 1"])
    assert (made.target, made.folder, made.allowed, made.rate_limits) == ("acme", tmp_path / "acme", {DNS}, {DNS: 20.0})
