import json
import pytest
from common.files import whole_file, write_json


def test_a_file_is_only_there_when_it_is_whole(tmp_path):
    path = tmp_path / "new" / "deeper" / "a.txt"
    with whole_file(path) as file:
        file.write("one")
        assert not path.exists()
    assert path.read_text() == "one" and [one.name for one in path.parent.iterdir()] == ["a.txt"]


@pytest.mark.parametrize("error", [RuntimeError("no space left"), KeyboardInterrupt()])
def test_what_goes_wrong_leaves_the_old_file_and_nothing_else(tmp_path, error):
    (tmp_path / "a.txt").write_text("old")
    with pytest.raises(type(error)):
        with whole_file(str(tmp_path / "a.txt")) as file:
            file.write("half")
            raise error
    assert (tmp_path / "a.txt").read_text() == "old" and len(list(tmp_path.iterdir())) == 1


def test_writing_json(tmp_path):
    write_json(tmp_path / "a.json", {"b": ["é", "\ud800"]})
    assert (tmp_path / "a.json").read_text(encoding="utf-8") == '{\n  "b": [\n    "é",\n    "?"\n  ]\n}\n'
    write_json(tmp_path / "a.json", {"b": "é"}, ensure_ascii=True)
    assert "\\u00e9" in (tmp_path / "a.json").read_text() and json.loads((tmp_path / "a.json").read_text()) == {"b": "é"}
    write_json(None, {"b": 1})
    assert len(list(tmp_path.iterdir())) == 1
