import json
import pytest
from Muninn.MuninnIO import read_hosts, summary, write_result
from Muninn.MuninnResults import STALLED, Certificate, CertificateName, Favicon, Hop, Host, Input, MuninnResult, Site
from common.exit_codes import WrongInput


def record(name, rtype, value):
    return {"owner": name, "rtype": rtype, "value": value}


def resolved(tmp_path, *entries, **more):
    path = tmp_path / "resolved.json"
    path.write_text(json.dumps({"format": "resolved", "format_version": 1, "generated_at": "2026-12-25T10:00:00Z", "complete": True, "resolved": list(entries),
                                "unverified": [{"name": "maybe.example.com", "records": []}]} | more))
    return path


def test_the_names_that_resolve_with_their_addresses(tmp_path):
    one = {"name": "www.example.com", "source": "input", "records": [record("www.example.com", "CNAME", "x.example.net"), record("x.example.net", "AAAA", "2001:db8::1"),
                                                                     record("x.example.net", "A", "192.0.2.1"), record("x.example.net", "A", "192.0.2.1")]}
    read = read_hosts(resolved(tmp_path, one))
    assert read == Input(str(tmp_path / "resolved.json"), [Host("www.example.com", ("192.0.2.1", "2001:db8::1"))], "2026-12-25T10:00:00Z", True, False)
    assert read_hosts(resolved(tmp_path, complete=False, from_store=True)) == Input(str(tmp_path / "resolved.json"), [], "2026-12-25T10:00:00Z", False, True)


def test_a_file_from_before_versions_is_read(tmp_path):
    (tmp_path / "old.json").write_text('{"resolved": []}')
    assert read_hosts(tmp_path / "old.json").hosts == []


@pytest.mark.parametrize("text, message", [
    ("{", "isn't valid JSON"), ("[]", "isn't a resolved.json"), ('{"format": "takeover", "format_version": 1, "resolved": []}', "isn't a resolved.json"), ('{"format": "resolved", "format_version": 1}', "isn't a resolved.json"),
    ('{"format": "resolved", "format_version": 2, "resolved": []}', "version 2"), ('{"format": "resolved", "format_version": true, "resolved": []}', "version True"),
    ('{"format": "resolved", "resolved": []}', "version None"), ('{"resolved": [{"name": "x"}]}', "isn't shaped like a resolved.json"), ('{"resolved": [5]}', "isn't shaped like"),
])
def test_what_isnt_a_resolved_json_is_refused(tmp_path, text, message):
    (tmp_path / "r.json").write_text(text)
    with pytest.raises(WrongInput, match=message):
        read_hosts(tmp_path / "r.json")


def test_everything_is_in_the_file_in_order(tmp_path):
    full = Site("www.example.com", "https://www.example.com/", 200, None, [Hop("https://www.example.com/", 301, "https://www.example.com/home")], "https://www.example.com/home", None, "192.0.2.1",
                {"server": "nginx"}, ["a=1"], "Home", "ab12", 5, False, Favicon("https://www.example.com/favicon.ico", "cd34", -5),
                Certificate("ef56", ("www.example.com",), "CN=www", "CN=ca", "2026-01-01", "2027-01-01"), "TLSv1.3", None, True, "Cloudflare", "2026-12-28T10:00:00.000Z")
    silent = Site("api.example.com", "http://api.example.com/", error="timeout")
    result = MuninnResult(Input("r.json", [Host("www.example.com"), Host("api.example.com")], "2026-12-25T10:00:00Z"), [full, silent], [CertificateName("lab.example.com", True, "2026-01-01", "2027-01-01")],
                          "web.copies.jsonl.gz", 3, 2, STALLED)
    write_result(result, tmp_path / "new" / "web.json")
    data = json.loads((tmp_path / "new" / "web.json").read_text())
    assert list(data)[:2] == ["format", "format_version"] and data.pop("generated_at").endswith("Z")
    sites = data.pop("sites")
    assert data == {"format": "web", "format_version": 2, "complete": False, "stop_reason": "stalled", "unchecked": 2,
                    "input": {"path": "r.json", "generated_at": "2026-12-25T10:00:00Z", "complete": True, "from_store": False, "names": 2, "out_of_scope": 3},
                    "summary": {"answered": 1, "silent": 1, "2xx": 1, "3xx": 0, "4xx": 0, "5xx": 0}, "copies_file": "web.copies.jsonl.gz",
                    "certificate_names": [{"name": "lab.example.com", "wildcard": True, "valid_from": "2026-01-01", "valid_until": "2027-01-01"}]}
    assert [site["url"] for site in sites] == ["http://api.example.com/", "https://www.example.com/"] and (sites[0]["status"], sites[0]["error"]) == (None, "timeout")
    assert sites[1]["hops"] == [{"url": "https://www.example.com/", "status": 301, "to": "https://www.example.com/home"}] and sites[1]["favicon"]["mmh3"] == -5
    assert sites[1]["certificate"]["names"] == ["www.example.com"] and (sites[1]["as_browser"], sites[1]["firewall"], sites[1]["cookies"]) == (True, "Cloudflare", ["a=1"])
    assert [path.name for path in (tmp_path / "new").iterdir()] == ["web.json"]
    write_result(result, None)


def test_the_summary_counts_by_the_kind_of_answer():
    assert summary([Site("a", "a", status) for status in (200, 204, 301, 404, 403, 503, None)]) == {"answered": 6, "silent": 1, "2xx": 2, "3xx": 1, "4xx": 2, "5xx": 1}
