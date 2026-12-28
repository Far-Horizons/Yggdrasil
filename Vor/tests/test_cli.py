import dataclasses
import datetime
import pytest
from Vor import VorConfig as config_module
from Vor.VorCLI import NOT_SETTINGS, build_config, build_rules, parse_args
from Vor.VorConfig import VorConfig

SCOPE = ["--scope", "*.example.com"]


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "VOR_CONFIG", tmp_path / "no_default_config.json")


def test_usage_line_says_vor(capsys):
    with pytest.raises(SystemExit):
        parse_args(["--help"])
    assert capsys.readouterr().out.startswith("usage: vor ")


def test_every_config_setting_has_an_argument_and_none_has_a_default():
    args = vars(parse_args([]))
    assert set(args) - set(NOT_SETTINGS) == {field.name for field in dataclasses.fields(VorConfig)}
    assert all(value is None for value in args.values())


def test_flags_end_up_in_the_config():
    config = build_config(parse_args([*SCOPE, "--scope-exclude", "corp.example.com", "--output-path", "a.json", "--names-path", "b.txt", "-s", "--output", "plain", "-vv",
                                      "--sources", "thc", "chaos", "--keys-path", "k.toml", "--source-rate", "0.25", "--max-pages", "3", "--tries", "1", "--http-timeout", "5",
                                      "--resolvers", "192.0.2.1", "--dns-timeout", "1.5", "--no-network-check"]))
    assert config == VorConfig(scope=["*.example.com"], scope_exclude=["corp.example.com"], output_path="a.json", names_path="b.txt", silent=True, output="plain", verbose=2,
                               sources=["thc", "chaos"], keys_path="k.toml", source_rate=0.25, max_pages=3, tries=1, http_timeout=5.0, resolvers=["192.0.2.1"], dns_timeout=1.5,
                               network_check=False)


def test_the_previous_file_isnt_a_setting():
    args = parse_args([*SCOPE, "--previous", "old.json"])
    assert args.previous_path == "old.json" and build_config(args) == VorConfig(scope=["*.example.com"])


def test_an_unknown_source_is_refused():
    with pytest.raises(SystemExit):
        parse_args([*SCOPE, "--sources", "crtsh"])


def test_a_config_file_can_be_named(tmp_path):
    path = tmp_path / "mine.json"
    path.write_text('{"tries": 9}')
    assert build_config(parse_args([*SCOPE, "-c", str(path)])).tries == 9


# --- --target ---

def target_args(tmp_path, *argv, allowed='"passive"'):
    path = tmp_path / "acme" / "target.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f'''rules_checked = {datetime.date.today()}
[scope]
include = ["*.example.com"]
exclude = ["*.corp.example.com"]
[rules]
allowed = [{allowed}]
headers = ["X-Bug-Bounty: me"]
[rules.rate_limits]
http = 0.1
dns = 200
''')
    return parse_args(["--target", str(path), *argv])


@pytest.mark.parametrize("argv", [[], ["-c", "own"]])
def test_a_target_gives_the_scope_and_only_passive_has_to_be_allowed(tmp_path, argv):
    if argv:
        argv = ["-c", str(tmp_path / "own.json")]
        (tmp_path / "own.json").write_text('{"tries": 9}')
    args = target_args(tmp_path, *argv)
    config = build_config(args)
    assert (config.scope, config.scope_exclude, config.tries) == (["*.example.com"], ["*.corp.example.com"], 9 if argv else 3)
    assert config.source_rate == 0.5        # the program's http limit is about its own servers
    rules = build_rules(args, config)
    assert (rules.target, rules.allowed, rules.headers) == ("acme", frozenset({"passive"}), [])


def test_a_program_that_doesnt_allow_passive_is_left_alone(tmp_path):
    with pytest.raises(ValueError, match="don't allow passive traffic, which Vor sends"):
        build_config(target_args(tmp_path, allowed='"dns", "http"'))


def test_with_a_target_the_scope_can_only_be_narrowed(tmp_path):
    assert build_config(target_args(tmp_path, "--scope", "*.dev.example.com")).scope == ["*.dev.example.com"]
    with pytest.raises(ValueError, match="outside acme's scope"):
        build_config(target_args(tmp_path, "--scope", "*.example.net"))


def test_without_a_target_the_rules_are_the_scope():
    args = parse_args(SCOPE)
    rules = build_rules(args, build_config(args))
    assert (rules.scope, rules.target) == (["*.example.com"], None)


def test_exclusions_in_a_config_file_stay_with_a_target(tmp_path):
    (tmp_path / "settings.json").write_text('{"scope_exclude": ["old.example.com"]}')
    assert "old.example.com" in build_config(target_args(tmp_path, "-c", str(tmp_path / "settings.json"))).scope_exclude
