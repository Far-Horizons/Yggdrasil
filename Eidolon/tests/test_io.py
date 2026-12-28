import json
import pytest
from Eidolon.EidolonIO import Previous, read_places, read_previous, summary, write_result
from Eidolon.EidolonResults import SENDS, STALLED, EidolonResult, Input, Look, NotGot, Place
from common.exit_codes import WrongInput

WWW, HOME = "https://www.example.com/", "https://www.example.com/home"


def site(url, status=200, **more):
    return {"name": url.split("/")[2], "url": url, "status": status, "final_url": url if status is not None else None, "redirect": None, "title": None, "firewall": None, "address": "192.0.2.1"} | more


def web(tmp_path, *sites, **more):
    path = tmp_path / "web.json"
    path.write_text(json.dumps({"format": "web", "format_version": 1, "generated_at": "2026-12-26T10:00:00Z", "complete": True, "sites": list(sites)} | more))
    return path


def test_a_place_is_where_answers_come_from(tmp_path):
    read = read_places(web(tmp_path, site("http://www.example.com/", final_url=HOME, title="Home"), site(WWW, final_url=HOME, title="Home"), site("https://api.example.com/", 404, address=None),
                           site("https://silent.example.com/", None), site("https://sso.example.com/", 302, redirect="https://login.example.org/")))
    assert read == Input(str(tmp_path / "web.json"), [Place("https://api.example.com/", "api.example.com", 404, reached_from=("https://api.example.com/",)),
                                                      Place(HOME, "www.example.com", 200, "Home", None, "192.0.2.1", ("http://www.example.com/", WWW))], "2026-12-26T10:00:00Z", True, 2)


def test_since_version_2_it_reads_the_same(tmp_path):
    (place,) = read_places(web(tmp_path, site(WWW, fetched_at="2026-12-28T10:00:00.000Z"), format_version=2, copies_file="web.copies.jsonl.gz")).places
    assert (place.url, place.status) == (WWW, 200)


def test_the_name_is_the_places_own_and_the_sites_own_answer_counts(tmp_path):
    refused = site("http://a.example.com/", 403, final_url="https://B.example.com/", firewall="Cloudflare", title="no")
    real = site("https://b.example.com/", 200, final_url="https://B.example.com/", title="yes", address="192.0.2.9")
    (place,) = read_places(web(tmp_path, refused, real, complete=False)).places
    assert (place.name, place.status, place.title, place.firewall, place.address) == ("b.example.com", 200, "yes", None, "192.0.2.9")
    (place,) = read_places(web(tmp_path, refused)).places
    assert (place.status, place.firewall) == (403, "Cloudflare") and not read_places(web(tmp_path, refused, complete=False)).complete


@pytest.mark.parametrize("text, message", [
    ("{", "isn't valid JSON"), ("[]", "isn't a web.json"), ('{"format": "resolved", "format_version": 1, "sites": []}', "isn't a web.json"), ('{"format": "web", "format_version": 1}', "isn't a web.json"),
    ('{"format": "web", "format_version": 3, "sites": []}', "version 3"), ('{"format": "web", "format_version": true, "sites": []}', "version True"), ('{"format": "web", "sites": []}', "version None"),
    ('{"format": "web", "format_version": 1, "sites": [{"name": "x"}]}', "isn't shaped like a web.json"), ('{"format": "web", "format_version": 1, "sites": [5]}', "isn't shaped like"),
])
def test_what_isnt_a_web_json_is_refused(tmp_path, text, message):
    (tmp_path / "w.json").write_text(text)
    with pytest.raises(WrongInput, match=message):
        read_places(tmp_path / "w.json")


