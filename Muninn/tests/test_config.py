import dataclasses
import json
import pathlib
import pytest
from Muninn import MuninnConfig as config_module
from Muninn.MuninnConfig import MuninnConfig

SCOPE = ["example.com", "*.example.com"]


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    # the real muninn_config.json can never change the outcome of a test here
    monkeypatch.setattr(config_module, "MUNINN_CONFIG", tmp_path / "no_default_config.json")


# What every setting is when nothing is passed. A new setting needs four things: the field in MuninnConfig, a check in
# enforce_consistency if it can be invalid, a flag in MuninnCLI, and its default here; the guard tests fail until all four are done.
EXPECTED_DEFAULTS = {
    "scope_exclude": None, "path_scope": None, "path_exclude": None, "silent": False, "output": "rich", "verbose": 0, "copies_path": None,
    "ports": [80, 443], "redirects": 5, "favicon": True, "max_body": 524288, "copy_minutes": 10, "keep_pages": True, "as_browser": True, "headers": [],
    "http_rate": None, "http_concurrency": 50, "per_address": 2, "http_timeout": 10.0, "pause": 30.0, "max_pauses": 3, "longest_wait": 600.0, "stall_after": 20,
    "resolvers": ["1.1.1.1", "8.8.8.8"], "dns_timeout": 2.0, "network_check": True,
}
# scope is required; the other one is checked below
NO_PLAIN_DEFAULT = {"scope", "output_path"}


@pytest.mark.parametrize("setting, expected", EXPECTED_DEFAULTS.items())
def test_default_value(setting, expected):
    assert getattr(MuninnConfig(scope=SCOPE), setting) == expected


def test_every_setting_has_an_expected_default():
    assert set(EXPECTED_DEFAULTS) | NO_PLAIN_DEFAULT == {field.name for field in dataclasses.fields(MuninnConfig)}


def test_the_default_path_is_in_muninn(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = MuninnConfig(scope=SCOPE)
    assert config.output_path == pathlib.Path(config_module.__file__).parent / "outputs/web.json"


def test_no_scope_raises_and_says_what_to_do():
    with pytest.raises(ValueError, match="scope is required.*--scope"):
        MuninnConfig()


def test_scope_and_ports_are_cleaned():
    config = MuninnConfig(scope=[" *.Example.COM. "], scope_exclude=["*.Corp.example.com"], ports=[8443, 80, 8443])
    assert (config.scope, config.scope_exclude, config.ports) == (["*.example.com"], ["*.corp.example.com"], [80, 8443])


@pytest.mark.parametrize("settings, message", [
    ({"scope_exclude": ["example.net"]}, "not inside any scope entry"),
    ({"ports": []}, "ports"), ({"ports": 80}, "ports"), ({"ports": [0]}, "ports"), ({"ports": [65536]}, "ports"), ({"ports": ["80"]}, "ports"), ({"ports": [True]}, "ports"),
    ({"http_rate": 0}, "http_rate"), ({"http_rate": True}, "http_rate"), ({"http_timeout": float("inf")}, "http_timeout"), ({"pause": -1}, "pause"), ({"dns_timeout": "2"}, "dns_timeout"),
    ({"redirects": -1}, "redirects"), ({"redirects": 1.5}, "redirects"), ({"max_body": 0}, "max_body"), ({"http_concurrency": 0}, "http_concurrency"), ({"per_address": 0}, "per_address"),
    ({"max_pauses": -1}, "max_pauses"), ({"stall_after": 0}, "stall_after"), ({"stall_after": True}, "stall_after"),
    ({"copy_minutes": -1}, "copy_minutes"), ({"copy_minutes": True}, "copy_minutes"), ({"copy_minutes": "10"}, "copy_minutes"), ({"copy_minutes": float("inf")}, "copy_minutes"),
    ({"headers": ["nonsense"]}, "headers"),
    ({"resolvers": []}, "at least one resolver"), ({"resolvers": "1.1.1.1"}, "needs to be a list"), ({"resolvers": ["dns.example.com"]}, "isn't an IP address"),
    ({"output": "fancy"}, "output"), ({"verbose": 3}, "verbose"),
])
def test_a_setting_that_cant_be_right_is_refused(settings, message):
    with pytest.raises(ValueError, match=message):
        MuninnConfig(scope=SCOPE, **settings)


@pytest.mark.parametrize("settings", [{"redirects": 0}, {"max_pauses": 0}, {"output_path": None}, {"ports": [1, 65535]}])
def test_what_is_just_allowed(settings):
    MuninnConfig(scope=SCOPE, **settings)


def test_an_output_path_that_is_a_folder_is_refused(tmp_path):
    with pytest.raises(ValueError, match="is a directory"):
        MuninnConfig(scope=SCOPE, output_path=tmp_path)


def test_the_json_replaces_defaults_and_flags_replace_the_json(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"scope": SCOPE, "redirects": 7, "pause": 5}))
    config = MuninnConfig.from_json(path, {"redirects": 2})
    assert (config.redirects, config.pause, config.http_rate) == (2, 5, None)
    with pytest.raises(FileNotFoundError):
        MuninnConfig.from_json(tmp_path / "nope.json", {"scope": SCOPE})
    assert MuninnConfig.from_json(override={"scope": SCOPE}).redirects == 5
    monkeypatch.setattr(config_module, "MUNINN_CONFIG", path)
    assert MuninnConfig.from_json().redirects == 7


def test_the_copies_need_a_folder(tmp_path):
    (tmp_path / "file").write_text("")
    with pytest.raises(ValueError, match="copies_path.*needs to be a folder"):
        MuninnConfig(scope=SCOPE, copies_path=tmp_path / "file")


def test_a_pause_is_never_longer_than_is_waited_for():
    with pytest.raises(ValueError, match="longest_wait"):
        MuninnConfig(scope=["*.example.com"], pause=31, longest_wait=30)
    assert MuninnConfig(scope=["*.example.com"], pause=30, longest_wait=30).longest_wait == 30
