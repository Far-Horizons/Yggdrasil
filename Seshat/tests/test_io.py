import json
import pytest
from Seshat.SeshatIO import READER_VERSION, in_ranges, read_marks, write_result
from Seshat.SeshatResults import ADDRESS, CALL, FORM, INTERRUPTED, LINK, NAME, SENDS, TEXT, Mention, Read, Reading, SeshatResult
from common.exit_codes import WrongInput


def result(**more):
    readings = [Reading("https://www.example.com/", "answer", "abc", "text/html", 200, True, [], "2027-01-01T10:00:00Z", "2027-01-02T10:00:00Z", mentions=[
                    Mention(ADDRESS, "https://www.example.com/a", LINK, True, written="/a"), Mention(ADDRESS, "https://cdn.example.net/x", LINK, False),
                    Mention(FORM, "https://www.example.com/login", SENDS, True, "POST", ("user", "password"))]),
                Reading("https://cdn.example.net/app.js", "answer", "def", "text/javascript", 200, False, ["https://www.example.com/"], cut=True, notes=["too slow"], mentions=[
                    Mention(ADDRESS, "https://www.example.com/a", CALL, True, "GET", written="/a"), Mention(NAME, "db.example.com", TEXT, True)])]
    return SeshatResult("/copies", readings, [Read(1), Read(2), Read(3, 2), Read(5)], **more)


def test_writing_the_result(tmp_path):
    path = tmp_path / "new" / "mentions.json"
    write_result(result(out_of_scope=4), path)
    data = json.loads(path.read_text())
    assert list(data)[:2] == ["format", "format_version"] and (data["format"], data["format_version"], data["reader_version"]) == ("mentions", 1, READER_VERSION)
    assert (data["complete"], data["stop_reason"], data["unread"], data["copies"], data["out_of_scope"]) == (True, None, 0, "/copies", 4)
    assert data["summary"] == {"copies": 4, "texts": 2, "mentions": 5, "addresses": 2, "in_scope": 1, "forms": 1, "names": 1, "not_whole": 1}
    assert data["read"] == [[1, 2, 0], [3, 3, 2], [5, 5, 0]]
    script, page = data["texts"]            # by address
    assert (script["url"], script["text"], script["pages"], script["cut"], script["notes"], script["target_server"]) == ("https://cdn.example.net/app.js", "def", ["https://www.example.com/"], True, ["too slow"], False)
    assert (page["first_seen"], page["last_seen"], page["status"], page["content_type"], page["kind"]) == ("2027-01-01T10:00:00Z", "2027-01-02T10:00:00Z", 200, "text/html", "answer")
    # what has nothing in it isn't written; "not in scope" is something
    assert page["mentions"] == [{"what": "address", "value": "https://www.example.com/a", "found_as": "link", "in_scope": True, "written": "/a"},
                                {"what": "address", "value": "https://cdn.example.net/x", "found_as": "link", "in_scope": False},
                                {"what": "form", "value": "https://www.example.com/login", "found_as": "form", "in_scope": True, "method": "POST", "parameters": ["user", "password"]}]


def test_a_stopped_run_says_so_and_no_path_writes_nothing(tmp_path):
    write_result(result(stop_reason=INTERRUPTED, unread=7), tmp_path / "m.json")
    data = json.loads((tmp_path / "m.json").read_text())
    assert (data["complete"], data["stop_reason"], data["unread"]) == (False, "interrupted", 7)
    write_result(result(), None)


@pytest.mark.parametrize("read, ranges", [([], []), ([Read(7)], [[7, 7, 0]]), ([Read(3), Read(1), Read(2)], [[1, 3, 0]]), ([Read(1), Read(3)], [[1, 1, 0], [3, 3, 0]]),
                                          ([Read(1, 1), Read(2, 1), Read(3)], [[1, 2, 1], [3, 3, 0]])])
def test_copies_in_a_row_are_one_line(read, ranges):
    assert in_ranges(read) == ranges


def test_reading_back_what_was_read(tmp_path):
    write_result(result(), tmp_path / "m.json")
    assert read_marks(tmp_path / "m.json") == ([Read(1), Read(2), Read(3, 2), Read(5)], READER_VERSION, "/copies")


@pytest.mark.parametrize("text, message", [
    ("{", "isn't valid JSON"), ("[]", "isn't a mentions.json"), ('{"format": "web", "format_version": 1}', "isn't a mentions.json"), ('{"format": "mentions", "format_version": 2}', "reads up to version 1"),
    ('{"format": "mentions", "format_version": 0}', "version 0"), ('{"format": "mentions", "format_version": true}', "version True"), ('{"format": "mentions", "format_version": 1}', "isn't shaped like"),
    ('{"format": "mentions", "format_version": 1, "reader_version": 1, "copies": "c", "read": [[1]]}', "isn't shaped like"),
])
def test_a_file_that_isnt_right_is_one_clear_line(tmp_path, text, message):
    (tmp_path / "m.json").write_text(text)
    with pytest.raises(WrongInput, match=message):
        read_marks(tmp_path / "m.json")
