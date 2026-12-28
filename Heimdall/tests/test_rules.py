import datetime
from dataclasses import dataclass
import pytest
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallRules import Cap, apply_target, hold_to_target, provided, require
from Heimdall.HeimdallTarget import DNS, HTTP, PASSIVE, Target

from common.path_scope import PathScope

TODAY = datetime.date.today()


def target(**fields):
    values = dict(name="acme", path="targets/acme/target.toml", rules_checked=TODAY, scope=["*.example.com", "shop.example.net"],
                  scope_exclude=["corp.example.com", "*.corp.example.com"], allowed=frozenset({PASSIVE, DNS, HTTP}))
    return Target(**(values | fields))


@dataclass
class FakeConfig:
    # stands in for a module's config: built from settings laid over its "config file" (file), like from_json does
    scope: list | None = None
    scope_exclude: list | None = None
    headers: list | None = None
    rate: int = 50
    silent: bool = False


def builder(file=None, built=None):
    def build(settings):
        config = FakeConfig(**((file or {}) | settings))
        if built is not None:
            built.append(config)
        return config
    return build


RATE = Cap("rate", DNS, lambda config: config.rate, whole=True)


def apply(t, overrides=None, file=None, kinds=frozenset({DNS}), caps=(RATE,), takes=("scope", "scope_exclude")):
    return apply_target(t, overrides or {}, builder(file), "Tester", kinds=lambda config: set(kinds), takes=takes, caps=caps, own=file)


# --- what the target provides ---

def test_the_targets_scope_and_exclusions_are_used():
    assert provided(target(), {}, ("scope", "scope_exclude")) == {"scope": ["*.example.com", "shop.example.net"], "scope_exclude": ["corp.example.com", "*.corp.example.com"]}


def test_no_exclusions_is_none_as_modules_expect():
    assert provided(target(scope_exclude=[]), {}, ("scope", "scope_exclude"))["scope_exclude"] is None


def test_the_target_beats_the_config_file_and_the_flags_come_last():
    config, _ = apply(target(), file={"scope": ["other.org"], "rate": 10}, overrides={"rate": 20})
    assert (config.scope, config.rate) == (["*.example.com", "shop.example.net"], 20)


def test_scope_can_be_narrowed_and_keeps_only_the_exclusions_inside_it():
    values = provided(target(), {"scope": ["*.Shop.Example.com"]}, ("scope", "scope_exclude"))
    assert values == {"scope": ["*.shop.example.com"], "scope_exclude": None}     # corp lies outside it
    values = provided(target(), {"scope": ["*.example.com"], "scope_exclude": ["dev.example.com"]}, ("scope", "scope_exclude"))
    assert values["scope_exclude"] == ["corp.example.com", "*.corp.example.com", "dev.example.com"]
    values = provided(target(), {"scope": ["corp2.example.com", "shop.example.net"]}, ("scope", "scope_exclude"))     # down to exact hosts
    assert values == {"scope": ["corp2.example.com", "shop.example.net"], "scope_exclude": None}


@pytest.mark.parametrize("entry", ["example.org", "*.org.uk", "example.com", "*.shop.example.net", "x.shop.example.net", "*.example.net"])
def test_scope_cant_be_widened_or_moved_outside_the_target(entry):
    # not to a wildcard's own domain, and not from an exact host to the names below or around it
    with pytest.raises(ValueError) as error:
        provided(target(), {"scope": ["www.example.com", entry]}, ("scope",))
    assert f"--scope {entry} lies outside acme's scope (*.example.com, shop.example.net)" in str(error.value)


def test_scope_cant_be_narrowed_into_an_exclusion():
    with pytest.raises(ValueError, match="--scope api.corp.example.com is excluded by acme's scope.exclude"):
        provided(target(), {"scope": ["api.corp.example.com"]}, ("scope",))


def test_the_targets_headers_come_first_and_the_flags_add_to_them():
    t = target(headers=["X-Bug-Bounty: me"])
    assert provided(t, {"headers": ["X-Extra: 1"]}, ("headers",)) == {"headers": ["X-Bug-Bounty: me", "X-Extra: 1"]}
    assert provided(t, {}, ("headers",)) == {"headers": ["X-Bug-Bounty: me"]}


def test_a_flag_cant_replace_a_required_header_in_any_case():
    with pytest.raises(ValueError, match=r"the header \['x-bug-bounty: someone-else'\] would replace a header acme's rules require"):
        provided(target(headers=["X-Bug-Bounty: me"]), {"headers": ["x-bug-bounty: someone-else"]}, ("headers",))


def test_a_module_only_gets_what_it_takes():
    assert provided(target(headers=["X-A: 1"]), {}, ()) == {}


# --- kinds of traffic ---

def test_a_module_sending_a_kind_the_rules_dont_allow_is_stopped():
    with pytest.raises(ValueError, match=r"acme's rules don't allow dns traffic, which Tester sends \(allowed: passive; targets/acme/target.toml\)"):
        require(target(allowed=frozenset({PASSIVE})), {DNS}, "Tester")


