import dataclasses
import json
import pathlib
import pytest
from Eidolon import EidolonConfig as config_module
from Eidolon.EidolonConfig import BROWSER_SETTINGS, EidolonConfig
from Viracocha import ViracochaConfig as browser_module

SCOPE = ["example.com", "*.example.com"]


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    # the real config files can never change the outcome of a test here
    monkeypatch.setattr(config_module, "EIDOLON_CONFIG", tmp_path / "no_default_config.json")
    monkeypatch.setattr(browser_module, "VIRACOCHA_CONFIG", tmp_path / "no_browser_config.json")


# What every setting is when nothing is passed. A new setting needs four things: the field in EidolonConfig, a check in
# enforce_consistency if it can be invalid, a flag in EidolonCLI, and its default here; the guard tests fail until all four are done.
EXPECTED_DEFAULTS = {
    "scope_exclude": None, "path_scope": None, "path_exclude": None, "silent": False, "output": "rich", "verbose": 0, "width": 1280, "height": 800, "quality": 80,
    "refresh_days": 7, "same_picture": 0.01, "same_look": 0.055, "look_threads": 2,
    "page_time": 30.0, "settle": 1.0, "max_parts": 150, "max_part": 5242880, "outside_parts": True, "copies_path": None, "file_copy_minutes": 180, "as_browser": True, "headers": [], "browser_settings": {},
    "http_rate": None, "outside_rate": 10.0, "pages_at_once": 2, "per_address": 2, "http_timeout": 10.0, "pause": 30.0, "max_pauses": 3, "longest_wait": 600.0, "stall_after": 5,
    "resolvers": ["1.1.1.1", "8.8.8.8"], "dns_timeout": 2.0, "network_check": True,
}
# scope is required; the other two are checked below
NO_PLAIN_DEFAULT = {"scope", "output_path", "model_path"}


@pytest.mark.parametrize("setting, expected", EXPECTED_DEFAULTS.items())
def test_default_value(setting, expected):
    assert getattr(EidolonConfig(scope=SCOPE), setting) == expected


def test_every_setting_has_an_expected_default():
    assert set(EXPECTED_DEFAULTS) | NO_PLAIN_DEFAULT == {field.name for field in dataclasses.fields(EidolonConfig)}


