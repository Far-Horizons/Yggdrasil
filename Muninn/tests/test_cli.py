import dataclasses
import datetime
import pytest
from Muninn import MuninnConfig as config_module
from Muninn.MuninnCLI import NOT_SETTINGS, build_config, build_rules, parse_args
from Muninn.MuninnConfig import MuninnConfig

SCOPE = ["--scope", "*.example.com"]


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "MUNINN_CONFIG", tmp_path / "no_default_config.json")


def test_usage_line_says_muninn(capsys):
    with pytest.raises(SystemExit):
        parse_args(["--help"])
    assert capsys.readouterr().out.startswith("usage: muninn ")


def test_every_config_setting_has_an_argument_and_none_has_a_default():
    args = vars(parse_args(["resolved.json"]))
    assert set(args) - set(NOT_SETTINGS) == {field.name for field in dataclasses.fields(MuninnConfig)}
    assert args.pop("input_path") == "resolved.json" and all(value is None for value in args.values())


def test_flags_end_up_in_the_config():
    argv = ["r.json", *SCOPE, "--scope-exclude", "corp.example.com", "--output-path", "a.json", "-s", "--output", "plain", "-vv", "--ports", "80", "8443", "--redirects", "1", "--no-favicon",
            "--max-body", "10", "--no-keep-pages", "--no-browser-retry", "--browser-agent", "me", "--header", "X-A: 1", "--header", "X-B: 2", "--http-rate", "2.5", "--http-concurrency", "3",
            "--per-address", "1", "--http-timeout", "4", "--pause", "5", "--max-pauses", "6", "--stall-after", "7", "--resolvers", "192.0.2.1", "--dns-timeout", "1.5", "--no-network-check"]
    assert build_config(parse_args(argv)) == MuninnConfig(
        scope=["*.example.com"], scope_exclude=["corp.example.com"], output_path="a.json", silent=True, output="plain", verbose=2, ports=[80, 8443], redirects=1, favicon=False, max_body=10,
        keep_pages=False, browser_retry=False, browser_agent="me", headers=["X-A: 1", "X-B: 2"], http_rate=2.5, http_concurrency=3, per_address=1, http_timeout=4.0, pause=5.0, max_pauses=6,
        stall_after=7, resolvers=["192.0.2.1"], dns_timeout=1.5, network_check=False)


def test_a_config_file_can_be_named(tmp_path):
    (tmp_path / "mine.json").write_text('{"redirects": 9}')
    assert build_config(parse_args(["r.json", *SCOPE, "-c", str(tmp_path / "mine.json")])).redirects == 9


def target_args(tmp_path, *argv, allowed='"dns", "http"', headers='"X-Bug-Bounty: me"'):
    path = tmp_path / "acme" / "target.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f'rules_checked = {datetime.date.today()}\n[scope]\ninclude = ["*.example.com"]\nexclude = ["*.corp.example.com"]\n[rules]\nallowed = [{allowed}]\nheaders = [{headers}]\n'
                    f'[rules.rate_limits]\nhttp = 2\n')
    return parse_args(["r.json", "--target", str(path), *argv])


def test_a_target_gives_scope_and_headers_and_holds_the_rate(tmp_path):
    (tmp_path / "own.json").write_text('{"redirects": 9}')
    args = target_args(tmp_path, "-c", str(tmp_path / "own.json"), "--header", "X-Extra: 1")
    config = build_config(args)
    assert (config.scope, config.scope_exclude, config.headers, config.http_rate, config.redirects) == (["*.example.com"], ["*.corp.example.com"], ["X-Bug-Bounty: me", "X-Extra: 1"], 2, 9)
    rules = build_rules(args, config)
    assert (rules.target, rules.headers, rules.rate_limits) == ("acme", config.headers, {"http": 2})
    with pytest.raises(ValueError, match="breaks acme's rules"):
        build_config(target_args(tmp_path, "--http-rate", "5"))


def test_a_target_that_requires_a_user_agent_is_never_asked_as_a_browser(tmp_path):
    assert not build_config(target_args(tmp_path, headers='"User-Agent: research-me"')).tries_as_browser


@pytest.mark.parametrize("allowed", ['"dns"', '"http"'])
def test_both_kinds_of_traffic_have_to_be_allowed(tmp_path, allowed):
    with pytest.raises(ValueError, match="traffic, which Muninn sends"):
        build_config(target_args(tmp_path, allowed=allowed))


def test_headers_and_exclusions_in_a_config_file_stay_with_a_target(tmp_path):
    # the User-Agent in the file was dropped, and after a 403 Muninn went on as a browser: against its decision HP7
    (tmp_path / "settings.json").write_text('{"headers": ["User-Agent: mine"], "scope_exclude": ["old.example.com"]}')
    config = build_config(target_args(tmp_path, "-c", str(tmp_path / "settings.json")))
    assert config.headers == ["X-Bug-Bounty: me", "User-Agent: mine"] and "old.example.com" in config.scope_exclude and not config.tries_as_browser
