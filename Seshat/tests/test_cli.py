import dataclasses
import datetime
import pathlib
import pytest
from Seshat import SeshatConfig as config_module
from Seshat.SeshatCLI import NOT_SETTINGS, build_config, parse_args, parse_mark_args, target_folder
from Seshat.SeshatConfig import SeshatConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "SESHAT_CONFIG", tmp_path / "no_default_config.json")


def test_the_help_says_seshat_and_how_to_mark(capsys):
    with pytest.raises(SystemExit):
        parse_args(["--help"])
    said = capsys.readouterr().out
    assert said.startswith("usage: seshat ") and "seshat mark" in said


def test_every_config_setting_has_an_argument_and_none_has_a_default():
    args = vars(parse_args([]))
    assert set(args) - set(NOT_SETTINGS) == {field.name for field in dataclasses.fields(SeshatConfig)}
    assert all(value is None for value in args.values())


def test_flags_end_up_in_the_config():
    argv = ["--scope", "*.example.com", "--scope-exclude", "corp.example.com", "--copies-path", "c", "--mark", "--text-time", "2.5", "--text-memory", "300", "--at-once", "2",
            "--output-path", "a.json", "-s", "--output", "plain", "-vv"]
    assert build_config(parse_args(argv)) == SeshatConfig(scope=["*.example.com"], scope_exclude=["corp.example.com"], copies_path="c", mark=True, text_time=2.5, text_memory=300, at_once=2,
                                                          output_path="a.json", silent=True, output="plain", verbose=2)


def test_marking_afterwards():
    args = parse_mark_args(["m.json", "--target", "acme", "--copies-path", "c"])
    assert (args.mentions_path, args.target, args.copies_path) == ("m.json", "acme", "c")
    args = parse_mark_args(["m.json"])
    assert (args.target, args.copies_path) == (None, None)


def test_a_target_gives_its_scope_and_folder_and_needs_to_allow_nothing(tmp_path):
    path = tmp_path / "acme" / "target.toml"
    path.parent.mkdir()
    path.write_text(f'rules_checked = {datetime.date.today()}\n[scope]\ninclude = ["*.example.com"]\nexclude = ["*.corp.example.com"]\n[rules]\nallowed = ["passive"]\n')
    (tmp_path / "own.json").write_text('{"at_once": 3, "scope_exclude": ["old.example.com"]}')
    args = parse_args(["--target", str(path), "-c", str(tmp_path / "own.json")])
    config = build_config(args)
    assert (config.scope, config.scope_exclude, config.at_once) == (["*.example.com"], ["*.corp.example.com", "old.example.com"], 3)
    assert target_folder(args) == pathlib.Path(tmp_path / "acme") and target_folder(parse_args([])) is None
    with pytest.raises(ValueError, match="outside acme's scope"):
        build_config(parse_args(["--target", str(path), "--scope", "example.net"]))
