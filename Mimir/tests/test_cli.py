import dataclasses
import pytest
from Mimir import MimirConfig as config_module
from Mimir.MimirCLI import NOT_SETTINGS, build_config, parse_args
from Mimir.MimirConfig import MimirConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "MIMIR_CONFIG", tmp_path / "no_default_config.json")


def test_import_takes_a_target_and_files():
    args = parse_args(["import", "--target", "acme", "a.json", "b.json"])
    assert (args.command, args.target, args.files) == ("import", "acme", ["a.json", "b.json"])


@pytest.mark.parametrize("argv", [[], ["import", "a.json"], ["import", "--target", "acme"]])
def test_a_command_its_target_and_files_are_required(argv, capsys):
    with pytest.raises(SystemExit) as exit_info:
        parse_args(argv)
    assert exit_info.value.code == 2


def test_usage_line_says_mimir(capsys):
    with pytest.raises(SystemExit):
        parse_args(["--help"])
    assert capsys.readouterr().out.startswith("usage: mimir ")


def test_every_config_setting_has_an_argument():
    cli_arguments = set(vars(parse_args(["import", "--target", "acme", "a.json"])))
    assert cli_arguments - set(NOT_SETTINGS) == {field.name for field in dataclasses.fields(MimirConfig)}


def test_every_setting_is_none_when_not_given():
    args = vars(parse_args(["import", "--target", "acme", "a.json"]))
    assert all(value is None for name, value in args.items() if name not in NOT_SETTINGS)


def test_the_db_path_flag_ends_up_in_the_config(tmp_path):
    config = build_config(parse_args(["--db-path", str(tmp_path / "x.db"), "import", "--target", "acme", "a.json"]))
    assert config.db_path == str(tmp_path / "x.db")
