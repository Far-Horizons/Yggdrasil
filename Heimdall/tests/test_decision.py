import datetime
from dataclasses import dataclass, field
import pytest
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallDecision import Rules, limits_on, narrower_limits, why_not
from Heimdall.HeimdallRules import rules_for
from Heimdall.HeimdallTarget import ACTIVE_TESTING, DNS, HTTP, PORT_SCAN, PartLimit
from common.path_scope import PathScope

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


# --- a file for drawing a page (Eidolon's decision SH7) ---

def part(name, because_of="www.example.com", kind=HTTP, **fields):
    return why_not(rules(**fields), name, kind, because_of=because_of, page_part=True)


@pytest.mark.parametrize("name", ["fonts.provider.org", "cdn.provider.co.uk", "Fonts.Provider.org."])
def test_a_page_may_have_files_at_another_company(name):
    assert part(name) is None


@pytest.mark.parametrize("name, why", [
    ("corp.example.com", "is excluded from the scope"), ("x.corp.example.com", "is excluded from the scope"),
    ("example.com", "is the target's own, but isn't in scope"),             # *.example.com doesn't cover it
    ("static.example.net", "is the target's own, but isn't in scope"),      # only shop.example.net is listed
    ("x.shop.example.net", "is the target's own, but isn't in scope"),
    ("203.0.113.7", "says nothing about whose it is"), ("localhost", "says nothing about whose it is"), ("", "says nothing about whose it is"),
])
def test_but_not_at_a_name_of_the_target_that_the_program_left_out(name, why):
    assert why in part(name)


def test_a_shared_provider_is_another_company_except_for_the_targets_own_account():
    scope = ["www.acme.azurewebsites.net"]
    assert part("static.acme.azurewebsites.net", "www.acme.azurewebsites.net", scope=scope, scope_exclude=None) is not None
    assert part("other.azurewebsites.net", "www.acme.azurewebsites.net", scope=scope, scope_exclude=None) is None


def test_the_page_itself_has_to_be_in_scope_and_only_http_is_a_part_of_a_page():
    assert "neither is www.example.org" in part("fonts.provider.org", "www.example.org")
    assert part("fonts.provider.org", "vpn.corp.example.com") is not None
    assert "only a DNS lookup" in part("fonts.provider.org", kind=PORT_SCAN)
    assert "http traffic" in part("fonts.provider.org", target="acme", allowed=frozenset({DNS}))
    # without saying that it is one, nothing changed
    assert why_not(rules(), "fonts.provider.org", HTTP, because_of="www.example.com") is not None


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
    assert (made.target, made.folder, made.allowed, made.rate_limits) == (None, None, None, {HTTP: 10.0, DNS: 200.0})


def test_with_a_target_the_scope_and_headers_come_from_the_finished_config_and_the_rest_from_the_file(tmp_path):
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "target.toml").write_text(FILE)
    # --scope narrowed it, --header added one: the config has both already
    made = rules_for(HttpConfig(["*.dev.example.com"]), "acme", HeimdallConfig(targets_path=tmp_path))
    assert (made.scope, made.headers) == (["*.dev.example.com"], ["X-Bug-Bounty: me", "X-Extra: 1"])
    assert (made.target, made.folder, made.allowed, made.rate_limits) == ("acme", tmp_path / "acme", {DNS}, {DNS: 20.0})


# --- which part of a website (decisions PA1, PA4) ---

PATHS = (PathScope(include=("shop.example.net/api", "shop.example.net/start"), exclude=("*/contact", "shop.example.net/api/old")),)


def page(name, path, **asked):
    fields = {key: asked.pop(key) for key in ("target", "allowed", "paths") if key in asked}
    return why_not(rules(**({"paths": PATHS} | fields)), name, HTTP, path=path, **asked)


def test_an_open_part_may_be_asked_and_a_closed_one_not():
    assert page("shop.example.net", "/api/users") is None and page("www.example.com", "/anything") is None
    assert page("shop.example.net", "/admin") == "shop.example.net/admin isn't in the path scope"
    assert page("WWW.example.com.", "/a/../Contact/us") == "www.example.com/a/../Contact/us is excluded from the scope (*/contact)"
    assert "is excluded" in page("shop.example.net", "/api/old/1")


def test_a_path_never_opens_a_name():
    paths = (PathScope(include=("*/api", "vpn.corp.example.com/api", "other.org/api")),)
    assert page("vpn.corp.example.com", "/api", paths=paths) == "vpn.corp.example.com isn't in scope" and page("other.org", "/api", paths=paths) is not None


def test_only_http_has_paths():
    for kind in (DNS, PORT_SCAN):
        assert why_not(rules(paths=PATHS), "shop.example.net", kind) is None


def test_with_paths_in_the_rules_a_request_has_to_say_which_page():
    assert "which page" in why_not(rules(paths=PATHS), "shop.example.net", HTTP)


