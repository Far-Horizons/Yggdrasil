import pathlib
import types
import pytest
from Fulla.FullaPlace import check_copies_path, folder_for, list_path


def test_the_folder_that_was_asked_for_wins_then_the_targets_then_the_one_next_to_the_output():
    assert folder_for("/mine", "/targets/acme", "/out/web.json") == pathlib.Path("/mine")
    assert folder_for(None, "/targets/acme", "/out/web.json") == pathlib.Path("/targets/acme/copies")
    assert folder_for(None, None, "/out/web.json") == pathlib.Path("/out/web.copies")
    assert folder_for(None, None, None) is None


def test_the_list_is_next_to_the_output():
    assert list_path("/out/web.json") == pathlib.Path("/out/web.copies.jsonl.gz") and list_path(None) is None


def test_the_setting_needs_to_be_a_folder(tmp_path):
    (tmp_path / "file").write_text("")
    for path in (None, tmp_path, str(tmp_path / "not there yet")):
        check_copies_path(types.SimpleNamespace(copies_path=path))
    for path in (tmp_path / "file", "", 5, True):
        with pytest.raises(ValueError, match="copies_path"):
            check_copies_path(types.SimpleNamespace(copies_path=path))
