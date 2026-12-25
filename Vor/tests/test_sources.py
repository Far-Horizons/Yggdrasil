import json
import pathlib
import httpx
import pytest
from Bifrost.BifrostServices import SERVICES
from Vor.VorConfig import SOURCES
from Vor.VorResults import CERTIFICATES, DNS_DATA, Hit
from Vor.VorSource import NO_KEY, REQUIRED_KEY
from Vor.VorSources import ALL

# certspotter.json, hexawatch.json and thc.json are what those sources really answered about example.com on 2026-12-25 (thc with a
# limit of 5). The other three need a key: their answers here are made after their documentation and subfinder's code.
ANSWERS = pathlib.Path(__file__).parent / "answers"


def real(name):
    return json.loads((ANSWERS / f"{name}.json").read_text())


def ask(name, domain="example.com", place=None, key=None):
    return ALL[name].question(domain, place, key)


def read(name, data, headers=None, place=None, domain="example.com"):
    return ALL[name].read(domain, data, headers or {}, place)


# --- all of them ---

def test_every_source_in_the_settings_is_there_in_the_same_order():
    assert tuple(ALL) == SOURCES


@pytest.mark.parametrize("name", SOURCES)
def test_a_question_goes_to_a_listed_service_with_its_key_only_in_a_header(name):
    for place in (None, "place-1"):
        question = ask(name, place=place, key="SECRET")
        url = httpx.URL(question.url)
        assert url.scheme == "https" and url.host in SERVICES
        assert "SECRET" not in question.url and "SECRET" not in json.dumps(question.asked)
        assert "example.com" in question.url + json.dumps(question.asked)
        assert any("SECRET" in value for value in question.headers.values()) is (ALL[name].key != NO_KEY)


@pytest.mark.parametrize("name", [name for name in SOURCES if ALL[name].key not in (NO_KEY, REQUIRED_KEY)])
def test_without_a_key_there_is_no_key_header(name):
    assert ask(name).headers == {}


def test_what_each_source_knows_from_and_needs():
    assert {name: (source.knows_from, source.key, source.continues) for name, source in ALL.items()} == {
        "certspotter": (CERTIFICATES, "optional key", True), "hexawatch": (CERTIFICATES, "optional key", False), "thc": (DNS_DATA, "no key", False),
        "chaos": (DNS_DATA, "required key", False), "virustotal": (DNS_DATA, "required key", False), "otx": (DNS_DATA, "required key", False)}
    assert (ALL["thc"].most_per_second, ALL["virustotal"].most_per_second) == (0.5, 4 / 60)


@pytest.mark.parametrize("name, empty", [("certspotter", []), ("hexawatch", {"hits": None}), ("thc", {"domains": None}), ("chaos", {"subdomains": None}),
                                         ("virustotal", {"data": []}), ("otx", {"passive_dns": []})])
def test_an_empty_answer_is_an_answer(name, empty):
    answer = read(name, empty)
    assert (answer.hits, answer.onward, answer.missing) == ([], None, "")


@pytest.mark.parametrize("name", SOURCES)
@pytest.mark.parametrize("data", [{}, "text", 5, None, [5], {"hits": "abc", "domains": "abc", "subdomains": "abc", "data": "abc", "passive_dns": "abc"},
                                  {"hits": [{"san": 5}], "domains": [{"domain": 5}], "subdomains": 5, "data": [{"id": 5}], "passive_dns": [{"hostname": None}]}])
def test_an_answer_of_another_shape_is_an_error_not_an_empty_answer(name, data):
    if name == "certspotter" and data is None:
        data = [{"id": "1", "dns_names": "www.example.com", "not_before": "", "not_after": ""}]
    with pytest.raises((KeyError, TypeError, AttributeError, ValueError)):
        read(name, data)


# --- one by one ---

def test_certspotter_asks_for_names_below_the_domain_and_goes_on_after_a_certificate():
    assert dict(httpx.URL(ask("certspotter").url).params) == {"domain": "example.com", "include_subdomains": "true", "expand": "dns_names"}
    assert httpx.URL(ask("certspotter", place="17").url).params["after"] == "17"
    assert ask("certspotter", key="k").headers == {"Authorization": "Bearer k"}


