import dataclasses
import json
import pytest
from Huginn import HuginnConfig as config_module
from Huginn.HuginnConfig import HuginnConfig, RESOLVER_SETTINGS
from Huginn.HuginnCLI import build_config, parse_args, require_names
from Proteus.ProteusCLI import parse_args as proteus_parse_args

NOT_SETTINGS = {"known_path", "candidates_path", "collected_path", "cfg_path", "target"}


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    # the real huginn_config.json can never change the outcome of a test here
    monkeypatch.setattr(config_module, "HUGINN_CONFIG", tmp_path / "no_default_config.json")


def config_from(argv):
    # the same two steps main() does; --scope comes last, so it also ends a list flag like --resolver-rtypes before it
    return build_config(parse_args(["--known", "known.txt"] + argv + ["--scope", "example.com", "*.example.com"]))


# --- the names to resolve ---

def test_known_and_candidates_are_read():
    args = parse_args(["--known", "k.txt", "--candidates", "c.txt", "--scope", "example.com", "*.example.com"])
    assert (args.known_path, args.candidates_path) == ("k.txt", "c.txt")


@pytest.mark.parametrize("argv", [["--known", "k.txt"], ["--candidates", "c.txt"]])
def test_one_of_the_two_is_enough(argv):
    parse_args(argv + ["--scope", "example.com", "*.example.com"])


def test_neither_known_nor_candidates_exits_and_says_why(capsys):
    args = parse_args(["--scope", "*.example.com"])
    with pytest.raises(SystemExit) as exit_info:
        require_names(args, build_config(args))
    assert exit_info.value.code == 2
    assert "--known FILE, --collected FILE or --candidates FILE" in capsys.readouterr().err


def test_a_scope_with_exact_hosts_is_enough_without_files(tmp_path):
    # the scope's decision EP1; the scope may come from a target too
    for argv in (["--scope", "www.example.com"], ["--target", target_file(tmp_path, include='"*.example.com", "www.example.com"')]):
        args = parse_args(argv)
        require_names(args, build_config(args))


def test_usage_line_says_huginn(capsys):
    with pytest.raises(SystemExit):
        parse_args(["--help"])
    assert capsys.readouterr().out.startswith("usage: huginn ")


# --- the settings ---

def test_every_config_setting_has_an_argument():
    # fails when a setting is added to HuginnConfig but not to the CLI, or the other way round
    config_settings = {field.name for field in dataclasses.fields(HuginnConfig)}
    cli_arguments = set(vars(parse_args(["--known", "k.txt"])))
    assert cli_arguments - NOT_SETTINGS == config_settings


def test_every_setting_is_none_when_not_given():
    # None is the "not given" marker build_config relies on; a real default here would overwrite the JSON
    args = vars(parse_args(["--known", "k.txt"]))
    assert all(value is None for name, value in args.items() if name not in NOT_SETTINGS)


def test_proteus_takes_exactly_the_same_resolver_flags():
    # both CLIs get them from add_resolver_arguments, so a new resolver flag shows up in both
    proteus_arguments = set(vars(proteus_parse_args(["known.txt"])))
    assert RESOLVER_SETTINGS <= proteus_arguments


def test_names_and_config_path_are_not_passed_on_as_settings(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"resolver_rate": 10}))
    config = build_config(parse_args(["--known", "k.txt", "--candidates", "c.txt", "-c", str(path), "--scope", "example.com", "*.example.com"]))
    assert config.resolver_rate == 10


def test_flags_end_up_in_the_config():
    config = config_from(["--resolver-rate", "20", "--no-wildcard-detection", "--resolver-rtypes", "AAAA", "A", "-s"])
    assert (config.resolver_rate, config.wildcard_detection, config.resolver_rtypes, config.silent) == (20, False, ["AAAA", "A"], True)


def test_flag_beats_json(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"resolver_rate": 10, "wildcard_probes": 5}))
    config = config_from(["-c", str(path), "--resolver-rate", "20"])
    assert (config.resolver_rate, config.wildcard_probes) == (20, 5)


def test_scope_flags_end_up_cleaned():
    config = build_config(parse_args(["--known", "k.txt", "--scope", "*.Example.com", "--scope-exclude", "corp.example.com"]))
    assert (config.scope, config.scope_exclude) == (["*.example.com"], ["corp.example.com"])


def test_no_scope_raises():
    with pytest.raises(ValueError, match="scope is required"):
        build_config(parse_args(["--known", "k.txt"]))


def test_resolved_path_flag(tmp_path):
    path = str(tmp_path / "out.json")
    assert config_from(["--resolved-path", path]).resolved_path == path


def test_bad_flag_value_is_rejected_by_the_config():
    with pytest.raises(ValueError, match="resolver_min_rate"):
        config_from(["--resolver-rate", "3", "--resolver-min-rate", "5"])


def test_there_is_no_lifetime_flag_anymore():
    with pytest.raises(SystemExit):
        parse_args(["--known", "k.txt", "--resolver-lifetime", "5"])



