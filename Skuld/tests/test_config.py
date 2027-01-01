import dataclasses
import json
import pathlib
import pytest
from Charon.CharonConfig import CharonConfig
from Eidolon.EidolonConfig import EidolonConfig
from Muninn.MuninnConfig import MuninnConfig
from Skuld import SkuldCLI
from Skuld import SkuldConfig as config_module
from Skuld.SkuldConfig import SkuldConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "SKULD_CONFIG", tmp_path / "no_default_config.json")


# What every setting is when nothing is passed. A new setting needs four things: the field in SkuldConfig, a check in
# enforce_consistency if it can be invalid, a flag in SkuldCLI, and its default here; the guard tests fail until all four are done.
EXPECTED_DEFAULTS = {
    "retry_minutes": 60,
    "stall_minutes": 15,
    "network_check": True,
    "network_minutes": 5,
    "network_resolvers": ["1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4"],
    "notifications": True,
    "resolvers_days": 7,
    "signatures_update": False,
    "signatures_days": 7,
    "output": "rich",
    "verbose": 0,
}
NO_PLAIN_DEFAULT = {"db_path", "resolvers_path"}      # paths inside the repo, checked below


def test_every_setting_has_an_expected_default():
    assert set(EXPECTED_DEFAULTS) | NO_PLAIN_DEFAULT == {field.name for field in dataclasses.fields(SkuldConfig)}
    assert {name: getattr(SkuldConfig(), name) for name in EXPECTED_DEFAULTS} == EXPECTED_DEFAULTS


def test_every_setting_has_a_flag():
    args = vars(SkuldCLI.parse_args(["status"]))
    assert set(args) - set(SkuldCLI.NOT_SETTINGS) == {field.name for field in dataclasses.fields(SkuldConfig)}
    assert all(args[field.name] is None for field in dataclasses.fields(SkuldConfig))


def test_the_flags_reach_the_config(tmp_path):
    args = SkuldCLI.parse_args(["--db-path", str(tmp_path / "s.db"), "--retry-minutes", "30", "--stall-minutes", "20", "--no-network-check", "--network-minutes", "2", "--network-resolvers", "192.0.2.1", "192.0.2.2",
                                "--no-notifications", "--resolvers-path", "r.txt", "--resolvers-days", "1", "--signatures-update", "--signatures-days", "3", "--output", "plain", "-vv", "status"])
    assert dataclasses.asdict(SkuldCLI.build_config(args)) == {
        "db_path": str(tmp_path / "s.db"), "retry_minutes": 30, "stall_minutes": 20, "network_check": False, "network_minutes": 2, "network_resolvers": ["192.0.2.1", "192.0.2.2"], "notifications": False,
        "resolvers_path": "r.txt", "resolvers_days": 1, "signatures_update": True, "signatures_days": 3, "output": "plain", "verbose": 2}


@pytest.mark.parametrize("setting, name", [("db_path", "skuld.db"), ("resolvers_path", "resolvers.txt")])
def test_the_default_files_are_in_the_repos_targets_folder(tmp_path, monkeypatch, setting, name):
    monkeypatch.chdir(tmp_path)
    path = pathlib.Path(getattr(SkuldConfig(), setting))
    assert path.is_absolute() and (path.name, path.parent.name) == (name, "targets") and (path.parent.parent / "pyproject.toml").is_file()


@pytest.mark.parametrize("settings, message", [
    ({"retry_minutes": 0}, "retry_minutes"), ({"stall_minutes": 0}, "stall_minutes"), ({"retry_minutes": True}, "retry_minutes"), ({"network_minutes": 1.5}, "network_minutes"),
    ({"network_check": "no"}, "network_check"), ({"notifications": 1}, "notifications"), ({"resolvers_days": 0}, "resolvers_days"), ({"network_resolvers": []}, "at least one"), ({"network_resolvers": ["dns.example.com"]}, "isn't an IP address"), ({"signatures_days": 0}, "signatures_days"), ({"signatures_update": "yes"}, "signatures_update"), ({"output": "events"}, "output"), ({"output": 1}, "output"), ({"verbose": 3}, "verbose"),
])
def test_wrong_settings_are_refused(settings, message):
    with pytest.raises(ValueError, match=message):
        SkuldConfig(**settings)


@pytest.mark.parametrize("setting", ["db_path", "resolvers_path"])
def test_a_file_cant_be_a_folder(tmp_path, setting):
    with pytest.raises(ValueError, match="is a directory"):
        SkuldConfig(**{setting: tmp_path})


def test_the_json_file_overrides_the_default_and_the_flags_override_both(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"retry_minutes": 10, "network_minutes": 10}))
    config = SkuldConfig.from_json(path, override={"network_minutes": 20})
    assert (config.retry_minutes, config.network_minutes) == (10, 20)


@pytest.mark.parametrize("module", [CharonConfig, MuninnConfig, EidolonConfig])
def test_a_step_that_waits_for_a_server_isnt_taken_for_one_that_hangs(module):
    # with nothing else left to do it gets no further for that long, and Skuld would stop it right before the server may be asked again
    assert SkuldConfig().stall_minutes * 60 > module.longest_wait
