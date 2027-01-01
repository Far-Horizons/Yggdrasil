import dataclasses
import json
import pytest
from Modgud import ModgudConfig as config_module
from Modgud.ModgudCLI import NOT_SETTINGS, build_config, parse_args
from Modgud.ModgudConfig import ModgudConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "MODGUD_CONFIG", tmp_path / "no_default_config.json")


# What every setting is when nothing is passed. A new setting needs the field, a check in enforce_consistency if it can be invalid, a flag in
# ModgudCLI, and its default here
EXPECTED_DEFAULTS = {"stay_below": 0.8, "least_requests": 5, "days_before_more": 3, "more": 1.25, "max_rest_hours": 24}


def test_the_defaults():
    assert dataclasses.asdict(ModgudConfig()) == EXPECTED_DEFAULTS


@pytest.mark.parametrize("name, wrong, right", [
    ("stay_below", [0, -1, 1.01, True, "0.8", float("nan")], [0.01, 1]), ("more", [1, 0.5, True, "2", float("inf")], [1.01, 10]), ("max_rest_hours", [0, -1, True, "6", float("inf")], [0.1, 1000]),
    ("least_requests", [0, 1.5, True, "5"], [1, 100]), ("days_before_more", [0, 1.5, True, "3"], [1, 100]),
])
def test_what_a_setting_can_be(name, wrong, right):
    for value in wrong:
        with pytest.raises(ValueError, match=name):
            ModgudConfig(**{name: value})
    for value in right:
        assert getattr(ModgudConfig(**{name: value}), name) == value


def test_every_setting_has_a_flag():
    assert set(vars(parse_args(["forget", "acme", "--everything"]))) - set(NOT_SETTINGS) == set(EXPECTED_DEFAULTS)


def test_flags_end_up_in_the_config():
    config = build_config(parse_args(["--stay-below", "0.5", "--least-requests", "7", "--days-before-more", "9", "--more", "2", "--max-rest-hours", "1.5", "show", "acme"]))
    assert dataclasses.asdict(config) == {"stay_below": 0.5, "least_requests": 7, "days_before_more": 9, "more": 2, "max_rest_hours": 1.5}


def test_the_file_and_then_the_flag(tmp_path):
    (tmp_path / "mine.json").write_text(json.dumps({"more": 2, "least_requests": 9}))
    config = ModgudConfig.from_json(tmp_path / "mine.json", {"more": 3})
    assert (config.more, config.least_requests) == (3, 9)