def test_the_tuning_flags_have_their_own_section_in_the_help(capsys):
    with pytest.raises(SystemExit):
        parse_args(["--help"])
    help_text = capsys.readouterr().out
    section = help_text[help_text.index("Advanced tuning (Huginn)"):]
    for flag in ("--pacer-window", "--pacer-stall-share", "--retry-cooldown", "--canary-in-flight", "--pool-timeouts-in-a-row",
                 "--pool-low-share", "--trusted-min-rate", "--resolver-list-stale-days", "--progress-interval"):
        assert flag in section
    assert "--resolver-rate" not in section


def test_tuning_flags_end_up_in_the_config():
    config = config_from(["--pacer-window", "50", "--retry-cooldown", "0.5", "--canary-in-flight", "20", "--pool-low-share", "0.3"])
    assert (config.pacer_window, config.retry_cooldown, config.canary_in_flight, config.pool_low_share) == (50, 0.5, 20, 0.3)



# --- output and verbose (checkpoint J) ---

@pytest.mark.parametrize("argv, output, verbose", [
    ([], None, None), (["--output", "plain"], "plain", None), (["--output", "rich", "-v"], "rich", 1), (["-vv"], None, 2),
    (["-v", "--verbose"], None, 2),
])
def test_output_and_verbose_flags(argv, output, verbose):
    args = parse_args(["--known", "k.txt"] + argv)
    assert (args.output, args.verbose) == (output, verbose)


def test_an_unknown_output_style_exits():
    with pytest.raises(SystemExit):
        parse_args(["--known", "k.txt"] + ["--output", "fancy"])


# --- --target (Heimdall): the target's scope, its rules over the settings ---

TARGET = '''rules_checked = {today}
[scope]
include = [{include}]
exclude = ["*.corp.example.com"]
[rules]
allowed = [{allowed}]
{limit}
'''


def target_file(tmp_path, allowed='"dns"', limit="[rules.rate_limits]\ndns = 20", include='"*.example.com"'):
    import datetime
    path = tmp_path / "acme" / "target.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TARGET.format(today=datetime.date.today(), allowed=allowed, limit=limit, include=include))
    return str(path)


def target_config(tmp_path, argv=(), **target):
    return build_config(parse_args(["--known", "known.txt", "--target", target_file(tmp_path, **target), *argv]))


def test_target_is_not_a_setting():
    assert parse_args(["--known", "k.txt", "--target", "acme", "--scope", "example.com", "*.example.com"]).target == "acme"


def test_with_a_target_its_scope_is_used_and_resolver_rate_held_to_its_dns_limit(tmp_path, capsys):
    config = target_config(tmp_path)
    assert (config.scope, config.scope_exclude, config.resolver_rate) == (["*.example.com"], ["*.corp.example.com"], 20)
    assert "resolver_rate lowered from 50 to 20" in capsys.readouterr().err


def test_with_a_target_a_resolver_rate_flag_above_its_limit_stops(tmp_path):
    with pytest.raises(ValueError, match="--resolver-rate 100 breaks acme's rules: dns traffic at most 20 per second"):
        target_config(tmp_path, ["--resolver-rate", "100"])


def test_with_a_target_a_config_file_rate_above_its_limit_is_lowered(tmp_path):
    path = tmp_path / "huginn.json"
    path.write_text(json.dumps({"resolver_rate": 300}))
    assert target_config(tmp_path, ["-c", str(path)]).resolver_rate == 20


def test_with_a_target_that_doesnt_allow_dns_huginn_doesnt_run(tmp_path):
    with pytest.raises(ValueError, match="don't allow dns traffic, which Huginn sends"):
        target_config(tmp_path, allowed='"passive"')


def test_with_a_target_scope_can_be_narrowed(tmp_path):
    config = target_config(tmp_path, ["--scope", "shop.example.com"])
    assert (config.scope, config.scope_exclude) == (["shop.example.com"], None)


def test_a_rate_below_the_targets_is_left_alone(tmp_path):
    assert target_config(tmp_path, ["--resolver-rate", "1000"], limit="[rules.rate_limits]\ndns = 1000").resolver_rate == 1000


def test_with_a_target_scope_exclude_adds_to_its_exclusions(tmp_path):
    assert target_config(tmp_path, ["--scope-exclude", "dev.example.com"]).scope_exclude == ["*.corp.example.com", "dev.example.com"]


def test_a_config_file_with_a_target_keeps_its_exclusions_and_its_lowest_rate_fits(tmp_path):
    (tmp_path / "settings.json").write_text('{"resolver_rate": 100, "resolver_min_rate": 90, "scope_exclude": ["old.example.com"]}')
    config = target_config(tmp_path, ["-c", str(tmp_path / "settings.json")])
    assert "old.example.com" in config.scope_exclude and config.resolver_rate == config.resolver_min_rate < 90