def test_certspotters_real_answer():
    data = real("certspotter")
    answer = read("certspotter", data)
    assert Hit("www.example.com") not in answer.hits and answer.hits[0] == Hit("*.example.com", "2026-09-26", None, "2026-12-25")
    assert len(answer.hits) == sum(len(one["dns_names"]) for one in data)
    assert answer.onward == answer.place == data[-1]["id"]
    # the header it really came with: the next page is empty
    link = '<https://api.certspotter.com/issuances?after=18605860762&domain=example.com>; rel="next"; results="false"'
    last = read("certspotter", data, {"link": link})
    assert (last.onward, last.place, last.hits) == (None, data[-1]["id"], answer.hits)
    assert read("certspotter", data, {"link": link.replace("false", "true")}).onward == data[-1]["id"]


def test_certspotter_keeps_its_place_when_there_is_nothing_new():
    assert read("certspotter", [], place="17").place == "17"


def test_a_revoked_certificate_isnt_valid():
    one = {"id": 5, "dns_names": ["www.example.com"], "not_before": "2026-01-01T00:00:00Z", "not_after": "2027-01-01T00:00:00Z", "revoked": True}
    answer = read("certspotter", [one])
    assert answer.hits == [Hit("www.example.com", "2026-01-01", None, None)] and answer.place == "5"


def test_hexawatchs_real_answer():
    assert dict(httpx.URL(ask("hexawatch", place="c2").url).params) == {"q": "*.example.com", "cursor": "c2"}
    answer = read("hexawatch", real("hexawatch"), {"x-hexawatch-max-depth": "1000"})
    assert answer.hits[2] == Hit("emudhra-lab.example.com", "2026-10-20", None, "2027-08-01") and len(answer.hits) == 4
    assert (answer.onward, answer.missing) == (None, "")


@pytest.mark.parametrize("most, cursor, missing", [("2", "", True), ("3", "", False), ("2", "next", False), ("", "", False)])
def test_hexawatch_says_when_its_plan_holds_names_back(most, cursor, missing):
    data = {"hits": [{"san": "a.example.com"}, {"san": "b.example.com"}], "next_cursor": cursor}
    answer = read("hexawatch", data, {"x-hexawatch-max-depth": most})
    assert (answer.onward, "at most 2 names" in answer.missing) == (cursor or None, missing)


def test_thcs_real_answer():
    assert ask("thc").asked == {"domain": "example.com", "page_state": "", "limit": 1000} and ask("thc", place="0007").asked["page_state"] == "0007"
    answer = read("thc", real("thc"))
    assert answer.hits[1] == Hit("www.example.com", None, "2024-12-11", None) and len(answer.hits) == 5
    assert answer.onward == real("thc")["next_page_state"] and read("thc", {"domains": [], "next_page_state": ""}).onward is None


def test_chaos_gives_only_the_part_before_the_domain():
    assert ask("chaos", key="k").headers == {"Authorization": "k"}
    answer = read("chaos", {"domain": "dev.example.com", "subdomains": ["www", "*.lab", ""]}, domain="dev.example.com")
    assert answer.hits == [Hit("www.dev.example.com"), Hit("*.lab.dev.example.com")] and answer.onward is None


def test_virustotal_goes_page_by_page():
    assert ask("virustotal", key="k").headers == {"x-apikey": "k"}
    assert dict(httpx.URL(ask("virustotal", place="c=2", key="k").url).params) == {"limit": "40", "cursor": "c=2"}
    answer = read("virustotal", {"data": [{"type": "domain", "id": "www.example.com"}], "meta": {"cursor": "c=2"}})
    assert (answer.hits, answer.onward) == ([Hit("www.example.com")], "c=2")
    assert read("virustotal", {"data": [], "meta": {}}).onward is None and ALL["virustotal"].knows_nothing == {404}


def test_otx_gives_the_first_and_last_day():
    assert ask("otx", key="k").headers == {"X-OTX-API-KEY": "k"}
    answer = read("otx", {"passive_dns": [{"hostname": "www.example.com", "first": "2024-01-02T03:04:05", "last": "2026-05-06T07:08:09", "address": "192.0.2.1"}], "count": 1})
    assert answer.hits == [Hit("www.example.com", "2024-01-02", "2026-05-06")]