def test_everything_is_in_the_file_in_order(tmp_path):
    full = Look("www.example.com", WWW, ["http://www.example.com/"], 200, None, HOME, True, "ab.webp", "2026-12-20T10:00:00Z", "QUJD", "2026-12-26T10:00:00Z", True, None, 7, 2, [NotGot(WWW + "x", "call", "POST", "sends data")], [SENDS], True, None,
                {"status": 200, "title": "Home", "firewall": None})
    other = Look("api.example.com", "https://api.example.com/", error="timeout")
    away = Look("old.example.com", "https://old.example.com/", visited=False, skipped="its server keeps saying no")
    result = EidolonResult(Input("w.json", [], "2026-12-26T09:00:00Z", True, 3), [full, other, away], "looks.pictures", "a model", 0.055, 1, 4, STALLED)
    write_result(result, tmp_path / "new" / "looks.json")
    data = json.loads((tmp_path / "new" / "looks.json").read_text())
    assert list(data)[:2] == ["format", "format_version"] and data.pop("generated_at").endswith("Z")
    sites = data.pop("sites")
    assert data == {"format": "looks", "format_version": 1, "complete": False, "stop_reason": "stalled", "unchecked": 4, "copies_file": None,
                    "input": {"path": "w.json", "format": "web", "generated_at": "2026-12-26T09:00:00Z", "complete": True, "without_page": 3, "out_of_scope": 1},
                    "summary": {"places": 3, "visited": 2, "pictures": 1, "incomplete": 1, "without_page": 1}, "pictures_folder": "looks.pictures", "model": "a model", "same_look": 0.055}
    assert [one["name"] for one in sites] == ["api.example.com", "old.example.com", "www.example.com"]
    assert sites[2] == {"name": "www.example.com", "url": WWW, "reached_from": ["http://www.example.com/"], "status": 200, "error": None, "final_url": HOME, "finished": True, "picture": "ab.webp",
                        "taken_at": "2026-12-20T10:00:00Z", "fingerprint": "QUJD", "looked_at": "2026-12-26T10:00:00Z", "visited": True, "skipped": None, "requests": 7, "pings": 2, "marks": ["wants to send data"], "as_browser": True, "account": None,
                        "missing": [{"url": WWW + "x", "what": "call", "method": "POST", "why": "sends data", "detail": ""}], "seen": {"status": 200, "title": "Home", "firewall": None}}
    write_result(result, None)
    # and the next run reads it back as it was
    previous = read_previous(tmp_path / "new" / "looks.json")
    assert previous.looks == {look.url: look for look in (full, other, away)} and (previous.pictures, previous.model) == (tmp_path / "new" / "looks.pictures", "a model")


def test_no_run_before():
    assert read_previous(None) == Previous({}, None, None)


def test_a_folder_in_an_old_file_is_only_ever_the_one_next_to_it_and_new_fields_are_no_problem(tmp_path):
    write_result(EidolonResult(Input("w", []), [Look("a", WWW)], "looks.pictures"), tmp_path / "looks.json")
    data = json.loads((tmp_path / "looks.json").read_text())
    data["pictures_folder"], data["sites"][0]["later"] = "../../etc", 1
    (tmp_path / "looks.json").write_text(json.dumps(data))
    assert read_previous(tmp_path / "looks.json").pictures == tmp_path / "etc" and read_previous(tmp_path / "looks.json").looks[WWW].name == "a"


@pytest.mark.parametrize("text, message", [
    ("{", "isn't valid JSON"), ("[]", "isn't a looks.json"), ('{"format": "web", "format_version": 1, "sites": []}', "isn't a looks.json"), ('{"format": "looks", "format_version": 2, "sites": []}', "version 2"),
    ('{"format": "looks", "format_version": true, "sites": []}', "version True"), ('{"format": "looks", "format_version": 1, "sites": [{"url": "x"}]}', "isn't shaped like a looks.json"),
])
def test_what_isnt_a_looks_json_is_refused(tmp_path, text, message):
    (tmp_path / "l.json").write_text(text)
    with pytest.raises(WrongInput, match=message):
        read_previous(tmp_path / "l.json")


def test_the_summary():
    assert summary(EidolonResult(Input("w", []), [])) == {"places": 0, "visited": 0, "pictures": 0, "incomplete": 0, "without_page": 0}
