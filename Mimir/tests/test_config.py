import dataclasses
import json
import pathlib
import pytest
from Mimir import MimirConfig as config_module
from Mimir.MimirConfig import MimirConfig


@pytest.fixture(autouse=True)
def no_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "MIMIR_CONFIG", tmp_path / "no_default_config.json")


# What every setting is when nothing is passed. A new setting needs four things: the field in MimirConfig, a check in
# enforce_consistency if it can be invalid, a flag in MimirCLI, and its default here; the guard tests fail until all four are done.
EXPECTED_DEFAULTS = {}
NO_PLAIN_DEFAULT = {"db_path"}      # a path inside the repo, checked below


def test_every_setting_has_an_expected_default():
    assert set(EXPECTED_DEFAULTS) | NO_PLAIN_DEFAULT == {field.name for field in dataclasses.fields(MimirConfig)}


def test_the_default_database_is_in_the_repos_targets_folder_whatever_the_current_folder(tmp_path, monkeypatch):
    before = MimirConfig().db_path
    monkeypatch.chdir(tmp_path)
    path = pathlib.Path(MimirConfig().db_path)
    assert path == pathlib.Path(before) and path.is_absolute()
    assert (path.name, path.parent.name) == ("yggdrasil.db", "targets") and (path.parent.parent / "pyproject.toml").is_file()


def test_db_path_cant_be_a_folder(tmp_path):
    with pytest.raises(ValueError, match="is a directory"):
        MimirConfig(db_path=tmp_path)


def test_the_json_file_overrides_the_default_and_the_flags_override_both(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"db_path": str(tmp_path / "a.db")}))
    assert MimirConfig.from_json(path).db_path == str(tmp_path / "a.db")
    assert MimirConfig.from_json(path, override={"db_path": str(tmp_path / "b.db")}).db_path == str(tmp_path / "b.db")
