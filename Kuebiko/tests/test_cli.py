import dataclasses
import datetime
import pytest
from Kuebiko import KuebikoConfig as config_module
from Kuebiko.KuebikoCLI import NOT_SETTINGS, build_config, parse_args
from Kuebiko.KuebikoConfig import KuebikoConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "KUEBIKO_CONFIG", tmp_path / "no_default_config.json")


def test_the_help_says_kuebiko_and_how_to_get_the_lists(capsys):
    with pytest.raises(SystemExit):
        parse_args(["--help"])
    said = capsys.readouterr().out
    assert said.startswith("usage: kuebiko ") and "kuebiko update" in said


def test_every_config_setting_has_an_argument_and_none_has_a_default():
    args = vars(parse_args(["web.json"]))
    assert set(args) - set(NOT_SETTINGS) == {field.name for field in dataclasses.fields(KuebikoConfig)}
    assert args.pop("input_path") == "web.json" and all(value is None for value in args.values())


def test_flags_end_up_in_the_config():
    argv = ["web.json", "--scope", "*.example.com", "--scope-exclude", "corp.example.com", "--lists-path", "l", "--own-list", "o.json", "--max-age-days", "3", "--min-certainty", "10",
            "--hidden-kinds", "CMS", "Blogs", "--output-path", "a.json", "-s", "--output", "plain", "-vv"]
    assert build_config(parse_args(argv)) == KuebikoConfig(scope=["*.example.com"], scope_exclude=["corp.example.com"], lists_path="l", own_list="o.json", max_age_days=3, min_certainty=10,
                                                           hidden_kinds=["CMS", "Blogs"], output_path="a.json", silent=True, output="plain", verbose=2)


def test_nothing_has_to_be_hidden():
    assert build_config(parse_args(["web.json", "--hidden-kinds"])).hidden_kinds == []


def test_a_target_gives_its_scope_and_needs_to_allow_nothing(tmp_path):
    path = tmp_path / "acme" / "target.toml"
    path.parent.mkdir()
    path.write_text(f'rules_checked = {datetime.date.today()}\n[scope]\ninclude = ["*.example.com"]\nexclude = ["*.corp.example.com"]\n[rules]\nallowed = ["passive"]\n')
    (tmp_path / "own.json").write_text('{"min_certainty": 80, "scope_exclude": ["old.example.com"]}')
    config = build_config(parse_args(["web.json", "--target", str(path), "-c", str(tmp_path / "own.json")]))
    assert (config.scope, config.scope_exclude, config.min_certainty) == (["*.example.com"], ["*.corp.example.com", "old.example.com"], 80)
    with pytest.raises(ValueError, match="outside acme's scope"):
        build_config(parse_args(["web.json", "--target", str(path), "--scope", "example.net"]))
