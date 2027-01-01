import dataclasses
import json
import pytest
from Charon import CharonConfig as config_module
from Charon.CharonCLI import NOT_SETTINGS, build_config, parse_args
from Charon.CharonConfig import CharonConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    # the real charon_config.json can never change the outcome of a test here
    monkeypatch.setattr(config_module, "CHARON_CONFIG", tmp_path / "no_default_config.json")


def config_from(argv):
    # the same two steps main() does
    return build_config(parse_args(["resolved.json"] + argv + ["--scope", "example.com", "*.example.com"]))


def test_the_input_file_is_read():
    assert parse_args(["resolved.json", "--scope", "example.com", "*.example.com"]).input_path == "resolved.json"


def test_no_input_file_exits(capsys):
    with pytest.raises(SystemExit) as exit_info:
        parse_args(["--scope", "example.com", "*.example.com"])
    assert exit_info.value.code == 2
    assert "RESOLVED_JSON" in capsys.readouterr().err


def test_usage_line_says_charon(capsys):
    with pytest.raises(SystemExit):
        parse_args(["--help"])
    assert capsys.readouterr().out.startswith("usage: charon ")


def test_every_config_setting_has_an_argument():
    # fails when a setting is added to CharonConfig but not to the CLI, or the other way round
    config_settings = {field.name for field in dataclasses.fields(CharonConfig)}
    cli_arguments = set(vars(parse_args(["resolved.json"])))
    assert cli_arguments - set(NOT_SETTINGS) == config_settings


def test_every_setting_is_none_when_not_given():
    # None is the "not given" marker build_config relies on; a real default here would overwrite the JSON
    args = vars(parse_args(["resolved.json"]))
    assert all(value is None for name, value in args.items() if name not in NOT_SETTINGS)


def test_flags_end_up_in_the_config(tmp_path):
    config = config_from(["--output-path", str(tmp_path / "out.json"), "--output", "plain", "-vv", "-s",
                          "--scope-exclude", "corp.example.com"])
    assert (config.output_path, config.output, config.verbose, config.silent) == (str(tmp_path / "out.json"), "plain", 2, True)
    assert config.scope_exclude == ["corp.example.com"]


def test_the_input_and_config_path_are_not_passed_on_as_settings(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"output": "plain"}))
    config = build_config(parse_args(["resolved.json", "-c", str(path), "--scope", "example.com", "*.example.com"]))
    assert config.output == "plain"


def test_a_bad_flag_value_is_refused():
    with pytest.raises(SystemExit):
        parse_args(["resolved.json", "--output", "fancy"])


def test_provider_list_flags_end_up_in_the_config(tmp_path):
    curated = tmp_path / "mine.json"
    curated.write_text("{}")
    config = config_from(["--curated-path", str(curated), "--fingerprint-sources", "curated"])
    assert (config.curated_path, config.fingerprint_sources) == (str(curated), "curated")


def test_an_unknown_fingerprint_source_flag_is_refused():
    with pytest.raises(SystemExit):
        parse_args(["resolved.json", "--fingerprint-sources", "ours"])


def test_dns_flags_end_up_in_the_config():
    config = config_from(["--dns-timeout", "1.5", "--dns-concurrency", "3", "--resolvers", "192.0.2.1", "192.0.2.2"])
    assert (config.dns_timeout, config.dns_concurrency, config.resolvers) == (1.5, 3, ["192.0.2.1", "192.0.2.2"])


def test_http_flags_end_up_in_the_config():
    config = config_from(["--http-timeout", "3", "--http-concurrency", "2", "--header", "X-A: 1", "--header", "X-B: 2", "--no-as-browser"])
    assert (config.http_timeout, config.http_concurrency, config.headers, config.as_browser) == (3.0, 2, ["X-A: 1", "X-B: 2"], False)


def test_the_http_rate_flag_takes_a_fraction():
    assert config_from(["--http-rate", "2.5"]).http_rate == 2.5


# --- --target (Heimdall): scope, exclusions and headers from the target, http_rate held to its http limit ---

TARGET = '''rules_checked = {today}
[scope]
include = ["*.example.com"]
exclude = ["*.corp.example.com"]
[rules]
allowed = [{allowed}]
headers = ["X-Bug-Bounty: me", "user-agent: research-bot"]
[rules.rate_limits]
http = 2
dns = 200
'''


def target_config(tmp_path, argv=(), allowed='"dns", "http"'):
    import datetime
    path = tmp_path / "acme" / "target.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TARGET.format(today=datetime.date.today(), allowed=allowed))
    return build_config(parse_args(["resolved.json", "--target", str(path), *argv]))


def test_with_a_target_its_scope_exclusions_and_headers_are_used_and_http_rate_held(tmp_path, capsys):
    config = target_config(tmp_path, ["--header", "X-Extra: 1"])
    assert (config.scope, config.scope_exclude) == (["*.example.com"], ["*.corp.example.com"])
    assert config.headers == ["X-Bug-Bounty: me", "user-agent: research-bot", "X-Extra: 1"]
    assert config.http_rate is None         # the gate holds it to the target's rate
    (tmp_path / "settings.json").write_text('{"http_rate": 10}')
    assert target_config(tmp_path, ["-c", str(tmp_path / "settings.json")]).http_rate == 2
    assert "http_rate lowered from 10 to 2" in capsys.readouterr().err


def test_with_a_target_an_http_rate_flag_above_its_limit_stops(tmp_path):
    with pytest.raises(ValueError, match="--http-rate 5 breaks acme's rules: http traffic at most 2 per second"):
        target_config(tmp_path, ["--http-rate", "5"])


def test_with_a_target_a_header_cant_replace_a_required_one(tmp_path):
    with pytest.raises(ValueError, match="would replace a header acme's rules require"):
        target_config(tmp_path, ["--header", "User-Agent: something else"])


@pytest.mark.parametrize("allowed, refused", [('"dns"', "http"), ('"http"', "dns"), ('"passive"', "dns or http")])
def test_with_a_target_charon_needs_dns_and_http_allowed(tmp_path, allowed, refused):
    with pytest.raises(ValueError, match=f"don't allow {refused} traffic, which Charon sends"):
        target_config(tmp_path, allowed=allowed)


def test_with_a_target_no_scope_flag_is_needed(tmp_path):
    # Charon always needs a scope (decision T11); the target gives it
    assert target_config(tmp_path).scope == ["*.example.com"]


def test_headers_and_exclusions_in_a_config_file_stay_with_a_target(tmp_path):
    (tmp_path / "settings.json").write_text('{"headers": ["X-Mine: 1"], "scope_exclude": ["old.example.com"]}')
    config = target_config(tmp_path, ["-c", str(tmp_path / "settings.json")])
    assert config.headers[-1] == "X-Mine: 1" and "X-Bug-Bounty: me" in config.headers and "old.example.com" in config.scope_exclude


def test_the_flags_for_pages_and_busy_servers_end_up_in_the_config(tmp_path):
    config = config_from(["--copies-path", str(tmp_path), "--per-address", "3", "--max-body", "9000", "--fingerprint-body", "800", "--pause", "7.5", "--max-pauses", "1", "--longest-wait", "90"])
    assert (config.copies_path, config.per_address, config.max_body, config.fingerprint_body, config.pause, config.max_pauses, config.longest_wait) == (str(tmp_path), 3, 9000, 800, 7.5, 1, 90.0)
