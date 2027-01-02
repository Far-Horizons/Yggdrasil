import dataclasses
import json
import pathlib
import pytest
from Seshat import SeshatConfig as config_module
from Seshat.SeshatConfig import SeshatConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    # the real seshat_config.json can never change the outcome of a test here
    monkeypatch.setattr(config_module, "SESHAT_CONFIG", tmp_path / "no_default_config.json")


# What every setting is when nothing is passed. A new setting needs four things: the field in SeshatConfig, a check in
# enforce_consistency if it can be invalid, a flag in SeshatCLI, and its default here; the guard tests fail until all four are done.
FOLDER = pathlib.Path(config_module.__file__).parent
EXPECTED_DEFAULTS = {
    "scope": None, "scope_exclude": None, "path_scope": None, "path_exclude": None, "copies_path": None, "mark": False, "text_time": 20.0, "text_memory": 1024, "at_once": 4,
    "output_path": FOLDER / "outputs/mentions.json", "silent": False, "output": "rich", "verbose": 0,
}


@pytest.mark.parametrize("setting, expected", EXPECTED_DEFAULTS.items())
def test_default_value(setting, expected, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert getattr(SeshatConfig(), setting) == expected


def test_every_setting_has_an_expected_default():
    assert set(EXPECTED_DEFAULTS) == {field.name for field in dataclasses.fields(SeshatConfig)}


def test_the_scope_is_cleaned():
    config = SeshatConfig(scope=[" *.Example.COM. "], scope_exclude=["*.Corp.example.com"], path_exclude=["https://Shop.example.com/contact/"])
    assert (config.scope, config.scope_exclude, config.path_exclude) == (["*.example.com"], ["*.corp.example.com"], ["shop.example.com/contact"])


@pytest.mark.parametrize("settings, message", [
    ({"scope": []}, "scope must contain"), ({"scope": ["com"]}, "registrable"), ({"scope_exclude": ["a.example.com"]}, "needs a scope"),
    ({"scope": ["*.example.com"], "scope_exclude": ["example.net"]}, "not inside any scope entry"), ({"path_scope": ["*/x"]}, "needs a scope"),
    ({"mark": 1}, "mark.*true or false"), ({"mark": "yes"}, "mark"),
    ({"text_time": 0}, "text_time.*above 0"), ({"text_time": -1}, "text_time"), ({"text_time": True}, "text_time"), ({"text_time": "20"}, "text_time"), ({"text_time": float("inf")}, "text_time"), ({"text_time": float("nan")}, "text_time"),
    ({"text_memory": 255}, "text_memory.*at least 256"), ({"text_memory": 512.5}, "text_memory"), ({"text_memory": True}, "text_memory"),
    ({"at_once": 0}, "at_once.*at least 1"), ({"at_once": True}, "at_once"), ({"at_once": "4"}, "at_once"),
    ({"output": "fancy"}, "output"), ({"verbose": 3}, "verbose"),
])
def test_a_setting_that_cant_be_right_is_refused(settings, message):
    with pytest.raises(ValueError, match=message):
        SeshatConfig(**settings)


@pytest.mark.parametrize("settings", [{"text_time": 0.1}, {"text_time": 5}, {"text_memory": 256}, {"at_once": 1}, {"output_path": None}, {"mark": True}])
def test_what_is_just_allowed(settings):
    SeshatConfig(**settings)


def test_a_folder_where_a_file_belongs_and_the_other_way_round(tmp_path):
    (tmp_path / "file").write_text("")
    with pytest.raises(ValueError, match="output_path.*is a directory"):
        SeshatConfig(output_path=tmp_path)
    with pytest.raises(ValueError, match="copies_path.*needs to be a folder"):
        SeshatConfig(copies_path=tmp_path / "file")
    SeshatConfig(copies_path=tmp_path)


def test_the_json_replaces_defaults_and_flags_replace_the_json(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"at_once": 7, "text_time": 5}))
    config = SeshatConfig.from_json(path, {"at_once": 2})
    assert (config.at_once, config.text_time) == (2, 5)
    with pytest.raises(FileNotFoundError):
        SeshatConfig.from_json(tmp_path / "nope.json")
    assert SeshatConfig.from_json().at_once == 4
    monkeypatch.setattr(config_module, "SESHAT_CONFIG", path)
    assert SeshatConfig.from_json().at_once == 7
