import gzip
import json
from Fulla.FullaList import CopyList, as_time
from Fulla.tests.helpers import a_copy


def lines(path) -> list[dict]:
    return [json.loads(line) for line in gzip.open(path, "rt", encoding="utf-8")]


def test_the_list_says_what_a_run_used(tmp_path):
    path = tmp_path / "out" / "web.copies.jsonl.gz"
    used = CopyList(path, {"module": "Muninn", "target": "acme"})
    used.add(a_copy(at=1766900000.5, number=7, body="ab", began="https://www.example.com/app"), reused=False)
    used.add(a_copy("https://www.example.com/é", number=8, method="OPTIONS", status=None, whole=False), reused=True)
    used.add(a_copy(number=8), reused=True)       # once more: it is in there already
    assert used.file == "web.copies.jsonl.gz" and not path.exists()
    used.close()
    assert lines(path) == [
        {"format": "copies", "format_version": 1, "module": "Muninn", "target": "acme"},
        {"copy": 7, "method": "GET", "url": "https://www.example.com/", "fetched_at": "2025-12-28T05:33:20.500Z", "reused": False, "status": 200, "body": "ab", "whole": True, "began": "https://www.example.com/app", "kind": "answer"},
        {"copy": 8, "method": "OPTIONS", "url": "https://www.example.com/é", "fetched_at": "1970-01-01T00:01:40.000Z", "reused": True, "status": None, "body": None, "whole": False, "began": None, "kind": "answer"},
        {"ended": True, "used": 2, "not_kept": 0, "complete": True}]
    assert [one.name for one in path.parent.iterdir()] == [path.name]


def test_a_list_with_something_missing_says_so(tmp_path):
    used = CopyList(tmp_path / "x.gz")
    used.add(a_copy(number=1), False)
    used.without("https://www.example.com/")
    used.close()
    assert lines(tmp_path / "x.gz")[-1] == {"ended": True, "used": 1, "not_kept": 1, "complete": False}


def test_an_old_list_stays_until_the_new_one_is_whole_and_when_that_isnt_wanted(tmp_path):
    path = tmp_path / "x.gz"
    path.write_text("old")
    used = CopyList(path)
    used.add(a_copy(number=1), False)
    assert path.read_text() == "old"
    used.close(keep=False)
    assert path.read_text() == "old" and list(tmp_path.iterdir()) == [path] and used.file is None


def test_nothing_used_is_no_file(tmp_path):
    used = CopyList(tmp_path / "x.gz")
    used.close()
    nowhere = CopyList(None)
    nowhere.add(a_copy(number=1), False)
    nowhere.close()
    assert list(tmp_path.iterdir()) == [] and (nowhere.file, nowhere.used) == (None, 1)


def test_a_moment_as_text():
    assert as_time(0) == "1970-01-01T00:00:00.000Z"