def test_a_module_sending_nothing_runs_even_when_nothing_is_allowed():
    require(target(allowed=frozenset()), set(), "Tester")       # Proteus with resolving off


def test_the_kinds_are_checked_on_the_built_config():
    with pytest.raises(ValueError, match="don't allow http"):
        apply(target(allowed=frozenset({DNS})), kinds={DNS, HTTP})


# --- caps ---

def test_a_default_above_the_limit_is_lowered_and_said():
    config, notes = apply(target(rate_limits={DNS: 20}))
    assert config.rate == 20
    assert notes == ["rate lowered from 50 to 20: acme's rules allow dns traffic at most 20 per second"]


def test_a_config_file_value_above_the_limit_is_lowered_too():
    config, notes = apply(target(rate_limits={DNS: 20}), file={"rate": 300})
    assert config.rate == 20 and notes


def test_a_flag_above_the_limit_stops_the_run():
    with pytest.raises(ValueError, match=r"--rate 30 breaks acme's rules: dns traffic at most 20 per second \(targets/acme/target.toml\)"):
        apply(target(rate_limits={DNS: 20}), overrides={"rate": 30})


@pytest.mark.parametrize("fields, overrides", [
    ({"rate_limits": {DNS: 50}}, {}),                  # exactly at the limit
    ({"rate_limits": {DNS: 20}}, {"rate": 20}),        # a flag at the limit is fine
    ({}, {"rate": 5000}),                    # no limit stated (P6): nothing is capped
    ({"rate_limits": {HTTP: 1}}, {}),        # a limit for another kind
])
def test_values_within_the_limits_are_left_alone(fields, overrides):
    config, notes = apply(target(**fields), overrides=overrides)
    assert notes == [] and config.rate == overrides.get("rate", 50)


def test_a_kinds_own_limit_holds_its_settings():
    config, _ = apply(target(rate_limits={DNS: 10, HTTP: 100}))
    assert config.rate == 10


def test_a_setting_not_in_use_this_run_isnt_capped():
    config, notes = apply(target(rate_limits={DNS: 1}), caps=(Cap("rate", DNS, lambda config: None),))
    assert notes == [] and config.rate == 50


def test_a_whole_number_setting_is_rounded_down_to_stay_under_the_limit():
    config, _ = apply(target(rate_limits={DNS: 2.5}))
    assert config.rate == 2


def test_a_limit_below_what_the_setting_can_take_stops_the_run():
    with pytest.raises(ValueError, match="below what Tester can go"):
        apply(target(rate_limits={DNS: 0.5}))


def test_lowered_settings_rebuild_the_config_from_the_same_settings():
    built = []
    apply_target(target(rate_limits={DNS: 20}), {"scope": ["*.example.com"]}, builder(built=built), "Tester", kinds=lambda c: {DNS}, caps=(RATE,))
    assert [c.rate for c in built] == [50, 20] and built[1].scope == ["*.example.com"]


# --- hold_to_target: loading, and saying what happened ---

FILE = '''rules_checked = {checked}
[scope]
include = ["*.example.com"]
[rules]
allowed = ["dns"]
[rules.rate_limits]
dns = 20
'''


def write_target(tmp_path, checked=TODAY):
    path = tmp_path / "acme" / "target.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(FILE.format(checked=checked))
    return path


def hold(tmp_path, overrides=None, file=None):
    return hold_to_target(str(write_target(tmp_path)), overrides or {}, builder(file), "Tester", kinds=lambda c: {DNS},
                          caps=(RATE,), heimdall=HeimdallConfig(targets_path=tmp_path))


def test_holding_to_a_target_by_name_or_path_and_saying_what_changed(tmp_path, capsys):
    config = hold(tmp_path)
    assert (config.scope, config.rate) == (["*.example.com"], 20)
    err = capsys.readouterr().err
    assert "Target acme: scope and rules from" in err and "rate lowered from 50 to 20" in err
    write_target(tmp_path)
    by_name = hold_to_target("acme", {}, builder(), "Tester", kinds=lambda c: {DNS}, caps=(RATE,), heimdall=HeimdallConfig(targets_path=tmp_path))
    assert by_name.rate == 20


def test_silent_hides_the_notes_but_never_the_stale_rules_warning(tmp_path, capsys):
    write_target(tmp_path, checked=TODAY - datetime.timedelta(days=45))
    hold_to_target(str(tmp_path / "acme" / "target.toml"), {}, builder({"silent": True}), "Tester", kinds=lambda c: {DNS},
                   caps=(RATE,), heimdall=HeimdallConfig(targets_path=tmp_path))
    err = capsys.readouterr().err
    assert "rules were last checked 45 days ago" in err and "lowered" not in err and "Target acme" not in err


def test_flags_add_to_the_targets_exclusions_and_headers_without_dropping_them():
    # the merged values replace the flags' own: otherwise --scope-exclude or --header would drop the target's entries
    config, _ = apply(target(headers=["X-Bug-Bounty: me"]), overrides={"scope_exclude": ["dev.example.com"], "headers": ["X-Extra: 1"]},
                      takes=("scope", "scope_exclude", "headers"))
    assert config.scope_exclude == ["corp.example.com", "*.corp.example.com", "dev.example.com"]
    assert config.headers == ["X-Bug-Bounty: me", "X-Extra: 1"]


