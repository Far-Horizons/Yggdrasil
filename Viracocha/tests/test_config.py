import dataclasses
import json
import pytest
from Viracocha import ViracochaConfig as config_module
from Viracocha.ViracochaConfig import ViracochaConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    # the real viracocha_config.json can never change the outcome of a test here
    monkeypatch.setattr(config_module, "VIRACOCHA_CONFIG", tmp_path / "no_default_config.json")


# What every setting is when nothing is passed. Its flags are with the modules that use it (EidolonCLI): a guard test there holds that
EXPECTED_DEFAULTS = {"browser": "/usr/bin/google-chrome", "browser_memory": 3072}


@pytest.mark.parametrize("setting, expected", EXPECTED_DEFAULTS.items())
def test_default_value(setting, expected):
    assert getattr(ViracochaConfig(), setting) == expected


def test_every_setting_has_an_expected_default():
    assert set(EXPECTED_DEFAULTS) == {field.name for field in dataclasses.fields(ViracochaConfig)}


@pytest.mark.parametrize("settings, message", [({"browser": ""}, "browser"), ({"browser": 3}, "browser"), ({"browser_memory": 255}, "at least 256"), ({"browser_memory": 1024.5}, "browser_memory"), ({"browser_memory": True}, "browser_memory")])
def test_a_setting_that_cant_be_right_is_refused(settings, message):
    with pytest.raises(ValueError, match=message):
        ViracochaConfig(**settings)


def test_the_file_and_what_a_module_was_told(tmp_path, monkeypatch):
    path = tmp_path / "mine.json"
    path.write_text(json.dumps({"browser_memory": 512, "browser": "/opt/a"}))
    monkeypatch.setattr(config_module, "VIRACOCHA_CONFIG", path)
    config = ViracochaConfig.from_json(override={"browser_memory": 256})
    assert (config.browser, config.browser_memory) == ("/opt/a", 256)
