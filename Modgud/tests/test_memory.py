import json
import pytest
from Modgud.ModgudLearning import Known
from Modgud.ModgudMemory import InThisRun, Memory

ONE, TWO, SIX = "192.0.2.1", "192.0.2.2", "2001:db8::1"
KNOWN = Known((ONE, SIX), 0.4, 1000.5, 30, "www.example.com", 2, 6, 1, "2026-12-29")


@pytest.fixture(params=["folder", "run"])
def memory(request, tmp_path):
    return Memory(tmp_path / "limits") if request.param == "folder" else InThisRun()


def test_what_is_known_is_found_by_each_address(memory):
    with memory.alone():
        memory.write(KNOWN)
    assert memory.read([SIX]) == memory.read([TWO, ONE]) == KNOWN and memory.read([TWO]) is None and memory.read([]) is None


def test_of_several_the_strictest_counts(memory):
    memory.write(KNOWN)
    memory.write(Known((TWO,), 0.1))
    memory.write(Known(("192.0.2.3",)))
    assert memory.read([ONE, TWO, "192.0.2.3"]).rate == memory.read(["192.0.2.3", TWO]).rate == 0.1 and memory.read(["192.0.2.3"]).rate is None


def test_only_the_last_minute_is_counted(memory):
    for moment in (100.0, 139.9, 140.0, 199.0):
        memory.add(ONE, moment)
    memory.add(TWO, 190.0)
    assert (memory.count([ONE], 199.0), memory.count([ONE], 199.95), memory.count([ONE, TWO], 200.0), memory.count(["x"], 200.0)) == (3, 2, 2, 0)


def test_the_file_says_what_it_is(tmp_path):
    memory = Memory(tmp_path / "limits")
    memory.write(KNOWN)
    data = json.loads((tmp_path / "limits" / "servers" / f"{SIX}.json").read_text())
    assert list(data)[:2] == ["format", "format_version"] and (data["format"], data["format_version"], data["addresses"], data["rate"]) == ("server", 1, [ONE, SIX], 0.4)
    assert sorted(path.name for path in (tmp_path / "limits" / "servers").iterdir()) == [f"{ONE}.json", f"{SIX}.json"]


@pytest.mark.parametrize("text", ["", "{", "[]", "{}", '{"format": "web", "format_version": 1, "addresses": []}', '{"format": "server", "format_version": 2, "addresses": [], "rate": 0.1}', '{"format": "server", "format_version": 1}',
                                  '{"format": "server", "format_version": 1, "addresses": [], "rate": "fast"}', '{"format": "server", "format_version": 1, "addresses": [], "rate": 0}', '{"format": "server", "format_version": 1, "addresses": 5}'])
def test_a_file_that_isnt_ours_is_nothing_known(tmp_path, text):
    memory = Memory(tmp_path)
    memory.write(KNOWN)
    (tmp_path / "servers" / f"{ONE}.json").write_text(text)
    assert memory.read([ONE]) is None and memory.every() == [KNOWN]


def test_a_field_from_later_is_no_problem(tmp_path):
    memory = Memory(tmp_path)
    memory.write(KNOWN)
    path = tmp_path / "servers" / f"{ONE}.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"new": 1}))
    assert memory.read([ONE]) == KNOWN


@pytest.mark.parametrize("name", ["", "..", "../x", "a/b", "/etc/passwd"])
def test_only_a_plain_name_becomes_a_file(tmp_path, name):
    memory = Memory(tmp_path / "limits")
    memory.write(Known((name,), 0.1))
    memory.add(name, 5.0)
    assert memory.read([name]) is None and memory.count([name], 5.0) == 0 and [path for path in tmp_path.rglob("*") if path.is_file()] == []


def test_every_server_once_and_forgetting_one(tmp_path):
    memory = Memory(tmp_path)
    assert memory.every() == []
    memory.write(KNOWN)
    memory.write(Known((TWO,), 0.1))
    assert [known.rate for known in memory.every()] == [0.4, 0.1]
    memory.forget(KNOWN)
    assert [known.rate for known in memory.every()] == [0.1] and memory.read([SIX]) is None
    memory.forget(KNOWN)


def test_times_that_arent_ours_count_as_none(tmp_path):
    memory = Memory(tmp_path)
    memory.add(ONE, 100.0)
    (tmp_path / "asked" / ONE).write_text("soon\n")
    assert memory.count([ONE], 100.0) == 0
    memory.add(ONE, 101.0)
    assert memory.count([ONE], 101.0) == 1
    (tmp_path / "asked" / ONE).write_text("9999.0\n")          # the clock was put back
    assert memory.count([ONE], 101.0) == 0