# --- the logic review of 2026-12-25 ---

def test_what_a_config_file_adds_isnt_dropped():
    # its headers and exclusions disappeared with --target, without a word (RV11)
    file = {"scope_exclude": ["Old.Example.com", "corp.example.com", "*.other.org"], "headers": ["User-Agent: mine"]}
    config, _ = apply(target(headers=["X-Bug-Bounty: me"]), file=file, takes=("scope", "scope_exclude", "headers"))
    assert config.scope_exclude == ["corp.example.com", "*.corp.example.com", "old.example.com"]        # not the one about another target, and none twice
    assert config.headers == ["X-Bug-Bounty: me", "User-Agent: mine"]


def test_a_flag_goes_before_the_config_file():
    file = {"scope_exclude": ["old.example.com"], "headers": ["X-File: 1"]}
    config, _ = apply(target(), overrides={"scope_exclude": ["new.example.com"], "headers": ["X-Flag: 1"]}, file=file, takes=("scope", "scope_exclude", "headers"))
    assert config.scope_exclude[-1] == "new.example.com" and "old.example.com" not in config.scope_exclude and config.headers == ["X-Flag: 1"]


def test_a_config_file_cant_replace_a_required_header_either():
    with pytest.raises(ValueError, match="would replace a header acme's rules require"):
        apply(target(headers=["X-Bug-Bounty: me"]), file={"headers": ["x-bug-bounty: other"]}, takes=("scope", "headers"))


@pytest.mark.parametrize("silent, least, expected", [(20, 30, 20), (20, 5, 5)])
def test_the_least_a_rate_may_be_goes_down_with_it(silent, least, expected):
    # a limit of 20 with a minimum of 30 stopped the run with a message about two settings nobody had touched
    seen = []
    cap = Cap("rate", DNS, lambda config: config.rate, whole=True, least=("silent", lambda config: least))
    built, notes = apply_target(target(rate_limits={"dns": 20}), {}, builder({"rate": 50, "silent": least}, seen), "Tester", kinds=lambda config: {DNS}, caps=(cap,))
    assert (built.rate, built.silent) == (20, expected) and notes[1:] == (["silent lowered from 30 to 20 along with it"] if least > 20 else [])
    if least > 20:      # asked for in so many words, it stops like any other flag that breaks the rules (R7)
        with pytest.raises(ValueError, match="--silent 30 breaks acme's rules"):
            apply_target(target(rate_limits={"dns": 20}), {"silent": 30}, builder({"rate": 50}), "Tester", kinds=lambda config: {DNS}, caps=(cap,))


# --- path rules (decision PA10) ---

PATHS = ("path_scope", "path_exclude")
SHOP = PathScope(include=("shop.example.net/api",), exclude=("*/contact",))


def given(overrides, own=None, **fields):
    values = provided(target(paths=SHOP, **fields), overrides, ("scope", "scope_exclude", *PATHS), own)
    return values["path_scope"], values["path_exclude"]


def test_the_targets_own_path_rules_dont_go_into_the_config():
    assert given({}) == (None, None)
    assert given({"path_scope": ["https://Shop.example.net/api/v1/*"], "path_exclude": ["*/x/"]}) == (["shop.example.net/api/v1"], ["*/x"])
    assert "path_scope" not in provided(target(paths=SHOP), {"path_scope": ["*/a"]}, ("scope", "scope_exclude"))       # a module that takes none


@pytest.mark.parametrize("entry", ["shop.example.net/admin", "shop.example.net/", "shop.example.net/contact", "www.example.com/contact/x"])
def test_a_flag_cant_open_what_the_target_closes(entry):
    with pytest.raises(ValueError, match="isn't in acme's path scope; with --target, --path-scope can only narrow it"):
        given({"path_scope": ["www.example.com/ok", entry]})
    for some in ("*/anything", "shop.example.net/*/v1"):        # with a star it can be right for some addresses: the gate asks both
        assert given({"path_scope": [some]}) == ([some], None)


def test_path_rules_in_a_config_file_that_are_about_another_target_are_left_out():
    own = {"path_scope": ["www.example.com/a", "www.example.org/b"], "path_exclude": ["*/c", "vpn.corp.example.com/d", "x.example.org/e"]}
    assert given({}, own) == (["www.example.com/a"], ["*/c"])
    assert given({"path_exclude": ["*/f"]}, own) == (["www.example.com/a"], ["*/f"])        # a flag goes before the config file


def test_a_mistake_in_a_path_rule_says_where_it_is():
    with pytest.raises(ValueError, match="--path-exclude: 'x'"):
        given({"path_exclude": ["x"]})
    with pytest.raises(ValueError, match="path_scope in the config file: 'x'"):
        given({}, {"path_scope": ["x"]})
    for overrides, own in (({"path_exclude": ["*/"]}, {}), ({}, {"path_exclude": ["*/"]})):
        with pytest.raises(ValueError, match="closes off everything"):
            given(overrides, own)
