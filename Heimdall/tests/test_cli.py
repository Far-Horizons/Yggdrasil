import dataclasses
import pytest
from Heimdall import HeimdallConfig as config_module
from Heimdall.HeimdallCLI import NOT_SETTINGS, build_config, parse_args
from Heimdall.HeimdallConfig import HeimdallConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "HEIMDALL_CONFIG", tmp_path / "no_default_config.json")


def test_the_three_commands_and_their_arguments():
    assert (parse_args(["new", "acme"]).command, parse_args(["new", "acme"]).target) == ("new", "acme")
    assert parse_args(["show", "targets/acme/target.toml"]).target == "targets/acme/target.toml"
    args = parse_args(["check", "acme", "www.acme.com"])
    assert (args.command, args.target, args.host) == ("check", "acme", "www.acme.com")


def test_a_command_is_required(capsys):
    with pytest.raises(SystemExit) as exit_info:
        parse_args([])
    assert exit_info.value.code == 2


def test_usage_line_says_heimdall(capsys):
    with pytest.raises(SystemExit):
        parse_args(["--help"])
    assert capsys.readouterr().out.startswith("usage: heimdall ")


def test_every_config_setting_has_an_argument():
    # fails when a setting is added to HeimdallConfig but not to the CLI, or the other way round
    config_settings = {field.name for field in dataclasses.fields(HeimdallConfig)}
    cli_arguments = set(vars(parse_args(["show", "acme"])))
    assert cli_arguments - set(NOT_SETTINGS) == config_settings


def test_every_setting_is_none_when_not_given():
    args = vars(parse_args(["show", "acme"]))
    assert all(value is None for name, value in args.items() if name not in NOT_SETTINGS)


def test_flags_end_up_in_the_config(tmp_path):
    config = build_config(parse_args(["--targets-path", str(tmp_path), "--rules-max-age-days", "7", "--default-http-rate", "2.5", "--default-dns-rate", "50", "--max-rest-hours", "1.5", "show", "acme"]))
    assert (config.targets_path, config.rules_max_age_days, config.default_http_rate, config.default_dns_rate, config.max_rest_hours) == (str(tmp_path), 7, 2.5, 50, 1.5)
