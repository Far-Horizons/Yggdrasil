import json
import pytest
from Vor.VorIO import read_previous, result_to_dict, write_result
from Vor.VorResults import Previous, CERTIFICATES, DNS_DATA, DONE, FAILED, STALLED, Hit, Sighting, SourceReport, VorResult
from common.exit_codes import WrongInput


def result(**changes):
    names = {"www.example.com": [Sighting("certspotter", False, "2026-09-26", None, "2026-12-25"), Sighting("thc", False, last_seen="2026-12-24")],
             "dev.example.com": [Sighting("certspotter", True, "2026-01-01", None, "2026-03-01"), Sighting("certspotter", False)]}
    return VorResult(**({"questions": ["example.com"], "names": names, "outside_scope": 3, "invalid": 2, "continue_from": {"certspotter": {"example.com": "17"}},
                         "last_asked": {"thc": {"example.com": "2026-12-24T00:00:00Z"}}, "scope": ["*.example.com"], "scope_exclude": ["corp.example.com"],
                         "sources": [SourceReport("certspotter", CERTIFICATES, DONE, "", 2), SourceReport("thc", DNS_DATA, FAILED, "timeout", 3)]} | changes))


def test_the_file_says_what_it_is_first():
    data = result_to_dict(result())
    assert list(data)[:2] == ["format", "format_version"] and (data["format"], data["format_version"]) == ("collected", 1)


def test_everything_is_in_the_file_names_in_order(tmp_path):
    write_result(result(), tmp_path / "new" / "collected.json", tmp_path / "names.txt")
    data = json.loads((tmp_path / "new" / "collected.json").read_text())
    assert data.pop("generated_at").endswith("Z")
    assert data == {
        "format": "collected", "format_version": 1, "complete": True, "stop_reason": None, "questions": ["example.com"],
        "sources": [{"source": "certspotter", "knows_from": "certificates", "outcome": "done", "message": "", "requests": 2, "names": 2},
                    {"source": "thc", "knows_from": "dns", "outcome": "failed", "message": "timeout", "requests": 3, "names": 1}],
        "continue_from": {"certspotter": {"example.com": "17"}}, "last_asked": {"thc": {"example.com": "2026-12-24T00:00:00Z"}},
        "scope": ["*.example.com"], "scope_exclude": ["corp.example.com"], "outside_scope": 3, "invalid": 2,
        "names": [{"name": "dev.example.com", "found_by": [
                      {"source": "certspotter", "wildcard": True, "first_seen": "2026-01-01", "last_seen": None, "valid_until": "2026-03-01"},
                      {"source": "certspotter", "wildcard": False, "first_seen": None, "last_seen": None, "valid_until": None}]},
                  {"name": "www.example.com", "found_by": [
                      {"source": "certspotter", "wildcard": False, "first_seen": "2026-09-26", "last_seen": None, "valid_until": "2026-12-25"},
                      {"source": "thc", "wildcard": False, "first_seen": None, "last_seen": "2026-12-24", "valid_until": None}]}]}
    assert (tmp_path / "names.txt").read_text() == "dev.example.com\nwww.example.com\n"
    assert sorted(path.name for path in tmp_path.rglob("*")) == ["collected.json", "names.txt", "new"]      # nothing half left behind


def test_a_run_that_stopped_says_so():
    data = result_to_dict(result(stop_reason=STALLED))
    assert (data["complete"], data["stop_reason"]) == (False, "stalled")


@pytest.mark.parametrize("output, names, written", [(None, None, []), ("a.json", None, ["a.json"]), (None, "b.txt", ["b.txt"])])
def test_each_file_can_be_left_out(tmp_path, output, names, written):
    write_result(result(), output and tmp_path / output, names and tmp_path / names)
    assert [path.name for path in tmp_path.iterdir()] == written


def test_what_a_run_wrote_says_where_the_next_goes_on(tmp_path):
    write_result(result(), tmp_path / "collected.json", None)
    assert read_previous(tmp_path / "collected.json") == Previous({"certspotter": {"example.com": "17"}}, {"thc": {"example.com": "2026-12-24T00:00:00Z"}}, ["*.example.com"], ["corp.example.com"])
    assert read_previous(None) == Previous()
    (tmp_path / "before.json").write_text('{"format": "collected", "format_version": 1, "continue_from": {}}')        # from before these fields
    assert read_previous(tmp_path / "before.json") == Previous()


@pytest.mark.parametrize("text, message", [
    ("{", "isn't valid JSON"), ('{"format": "collected", "format_version": 1, "continue_from": {}, "scope": "*.example.com"}', "isn't shaped"),
    ('{"format": "collected", "format_version": 1, "continue_from": {}, "last_asked": {"thc": {"a": 1}}}', "isn't shaped"), ('{"format": "collected", "format_version": 1, "continue_from": {}, "scope_exclude": [1]}', "isn't shaped"), ("[]", "isn't a collected.json"), ('{"format": "resolved", "format_version": 1}', "isn't a collected.json"),
    ('{"format": "collected", "format_version": 2, "continue_from": {}}', "version 2"), ('{"format": "collected", "format_version": true, "continue_from": {}}', "version True"),
    ('{"format": "collected", "format_version": 0, "continue_from": {}}', "version 0"), ('{"format": "collected", "continue_from": {}}', "version None"),
    ('{"format": "collected", "format_version": 1}', "no valid continue_from"), ('{"format": "collected", "format_version": 1, "continue_from": {"certspotter": "17"}}', "no valid"),
    ('{"format": "collected", "format_version": 1, "continue_from": {"certspotter": {"example.com": 17}}}', "no valid"),
])
def test_a_previous_file_that_isnt_one_is_refused(tmp_path, text, message):
    (tmp_path / "old.json").write_text(text)
    with pytest.raises(WrongInput, match=message):
        read_previous(tmp_path / "old.json")


def test_a_sighting_takes_the_widest_span():
    sighting = Sighting("thc", False)
    for hit in (Hit("x", "2026-02-01", "2026-02-02", "2026-05-01"), Hit("x"), Hit("x", "2026-01-01", "2026-03-01", "2026-04-01")):
        sighting.add(hit)
    assert sighting == Sighting("thc", False, "2026-01-01", "2026-03-01", "2026-05-01")
