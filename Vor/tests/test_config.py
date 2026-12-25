import dataclasses
import json
import pathlib
import pytest
from Vor import VorConfig as config_module
from Vor.VorConfig import SOURCES, VorConfig

SCOPE = ["example.com", "*.example.com"]


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    # the real vor_config.json can never change the outcome of a test here
    monkeypatch.setattr(config_module, "VOR_CONFIG", tmp_path / "no_default_config.json")


# What every setting is when nothing is passed. A new setting needs four things: the field in VorConfig, a check in
# enforce_consistency if it can be invalid, a flag in VorCLI, and its default here; the guard tests fail until all four are done.
EXPECTED_DEFAULTS = {
    "scope_exclude": None,
    "silent": False,
    "output": "rich",
    "verbose": 0,
    "sources": ["certspotter", "hexawatch", "thc", "chaos", "virustotal", "otx"],
    "source_rate": 0.5,
    "max_pages": 50,
    "tries": 3,
    "http_timeout": 30.0,
    "resolvers": ["1.1.1.1", "8.8.8.8"],
    "dns_timeout": 2.0,
    "network_check": True,
}
# scope has no usable default (it's required); the paths are checked separately below
NO_PLAIN_DEFAULT = {"scope", "output_path", "names_path", "keys_path"}


@pytest.mark.parametrize("setting, expected", EXPECTED_DEFAULTS.items())
def test_default_value(setting, expected):
    assert getattr(VorConfig(scope=SCOPE), setting) == expected


def test_every_setting_has_an_expected_default():
    assert set(EXPECTED_DEFAULTS) | NO_PLAIN_DEFAULT == {field.name for field in dataclasses.fields(VorConfig)}


def test_default_paths_are_in_vor_and_dont_depend_on_the_current_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = VorConfig(scope=SCOPE)
    own = pathlib.Path(config_module.__file__).parent
    assert (config.output_path, config.names_path, config.keys_path) == (own / "outputs/collected.json", own / "outputs/names.txt", own / "keys.toml")


def test_two_configs_dont_share_their_lists():
    VorConfig(scope=SCOPE).sources.clear()
    assert VorConfig(scope=SCOPE).sources == list(SOURCES)


def test_no_scope_raises_and_says_what_to_do():
    with pytest.raises(ValueError, match="scope is required.*--scope"):
        VorConfig()


def test_scope_entries_are_cleaned():
    config = VorConfig(scope=[" *.Example.COM. "], scope_exclude=["*.Corp.example.com"])
    assert (config.scope, config.scope_exclude) == (["*.example.com"], ["*.corp.example.com"])


def test_an_exclusion_outside_the_scope_is_refused():
    with pytest.raises(ValueError, match="not inside any scope entry"):
        VorConfig(scope=SCOPE, scope_exclude=["example.net"])


def test_sources_are_kept_once_in_the_fixed_order():
    assert VorConfig(scope=SCOPE, sources=["thc", "certspotter", "thc"]).sources == ["certspotter", "thc"]


@pytest.mark.parametrize("settings, message", [
    ({"sources": []}, "at least one of certspotter"), ({"sources": "thc"}, "needs to be a list"), ({"sources": ["crtsh"]}, "crtsh.*doesn't know"),
    ({"source_rate": 0}, "source_rate"), ({"source_rate": True}, "source_rate"), ({"source_rate": "1"}, "source_rate"), ({"source_rate": float("inf")}, "source_rate"),
    ({"source_rate": float("nan")}, "source_rate"), ({"http_timeout": -1}, "http_timeout"), ({"dns_timeout": 0}, "dns_timeout"),
    ({"max_pages": 0}, "max_pages"), ({"max_pages": 1.5}, "max_pages"), ({"tries": 0}, "tries"), ({"tries": True}, "tries"),
    ({"resolvers": []}, "at least one resolver"), ({"resolvers": "1.1.1.1"}, "needs to be a list"), ({"resolvers": ["dns.example.com"]}, "isn't an IP address"),
    ({"output": "fancy"}, "output"), ({"verbose": 3}, "verbose"),
])
def test_a_setting_that_cant_be_right_is_refused(settings, message):
    with pytest.raises(ValueError, match=message):
        VorConfig(scope=SCOPE, **settings)


@pytest.mark.parametrize("setting", ["output_path", "names_path", "keys_path"])
def test_a_path_that_is_a_folder_is_refused(setting, tmp_path):
    with pytest.raises(ValueError, match=f"{setting}.*is a directory"):
        VorConfig(scope=SCOPE, **{setting: tmp_path})


def test_both_files_can_be_turned_off():
    config = VorConfig(scope=SCOPE, output_path=None, names_path=None)
    assert (config.output_path, config.names_path) == (None, None)


def test_the_json_replaces_defaults_and_flags_replace_the_json(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"scope": SCOPE, "tries": 5, "max_pages": 7}))
    config = VorConfig.from_json(path, {"tries": 2})
    assert (config.tries, config.max_pages, config.source_rate) == (2, 7, 0.5)


def test_a_missing_config_file_only_matters_when_it_was_asked_for(tmp_path):
    assert VorConfig.from_json(override={"scope": SCOPE}).tries == 3
    with pytest.raises(FileNotFoundError):
        VorConfig.from_json(tmp_path / "nope.json", {"scope": SCOPE})


def test_the_default_config_file_is_used(tmp_path, monkeypatch):
    path = tmp_path / "vor_config.json"
    path.write_text(json.dumps({"tries": 4}))
    monkeypatch.setattr(config_module, "VOR_CONFIG", path)
    assert VorConfig.from_json(override={"scope": SCOPE}).tries == 4
