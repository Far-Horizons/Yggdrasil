import dataclasses
import json
import pathlib
import pytest
from Kuebiko import KuebikoConfig as config_module
from Kuebiko.KuebikoConfig import HIDDEN_KINDS, KuebikoConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    # the real kuebiko_config.json can never change the outcome of a test here
    monkeypatch.setattr(config_module, "KUEBIKO_CONFIG", tmp_path / "no_default_config.json")


# What every setting is when nothing is passed. A new setting needs four things: the field in KuebikoConfig, a check in
# enforce_consistency if it can be invalid, a flag in KuebikoCLI, and its default here; the guard tests fail until all four are done.
FOLDER = pathlib.Path(config_module.__file__).parent
EXPECTED_DEFAULTS = {
    "scope": None, "scope_exclude": None, "path_scope": None, "path_exclude": None, "copies_path": None, "lists_path": FOLDER / "lists", "own_list": FOLDER / "own_signatures.json", "max_age_days": 30, "min_certainty": 50,
    "hidden_kinds": HIDDEN_KINDS, "output_path": FOLDER / "outputs/technologies.json", "silent": False, "output": "rich", "verbose": 0,
}


@pytest.mark.parametrize("setting, expected", EXPECTED_DEFAULTS.items())
def test_default_value(setting, expected, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert getattr(KuebikoConfig(), setting) == expected


def test_every_setting_has_an_expected_default():
    assert set(EXPECTED_DEFAULTS) == {field.name for field in dataclasses.fields(KuebikoConfig)}


def test_what_matters_for_security_isnt_hidden():
    assert not {"CMS", "Web servers", "Programming languages", "WordPress plugins", "JavaScript libraries", "CI", "Databases", "Remote access", "Security", "Web frameworks"} & set(HIDDEN_KINDS)
    assert {"Analytics", "Advertising"} <= set(HIDDEN_KINDS) and len(HIDDEN_KINDS) == len(set(HIDDEN_KINDS))


def test_one_configs_list_of_kinds_isnt_anothers():
    KuebikoConfig().hidden_kinds.append("CMS")
    assert "CMS" not in KuebikoConfig().hidden_kinds and "CMS" not in HIDDEN_KINDS


def test_the_scope_is_cleaned():
    config = KuebikoConfig(scope=[" *.Example.COM. "], scope_exclude=["*.Corp.example.com"])
    assert (config.scope, config.scope_exclude) == (["*.example.com"], ["*.corp.example.com"])


@pytest.mark.parametrize("settings, message", [
    ({"scope": []}, "scope must contain"), ({"scope": ["com"]}, "registrable"), ({"scope_exclude": ["a.example.com"]}, "needs a scope"),
    ({"scope": ["*.example.com"], "scope_exclude": ["example.net"]}, "not inside any scope entry"),
    ({"max_age_days": 0}, "max_age_days.*at least 1"), ({"max_age_days": True}, "max_age_days"), ({"max_age_days": 1.5}, "max_age_days"),
    ({"min_certainty": 0}, "min_certainty.*from 1 to 100"), ({"min_certainty": 101}, "min_certainty"), ({"min_certainty": "50"}, "min_certainty"),
    ({"hidden_kinds": "Analytics"}, "hidden_kinds"), ({"hidden_kinds": [1]}, "hidden_kinds"),
    ({"output": "fancy"}, "output"), ({"verbose": 3}, "verbose"),
])
def test_a_setting_that_cant_be_right_is_refused(settings, message):
    with pytest.raises(ValueError, match=message):
        KuebikoConfig(**settings)


@pytest.mark.parametrize("settings", [{"max_age_days": 1}, {"min_certainty": 1}, {"min_certainty": 100}, {"hidden_kinds": []}, {"output_path": None}])
def test_what_is_just_allowed(settings):
    KuebikoConfig(**settings)


def test_a_folder_where_a_file_belongs_and_the_other_way_round(tmp_path):
    (tmp_path / "file").write_text("")
    for setting in ("own_list", "output_path"):
        with pytest.raises(ValueError, match=f"{setting}.*is a directory"):
            KuebikoConfig(**{setting: tmp_path})
    with pytest.raises(ValueError, match="lists_path.*is a file"):
        KuebikoConfig(lists_path=tmp_path / "file")
    KuebikoConfig(lists_path=tmp_path / "not there yet")
    with pytest.raises(ValueError, match="copies_path.*needs to be a folder"):
        KuebikoConfig(copies_path=tmp_path / "file")
    KuebikoConfig(copies_path=tmp_path)


def test_the_json_replaces_defaults_and_flags_replace_the_json(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"min_certainty": 70, "max_age_days": 5}))
    config = KuebikoConfig.from_json(path, {"min_certainty": 20})
    assert (config.min_certainty, config.max_age_days) == (20, 5)
    with pytest.raises(FileNotFoundError):
        KuebikoConfig.from_json(tmp_path / "nope.json")
    assert KuebikoConfig.from_json().min_certainty == 50
    monkeypatch.setattr(config_module, "KUEBIKO_CONFIG", path)
    assert KuebikoConfig.from_json().min_certainty == 70
