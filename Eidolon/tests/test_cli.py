import dataclasses
import datetime
import pytest
from Eidolon import EidolonConfig as config_module
from Eidolon.EidolonCLI import NOT_SETTINGS, build_config, build_rules, parse_args
from Eidolon.EidolonConfig import BROWSER_SETTINGS, EidolonConfig
from Viracocha import ViracochaConfig as browser_module

SCOPE = ["--scope", "*.example.com"]


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "EIDOLON_CONFIG", tmp_path / "no_default_config.json")
    monkeypatch.setattr(browser_module, "VIRACOCHA_CONFIG", tmp_path / "no_browser_config.json")


def test_every_setting_has_a_flag_and_every_flag_is_a_setting_or_known_not_to_be():
    args = vars(parse_args(["web.json"]))
    ours = {field.name for field in dataclasses.fields(EidolonConfig)} - {"browser_settings"}
    assert set(args) - set(NOT_SETTINGS) == ours | BROWSER_SETTINGS
    assert args.pop("input_path") == "web.json" and parse_args(["w.json", "--previous", "a.json"]).previous_path == "a.json" and all(value is None for value in args.values())


def test_flags_end_up_in_the_config():
    argv = ["w.json", *SCOPE, "--scope-exclude", "corp.example.com", "--output-path", "a.json", "-s", "--output", "plain", "-vv", "--width", "800", "--height", "600", "--quality", "50",
            "--refresh-days", "3", "--same-picture", "0.5", "--same-look", "0.1", "--look-threads", "4", "--model-path", "m.onnx",
            "--page-time", "20", "--settle", "0.5", "--max-parts", "9", "--max-part", "99", "--file-copy-minutes", "5", "--copies-path", "mine", "--no-outside-parts", "--no-as-browser", "--header", "X-A: 1", "--header", "X-B: 2",
            "--browser", "/opt/b", "--browser-memory", "999", "--http-rate", "2.5", "--outside-rate", "3.5", "--pages-at-once", "3", "--per-address", "1", "--http-timeout", "4", "--pause", "5", "--max-pauses", "6",
            "--stall-after", "7", "--resolvers", "192.0.2.1", "--dns-timeout", "1.5", "--no-network-check"]
    assert build_config(parse_args(argv)) == EidolonConfig(
        scope=["*.example.com"], scope_exclude=["corp.example.com"], output_path="a.json", silent=True, output="plain", verbose=2, width=800, height=600, quality=50, refresh_days=3, same_picture=0.5, same_look=0.1, look_threads=4, model_path="m.onnx", page_time=20.0, settle=0.5,
        max_parts=9, max_part=99, file_copy_minutes=5, copies_path="mine", outside_parts=False, as_browser=False, headers=["X-A: 1", "X-B: 2"], browser_settings={"browser": "/opt/b", "browser_memory": 999}, http_rate=2.5, outside_rate=3.5, pages_at_once=3,
        per_address=1, http_timeout=4.0, pause=5.0, max_pauses=6, stall_after=7, resolvers=["192.0.2.1"], dns_timeout=1.5, network_check=False)


def test_a_config_file_can_be_named(tmp_path):
    (tmp_path / "mine.json").write_text('{"settle": 9}')
    assert build_config(parse_args(["w.json", *SCOPE, "-c", str(tmp_path / "mine.json")])).settle == 9


def target_args(tmp_path, *argv, allowed='"dns", "http"'):
    path = tmp_path / "acme" / "target.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f'rules_checked = {datetime.date.today()}\n[scope]\ninclude = ["*.example.com"]\nexclude = ["*.corp.example.com"]\n[rules]\nallowed = [{allowed}]\nheaders = ["X-Bug-Bounty: me"]\n'
                    f'[rules.rate_limits]\nhttp = 2\ndns = 200\n')
    return parse_args(["w.json", "--target", str(path), *argv])


def test_a_target_gives_scope_and_headers_and_holds_the_rate(tmp_path):
    (tmp_path / "own.json").write_text('{"settle": 9, "headers": ["X-Mine: 1"], "browser_memory": 700}')
    args = target_args(tmp_path, "-c", str(tmp_path / "own.json"))
    config = build_config(args)
    assert (config.scope, config.scope_exclude, config.headers, config.http_rate, config.settle) == (["*.example.com"], ["*.corp.example.com"], ["X-Bug-Bounty: me", "X-Mine: 1"], None, 9)
    assert config.browser_config().browser_memory == 700
    rules = build_rules(args, config)
    assert (rules.target, rules.headers, rules.rate_limits) == ("acme", config.headers, {"http": 2, "dns": 200})
    with pytest.raises(ValueError, match="breaks acme's rules"):
        build_config(target_args(tmp_path, "--http-rate", "5"))
    assert build_config(target_args(tmp_path, "--http-rate", "1")).http_rate == 1


@pytest.mark.parametrize("allowed", ['"dns"', '"http"'])
def test_both_kinds_of_traffic_have_to_be_allowed(tmp_path, allowed):
    with pytest.raises(ValueError, match="traffic, which Eidolon sends"):
        build_config(target_args(tmp_path, allowed=allowed))
