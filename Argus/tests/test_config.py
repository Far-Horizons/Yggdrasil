import dataclasses
import json
import pathlib
import pytest
from Argus import ArgusConfig as config_module
from Argus.ArgusConfig import ArgusConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "ARGUS_CONFIG", tmp_path / "no_default_config.json")


# What every setting is when nothing is passed. A new setting needs four things: the field in ArgusConfig, a check in
# enforce_consistency if it can be invalid, a flag in ArgusCLI, and its default here; the guard tests fail until all four are done.
EXPECTED_DEFAULTS = {"confirm_runs": 2, "network_v4": 24, "network_v6": 48, "silent": False, "output": "rich", "verbose": 0}
NO_PLAIN_DEFAULT = {"output_path"}      # a path next to the code, checked below


def test_every_setting_has_an_expected_default():
    assert set(EXPECTED_DEFAULTS) | NO_PLAIN_DEFAULT == {field.name for field in dataclasses.fields(ArgusConfig)}
    assert {name: getattr(ArgusConfig(), name) for name in EXPECTED_DEFAULTS} == EXPECTED_DEFAULTS


def test_the_default_output_is_next_to_the_code(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = pathlib.Path(ArgusConfig().output_path)
    assert path.is_absolute() and path.parts[-3:] == ("Argus", "outputs", "changes.json")


@pytest.mark.parametrize("settings, message", [
    ({"confirm_runs": 0}, "confirm_runs"), ({"confirm_runs": True}, "confirm_runs"), ({"confirm_runs": 1.5}, "confirm_runs"),
    ({"network_v4": 0}, "network_v4 .* from 1 to 32"), ({"network_v4": 33}, "network_v4"), ({"network_v6": 129}, "network_v6 .* from 1 to 128"), ({"network_v6": "48"}, "network_v6"),
    ({"output": "loud"}, "output"), ({"verbose": 3}, "verbose"), ({"output_path": pathlib.Path(__file__).parent}, "is a directory"),
])
def test_wrong_settings_are_refused(settings, message):
    with pytest.raises(ValueError, match=message):
        ArgusConfig(**settings)


def test_the_limits_themselves_are_fine():
    assert ArgusConfig(confirm_runs=1, network_v4=32, network_v6=128, output_path=None).network_v4 == 32


def test_the_json_file_overrides_the_default_and_the_flags_override_both(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"confirm_runs": 3, "network_v4": 16}))
    config = ArgusConfig.from_json(path, override={"network_v4": 20})
    assert (config.confirm_runs, config.network_v4) == (3, 20) and ArgusConfig.from_json().confirm_runs == 2
    with pytest.raises(FileNotFoundError):
        ArgusConfig.from_json(tmp_path / "missing.json")
