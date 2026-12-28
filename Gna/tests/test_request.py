import json
import pytest
from Bifrost.BifrostChrome import CALL, DOCUMENT, FONT, IMAGE, SCRIPT, STYLE
from Bifrost.BifrostCookies import Chain
from Gna.GnaRequest import Request, headers_of, key_of
from Gna.tests.helpers import URL, client, gate


def key(request=None, one=None, as_browser=True, **fields) -> str:
    request = request or Request(**{"url": URL} | fields)
    return key_of(request, headers_of(request, client(one=one, as_browser=as_browser)))


def test_the_key_of_a_simple_page_is_short_and_can_be_read():
    assert json.loads(key()) == {"method": "GET", "url": URL, "as": "chrome"}


def test_the_same_page_has_the_same_key():
    same = [{"url": "https://WWW.example.com:443"}, {"url": URL + "#top"}, {"most": 5}, {"any_certificate": True}, {"began": "https://www.example.com/app"}, {"chain": Chain()}, {"what": SCRIPT}]
    assert {key(**fields) for fields in same} == {key()}
    # what a browser adds by itself differs per page that wants the file, and between a page and a file
    files = [{"Referer": f"https://www.example.com/{n}", "Sec-Fetch-Dest": what, "Accept": "*/*", "sec-ch-ua": "x", "Priority": "u=1"} for n, what in enumerate(("script", "document"))]
    assert {key(headers=headers, part=True, what=SCRIPT) for headers in files} == {key()}


def test_another_page_has_another_key():
    others = [{"url": "http://www.example.com/"}, {"url": "https://www.example.com:8443/"}, {"url": URL + "?a=1"}, {"url": URL + "?"}, {"url": URL + "contact"}, {"url": URL + "%63ontact"}, {"url": URL + "Contact"},
              {"method": "OPTIONS"}, {"testing": True}, {"account": "one"}, {"account": "two"}, {"headers": {"X-Forwarded-Host": "x"}}, {"headers": {"X-Forwarded-Host": "y"}}, {"headers": {"Range": "bytes=0-1"}},
              {"headers": {"Origin": "https://a.example.com"}}, {"headers": {"Authorization": "Bearer secret"}}, {"headers": {"User-Agent": "research"}}]
    keys = [key(), *(key(**fields) for fields in others)]
    assert len(set(keys)) == len(keys)


def test_who_we_say_we_are_is_part_of_it():
    assert [json.loads(one)["as"] for one in (key(), key(as_browser=False), key(one=gate(headers=["user-agent: research"])))] == ["chrome", "Mozilla/5.0 (compatible; Yggdrasil)", "research"]


def test_the_order_and_the_case_of_headers_make_no_difference():
    assert key(headers={"X-A": "1", "X-B": "2"}) == key(headers={"x-b": "2", "x-a": "1"}) != key(headers={"X-A": "2", "X-B": "1"})


def with_cookie(value="1", what=DOCUMENT, **fields) -> str:
    return key(headers={"Cookie": f"session={value}"}, what=what, part=True, **fields)


@pytest.mark.parametrize("what", [DOCUMENT, CALL])
def test_the_cookies_count_for_a_page_and_a_call(what):
    assert len({key(what=what), with_cookie("1", what), with_cookie("2", what)}) == 3


@pytest.mark.parametrize("what", [STYLE, SCRIPT, FONT, IMAGE])
def test_the_cookies_dont_count_for_a_file_without_a_login(what):
    assert with_cookie("1", what) == with_cookie("2", what) == key()
    assert with_cookie("1", what, account="one") != with_cookie("2", what, account="one")


def test_cookies_from_redirects_count_the_same_way():
    chain = Chain()
    chain.keep(URL, ["session=1"])
    assert key(chain=chain) == with_cookie("1") != key()
    assert key(url="https://other.example.com/", chain=chain) == key(url="https://other.example.com/")


def test_nothing_secret_can_be_read_from_a_key():
    assert "hush" not in key(headers={"Cookie": "session=hush", "Authorization": "hush"})


def test_the_headers_are_the_ones_that_are_sent_with_the_cookies():
    chain = Chain()
    chain.keep(URL, ["a=1"])
    sent = headers_of(Request(URL, headers={"X-Own": "2"}, chain=chain), client(one=gate(headers=["X-Bug-Bounty: me"])))
    assert (sent["cookie"], sent["x-own"], sent["x-bug-bounty"], sent["sec-fetch-dest"]) == ("a=1", "2", "me", "document") and "cookie" not in headers_of(Request(URL), client())