def test_what_belongs_to_a_visit_may_be_outside_the_path_scope_but_never_excluded():
    began = ("shop.example.net", "/start")
    assert page("shop.example.net", "/static/app.js", visit_of=began) is None
    assert page("shop.example.net", "/login", visit_of=("Shop.Example.net.", "/start")) is None
    assert "is excluded" in page("shop.example.net", "/contact", visit_of=began) and "is excluded" in page("www.example.com", "/contact/x", visit_of=began)
    assert page("vpn.corp.example.com", "/x", visit_of=began) == "vpn.corp.example.com isn't in scope"      # the domain scope comes first
    assert page("fonts.provider.org", "/x", visit_of=began) == "fonts.provider.org isn't in scope"


@pytest.mark.parametrize("began", [("shop.example.net", "/admin"), ("shop.example.net", "/contact"), ("other.org", "/start"), ("vpn.corp.example.com", "/start")])
def test_a_visit_begins_in_scope(began):
    assert "where the visit began" in page("shop.example.net", "/static/app.js", visit_of=began)


def test_a_test_for_bugs_gets_nothing_from_a_visit():
    allowed = {"target": "acme", "allowed": frozenset({HTTP, ACTIVE_TESTING})}
    assert page("shop.example.net", "/login", visit_of=("shop.example.net", "/start"), testing=True, **allowed) == "shop.example.net/login isn't in the path scope"
    assert page("shop.example.net", "/api", testing=True, **allowed) is None


@dataclass
class PathConfig(FakeConfig):
    path_scope: list | None = None
    path_exclude: list | None = None


def test_the_path_rules_of_a_run_and_of_its_target_stay_apart(tmp_path):
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "target.toml").write_text(FILE.replace("[rules]\n", '[[scope.paths]]\nsites = ["*"]\nexclude = ["/contact"]\n[rules]\n'))
    heimdall, own = HeimdallConfig(targets_path=tmp_path), PathScope(("*/api",), ("*/api/x",))
    targets = PathScope((), ("*/contact",))
    assert rules_for(PathConfig(["*.example.com"], None, ["*/api"], ["*/api/x"]), None).paths == (own,)
    assert rules_for(PathConfig(["*.example.com"], None, ["*/api"], ["*/api/x"]), "acme", heimdall).paths == (own, targets)
    assert rules_for(PathConfig(["*.example.com"]), "acme", heimdall).paths == (targets,)
    assert rules_for(FakeConfig(["*.example.com"]), None).paths == ()       # a module that knows no paths


# --- limits within the general one (decision PA6 in commonPathScope) ---

def test_which_limits_hold_a_page():
    held = rules(http_per_website=5.0, http_parts=(PartLimit(PathScope(exclude=("*/search",)), 2.0), PartLimit(PathScope(exclude=("shop.example.net/",)), 1.0)))
    assert narrower_limits(held, "www.example.com", "/") == {"website/www.example.com": 5.0}
    assert narrower_limits(held, "shop.example.net", "/x/../Search?q=1") == {"website/shop.example.net": 5.0, "part/1": 2.0, "part/2": 1.0}
    assert list(narrower_limits(held, "shop.example.net", "/search")) == ["website/shop.example.net", "part/1", "part/2"]
    assert narrower_limits(rules(), "www.example.com", "/") == {}


def test_the_rules_of_a_run_have_the_targets_narrower_limits(tmp_path):
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "target.toml").write_text(FILE + 'http_per_website = 4\n[[rules.http_parts]]\nsites = ["*"]\npaths = ["/api"]\nrate = 1\n')
    made = rules_for(FakeConfig(["*.example.com"]), "acme", HeimdallConfig(targets_path=tmp_path))
    assert (made.http_per_website, made.http_parts) == (4.0, (PartLimit(PathScope(exclude=("*/api",)), 1.0),))


# --- without a target (decision PA12 in commonPathScope) ---

@dataclass
class WebConfig(FakeConfig):
    http_rate: float | None = None


@dataclass
class NamesConfig(FakeConfig):
    resolver_rate: int = 50


@dataclass
class PassingOnConfig(FakeConfig):
    huginn_settings: dict = field(default_factory=dict)


@pytest.mark.parametrize("config, rates", [
    (WebConfig(["*.example.com"]), {HTTP: 3.0, DNS: 70.0}),
    (WebConfig(["*.example.com"], http_rate=25), {DNS: 70.0}),              # a rate of its own goes before the default
    (NamesConfig(["*.example.com"]), {HTTP: 3.0}), (PassingOnConfig(["*.example.com"]), {HTTP: 3.0}),
])
def test_without_a_target_heimdalls_defaults_hold_a_run(config, rates):
    assert rules_for(config, None, HeimdallConfig(default_http_rate=3, default_dns_rate=70)).rate_limits == rates


def test_with_a_target_only_its_own_rates_count(tmp_path):
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "target.toml").write_text(FILE)
    assert rules_for(WebConfig(["*.example.com"]), "acme", HeimdallConfig(targets_path=tmp_path)).rate_limits == {DNS: 20.0}


def test_the_longest_rest_is_heimdalls_with_and_without_a_target(tmp_path):
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "target.toml").write_text(FILE)
    heimdall = HeimdallConfig(targets_path=tmp_path, max_rest_hours=1.5)
    assert [rules_for(WebConfig(["*.example.com"]), target, heimdall).max_rest for target in ("acme", None)] == [5400, 5400]
    assert Rules(["*.example.com"]).max_rest == HeimdallConfig().max_rest_hours * 3600        # the two say the same when nobody says anything