def test_the_default_paths_are_in_eidolon(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config, folder = EidolonConfig(scope=SCOPE), pathlib.Path(config_module.__file__).parent
    assert (config.output_path, config.model_path) == (folder / "outputs/looks.json", folder / "model/dinov2-small.onnx")


def test_no_scope_raises_and_says_what_to_do():
    with pytest.raises(ValueError, match="scope is required.*--scope"):
        EidolonConfig()


def test_the_scope_is_cleaned():
    config = EidolonConfig(scope=[" *.Example.COM. "], scope_exclude=["*.Corp.example.com"])
    assert (config.scope, config.scope_exclude) == (["*.example.com"], ["*.corp.example.com"])


@pytest.mark.parametrize("settings, message", [
    ({"scope_exclude": ["example.net"]}, "not inside any scope entry"), ({"output": "fancy"}, "output"), ({"verbose": 3}, "verbose"),
    ({"width": 199}, "width"), ({"width": 4097}, "at most 4096"), ({"height": 800.5}, "height"), ({"quality": 0}, "quality"), ({"refresh_days": -1}, "refresh_days"), ({"refresh_days": 367}, "at most 366"), ({"look_threads": 0}, "look_threads"), ({"same_picture": 101}, "from 0 to 100"), ({"same_picture": True}, "same_picture"),
    ({"same_look": 1.1}, "from 0 to 1"), ({"same_look": -0.1}, "same_look"), ({"quality": 101}, "quality"),
    ({"page_time": 0}, "page_time"), ({"page_time": float("inf")}, "page_time"), ({"settle": -1}, "settle"), ({"settle": True}, "settle"), ({"settle": 5, "page_time": 5}, "no page would ever be finished"),
    ({"max_parts": 0}, "max_parts"), ({"file_copy_minutes": -1}, "file_copy_minutes"), ({"file_copy_minutes": True}, "file_copy_minutes"), ({"file_copy_minutes": "3"}, "file_copy_minutes"), ({"file_copy_minutes": float("inf")}, "file_copy_minutes"), ({"max_part": 0}, "max_part"), ({"pages_at_once": 0}, "pages_at_once"), ({"pages_at_once": True}, "pages_at_once"), ({"per_address": 0}, "per_address"),
    ({"http_rate": 0}, "http_rate"), ({"outside_rate": 0}, "outside_rate"), ({"outside_rate": None}, "outside_rate"), ({"http_timeout": "10"}, "http_timeout"), ({"pause": 0}, "pause"), ({"max_pauses": -1}, "max_pauses"), ({"stall_after": 0}, "stall_after"), ({"dns_timeout": 0}, "dns_timeout"),
    ({"headers": ["nonsense"]}, "headers"), ({"resolvers": []}, "at least one resolver"),
    ({"browser_settings": {"nose": 1}}, "browser_settings"), ({"browser_settings": 5}, "browser_settings"), ({"browser_settings": {"browser_memory": 1}}, "browser_memory"),
])
def test_a_setting_that_cant_be_right_is_refused(settings, message):
    with pytest.raises(ValueError, match=message):
        EidolonConfig(scope=SCOPE, **settings)


@pytest.mark.parametrize("settings", [{"max_pauses": 0}, {"output_path": None}, {"width": 200, "height": 4096}, {"quality": 1}, {"quality": 100}, {"refresh_days": 0}, {"same_look": 0}, {"same_picture": 0}])
def test_what_is_just_allowed(settings):
    EidolonConfig(scope=SCOPE, **settings)


def test_an_output_path_that_is_a_folder_is_refused(tmp_path):
    with pytest.raises(ValueError, match="is a directory"):
        EidolonConfig(scope=SCOPE, output_path=tmp_path)


def test_the_json_replaces_defaults_and_flags_replace_the_json(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"scope": SCOPE, "settle": 2, "pause": 5}))
    config = EidolonConfig.from_json(path, {"settle": 3})
    assert (config.settle, config.pause, config.http_rate) == (3, 5, None)
    with pytest.raises(FileNotFoundError):
        EidolonConfig.from_json(tmp_path / "nope.json", {"scope": SCOPE})
    monkeypatch.setattr(config_module, "EIDOLON_CONFIG", path)
    assert EidolonConfig.from_json().settle == 2


def test_the_browsers_settings_go_to_viracocha(tmp_path, monkeypatch):
    # in its own file, in ours in either way, and as a flag: the last one wins
    (tmp_path / "browser.json").write_text('{"browser": "/opt/a", "browser_memory": 500}')
    monkeypatch.setattr(browser_module, "VIRACOCHA_CONFIG", tmp_path / "browser.json")
    (tmp_path / "ours.json").write_text(json.dumps({"scope": SCOPE, "browser_settings": {"browser_memory": 600}}))
    config = EidolonConfig.from_json(tmp_path / "ours.json").browser_config()
    assert (config.browser, config.browser_memory) == ("/opt/a", 600)
    assert EidolonConfig.from_json(tmp_path / "ours.json", {"browser_memory": 700}).browser_config().browser_memory == 700
    assert BROWSER_SETTINGS == {"browser", "browser_memory"}


def test_the_copies_need_a_folder(tmp_path):
    (tmp_path / "file").write_text("")
    with pytest.raises(ValueError, match="copies_path.*needs to be a folder"):
        EidolonConfig(scope=SCOPE, copies_path=tmp_path / "file")
    EidolonConfig(scope=SCOPE, file_copy_minutes=0)


def test_a_pause_is_never_longer_than_is_waited_for():
    with pytest.raises(ValueError, match="longest_wait"):
        EidolonConfig(scope=["*.example.com"], pause=31, longest_wait=30)
    assert EidolonConfig(scope=["*.example.com"], pause=30, longest_wait=30).longest_wait == 30
