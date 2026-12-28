import dataclasses
import json
import pathlib
import pytest
from Heimdall import HeimdallConfig as config_module
from Heimdall.HeimdallConfig import HeimdallConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    # the real heimdall_config.json can never change the outcome of a test here
    monkeypatch.setattr(config_module, "HEIMDALL_CONFIG", tmp_path / "no_default_config.json")


# --- defaults ---

# What every setting is when nothing is passed, as documented in HeimdallConfig. If you change a default on purpose,
# change it here too. A new setting needs four things: the field in HeimdallConfig, a check in enforce_consistency
# if it can be invalid, a flag in HeimdallCLI, and its default here; the guard tests fail until all four are done.
EXPECTED_DEFAULTS = {
    "rules_max_age_days": 30, "default_http_rate": 10, "default_dns_rate": 200, "max_rest_hours": 24,
}

NO_PLAIN_DEFAULT = {"targets_path"}    # a path inside the repo, checked below


@pytest.mark.parametrize("setting, expected", EXPECTED_DEFAULTS.items())
def test_default_value(setting, expected):
    assert getattr(HeimdallConfig(), setting) == expected


def test_every_setting_has_an_expected_default():
    # fails when a setting is added to HeimdallConfig without adding its default to the table above
    assert set(EXPECTED_DEFAULTS) | NO_PLAIN_DEFAULT == {field.name for field in dataclasses.fields(HeimdallConfig)}


def test_the_default_targets_folder_is_the_repos_targets_whatever_the_current_folder(tmp_path, monkeypatch):
    before = HeimdallConfig().targets_path
    monkeypatch.chdir(tmp_path)
    path = pathlib.Path(HeimdallConfig().targets_path)
    assert path == pathlib.Path(before) and path.is_absolute()
    assert path.name == "targets" and (path.parent / "pyproject.toml").is_file()


# --- checks ---

@pytest.mark.parametrize("days", [0, -1, 1.5, "30", True])
def test_rules_max_age_days_must_be_a_whole_number_from_1(days):
    with pytest.raises(ValueError, match="rules_max_age_days"):
        HeimdallConfig(rules_max_age_days=days)


def test_targets_path_cant_be_a_file(tmp_path):
    path = tmp_path / "file.txt"
    path.write_text("")
    with pytest.raises(ValueError, match="is a file"):
        HeimdallConfig(targets_path=path)


def test_a_targets_folder_that_doesnt_exist_yet_is_fine(tmp_path):
    # `heimdall new` creates it
    assert HeimdallConfig(targets_path=tmp_path / "not-yet").targets_path == tmp_path / "not-yet"


# --- the config file ---

def test_the_json_file_overrides_the_defaults_and_the_flags_override_both(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"rules_max_age_days": 10, "targets_path": str(tmp_path)}))
    config = HeimdallConfig.from_json(path, override={"rules_max_age_days": 5})
    assert (config.rules_max_age_days, config.targets_path) == (5, str(tmp_path))


def test_a_missing_default_json_means_the_defaults(tmp_path):
    assert HeimdallConfig.from_json().rules_max_age_days == 30


def test_a_missing_chosen_json_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        HeimdallConfig.from_json(tmp_path / "missing.json")


@pytest.mark.parametrize("name", ["default_http_rate", "default_dns_rate", "max_rest_hours"])
@pytest.mark.parametrize("rate", [0, -1, "10", True, float("inf"), float("nan")])
def test_a_rate_and_the_longest_rest_are_numbers_above_0(name, rate):
    with pytest.raises(ValueError, match=name):
        HeimdallConfig(**{name: rate})


def test_the_default_rates_per_kind():
    assert HeimdallConfig(default_http_rate=2, default_dns_rate=3.5).default_rates == {"http": 2.0, "dns": 3.5}
