import dataclasses
import json
import pathlib
import pytest
from Muninn import MuninnConfig as config_module
from Muninn.MuninnConfig import BROWSER, MuninnConfig

SCOPE = ["example.com", "*.example.com"]


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    # the real muninn_config.json can never change the outcome of a test here
    monkeypatch.setattr(config_module, "MUNINN_CONFIG", tmp_path / "no_default_config.json")


# What every setting is when nothing is passed. A new setting needs four things: the field in MuninnConfig, a check in
# enforce_consistency if it can be invalid, a flag in MuninnCLI, and its default here; the guard tests fail until all four are done.
EXPECTED_DEFAULTS = {
    "scope_exclude": None, "silent": False, "output": "rich", "verbose": 0,
    "ports": [80, 443], "redirects": 5, "favicon": True, "max_body": 524288, "keep_pages": True, "browser_retry": True, "headers": [],
    "http_rate": 10.0, "http_concurrency": 50, "per_address": 2, "http_timeout": 10.0, "pause": 30.0, "max_pauses": 3, "stall_after": 20,
    "resolvers": ["1.1.1.1", "8.8.8.8"], "dns_timeout": 2.0, "network_check": True,
}
# scope is required; the other two are checked below
NO_PLAIN_DEFAULT = {"scope", "output_path", "browser_agent"}


@pytest.mark.parametrize("setting, expected", EXPECTED_DEFAULTS.items())
def test_default_value(setting, expected):
    assert getattr(MuninnConfig(scope=SCOPE), setting) == expected


def test_every_setting_has_an_expected_default():
    assert set(EXPECTED_DEFAULTS) | NO_PLAIN_DEFAULT == {field.name for field in dataclasses.fields(MuninnConfig)}


def test_the_default_path_is_in_muninn_and_the_browser_is_a_real_ones_text(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = MuninnConfig(scope=SCOPE)
    assert config.output_path == pathlib.Path(config_module.__file__).parent / "outputs/web.json"
    assert config.browser_agent == BROWSER and BROWSER.startswith("Mozilla/5.0 (") and "Yggdrasil" not in BROWSER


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
    ({"headers": ["nonsense"]}, "headers"), ({"browser_agent": "a\nb"}, "browser_agent"), ({"browser_agent": ""}, "browser_agent"),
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


@pytest.mark.parametrize("settings, tries", [({}, True), ({"browser_retry": False}, False), ({"headers": ["X-Bug-Bounty: me"]}, True), ({"headers": ["X-A: 1", "user-AGENT: research"]}, False)])
def test_a_user_agent_that_was_asked_for_is_never_replaced(settings, tries):
    # decision HP7: a program that wants to recognise its researchers has to be able to
    assert MuninnConfig(scope=SCOPE, **settings).tries_as_browser is tries


def test_the_json_replaces_defaults_and_flags_replace_the_json(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"scope": SCOPE, "redirects": 7, "pause": 5}))
    config = MuninnConfig.from_json(path, {"redirects": 2})
    assert (config.redirects, config.pause, config.http_rate) == (2, 5, 10.0)
    with pytest.raises(FileNotFoundError):
        MuninnConfig.from_json(tmp_path / "nope.json", {"scope": SCOPE})
    assert MuninnConfig.from_json(override={"scope": SCOPE}).redirects == 5
    monkeypatch.setattr(config_module, "MUNINN_CONFIG", path)
    assert MuninnConfig.from_json().redirects == 7
