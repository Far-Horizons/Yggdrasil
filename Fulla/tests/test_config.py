import dataclasses
import json
import pytest
from Fulla import FullaConfig as config_module
from Fulla.FullaCLI import NOT_SETTINGS, build_config, parse_args
from Fulla.FullaConfig import FullaConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "FULLA_CONFIG", tmp_path / "no_default_config.json")


# What every setting is when nothing is passed. A new setting needs the field, a check in enforce_consistency if it can be invalid, a flag in
# FullaCLI, and its default here
EXPECTED_DEFAULTS = {"expire_days": None}


def test_the_defaults():
    assert dataclasses.asdict(FullaConfig()) == EXPECTED_DEFAULTS


def test_every_setting_has_a_flag():
    flags = set(vars(parse_args(["delete", "acme", "--everything"]))) - set(NOT_SETTINGS)
    assert flags == set(EXPECTED_DEFAULTS)


@pytest.mark.parametrize("days", [0, -1, 1.5, True, "7"])
def test_days_that_make_no_sense(days):
    with pytest.raises(ValueError, match="expire_days"):
        FullaConfig(expire_days=days)


def test_the_file_and_then_the_flag(tmp_path):
    (tmp_path / "mine.json").write_text(json.dumps({"expire_days": 90}))
    of = lambda *more: build_config(parse_args(["-c", str(tmp_path / "mine.json"), *more])).expire_days
    assert (of("show", "acme"), of("delete", "acme", "--expire-days", "7")) == (90, 7)


@pytest.mark.parametrize("arguments, message", [
    (["show"], "give a target, or a folder"), (["show", "acme", "--copies-path", "x"], "give a target, or a folder"),
    (["delete", "acme"], "say what to delete"), (["delete", "acme", "--yes"], "say what to delete"),
    (["delete", "acme", "--everything", "--site", "a.example.com"], "say what to delete"), (["delete", "acme", "--everything", "--expire-days", "3"], "say what to delete"),
])
def test_an_order_that_isnt_clear_is_refused(arguments, message, capsys):
    with pytest.raises(SystemExit) as ended:
        parse_args(arguments)
    assert ended.value.code == 2 and message in capsys.readouterr().err
