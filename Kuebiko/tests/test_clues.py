import time
import pytest
from Kuebiko.KuebikoClues import DEEPEST, MOST_ELEMENTS, host_of, look_at_page, look_at_site, text_of, too_deep
from Kuebiko.KuebikoResults import WebSite

URL = "https://www.example.com/a/b"
PAGE = b"""<html><head><title>T</title><style>.x{a:b}</style><meta name=" Generator " content="Pagemaker 6"><meta property="og:site" content=y><meta charset=utf-8><meta name=empty></head><body>
<script src=" /js/a.js "></script><script src="//cdn.example.net/b.js"></script><script src=""></script><script>var v="1";</script><script> </script><noscript>no</noscript><template>hid</template>
<p id=one class=c>Hello <b>you</b></p><a href>x</a></body></html>"""


def test_every_place_on_a_page():
    page = look_at_page(PAGE, URL)
    assert page.found["html"] == [(None, PAGE.decode())] and page.notes == []
    assert page.found["script"] == [(None, "https://www.example.com/js/a.js"), (None, "https://cdn.example.net/b.js")]
    assert page.found["inline script"] == [(None, 'var v="1";')] and page.found["style"] == [(None, ".x{a:b}")]
    assert page.found["meta"] == [("generator", "Pagemaker 6"), ("og:site", "y"), ("empty", "")]
    assert page.found["text"] == [(None, "Hello you x")]


def test_finding_elements():
    page = look_at_page(PAGE, URL)
    assert page.elements("p.c") == [({"id": "one", "class": "c"}, "Hello you")]
    assert page.elements("body > a[href]") == [({"href": ""}, "x")]
    assert page.elements("noscript") and page.elements("script[src*='a.js']")        # those are only left out of the text
    assert page.elements(".gone") == page.elements("a[") == []
    assert len(look_at_page(b"<br>" * 200, URL).elements("br")) == MOST_ELEMENTS


@pytest.mark.parametrize("body", [b"", b"\x00\xff", b"<frameset><frame src=x></frameset>", b'{"json": 1}', b"<script", b"<html><script src='http://['></script>", b"\xed\xa0\x80<p>"])
def test_an_odd_page_is_no_problem(body):
    page = look_at_page(body, URL)
    assert page.elements("p") is not None and page.notes == []


@pytest.mark.parametrize("body, content_type, text", [
    ("é".encode(), "", "é"), ("é".encode("latin-1"), "text/html; charset=ISO-8859-1", "é"), ("é".encode("latin-1"), "text/html", "\ufffd"), ("é".encode(), "text/html; charset=nonsense", "é"),
    ("é".encode(), 'text/html; Charset="hex"', "é"), ("é".encode(), "text/html; charset=idna", "é"), ("<p>é".encode("utf-16"), "text/html", "<p>é"), (b"\xfe\xff\x00a", "", "a"),
])
def test_the_text_of_a_page(body, content_type, text):
    assert text_of(body, content_type).lstrip("\ufeff") == text


def test_a_page_that_is_absurdly_deep_is_only_text_and_takes_no_time():
    started = time.monotonic()
    page = look_at_page(b"<div>" * 100_000 + b"<p id=x>", URL)
    assert time.monotonic() - started < 3        # 20 s without the check
    assert list(page.found) == ["html"] and page.elements("div") == [] and "5,000 deep" in page.notes[0]


@pytest.mark.parametrize("html, deep", [
    ("<div>" * DEEPEST, False), ("<div>" * (DEEPEST + 1), True), ("<DIV>" * (DEEPEST + 1), True), ("<div></div>" * (DEEPEST + 1), False), ("<li>" * (DEEPEST + 1), False), ("<br>" * (DEEPEST + 1), False),
    ("</div>" * 9 + "<div>" * (DEEPEST + 1), True), ("<x-tag>" * (DEEPEST + 1), True), ("a < b " * (DEEPEST + 1), False),
])
def test_how_deep_a_page_is(html, deep):
    assert too_deep(html) is deep


def site(**more):
    return WebSite(**({"name": "www.example.com", "asked": "https://www.example.com/", "url": "https://www.example.com/", "status": 200, "headers": (("server", "swifty"),), "cookies": ("a=1=2; Path=/", " b "),
                       "title": "Home", "page": "abc", "icon_md5": "m", "icon_mmh3": 0, "subject": "CN=a", "issuer": "CN=b"} | more))


def test_every_place_of_a_site():
    page = look_at_page(PAGE, URL)
    clues = look_at_site(site(), page)
    assert clues.found == {"header": [("server", "swifty")], "cookie": [("a", "a=1=2; Path=/"), ("b", " b ")], "address": [(None, "https://www.example.com/")], "title": [(None, "Home")],
                           "icon": [(None, "md5:m"), (None, "mmh3:0")], "certificate subject": [(None, "CN=a")], "certificate issuer": [(None, "CN=b")]}
    assert clues.page is page and clues.notes == []
    bare = look_at_site(site(title=None, page=None, icon_md5=None, icon_mmh3=None, subject=None, issuer=None), None)
    assert not any(bare.found[where] for where in ("title", "icon", "certificate subject", "certificate issuer")) and bare.notes == []


def test_a_firewalls_page_says_nothing_about_the_site():
    # decision TC8
    clues = look_at_site(site(firewall="Akamai"), look_at_page(PAGE, URL))
    assert set(clues.found) == {"header", "cookie"} and clues.page is None and clues.notes == ["Akamai answered in its place: only its headers and cookies were looked at"]


def test_a_certificate_belongs_to_the_address_that_was_asked():
    clues = look_at_site(site(url="https://other.example.com/"), None)
    assert "certificate subject" not in clues.found and "certificate issuer" not in clues.found and clues.found["header"]


def test_what_is_missing_is_said():
    assert look_at_site(site(), None).notes == ["its page wasn't kept: only the rest was looked at"]
    deep = look_at_page(b"<div>" * (DEEPEST + 1), URL)
    assert look_at_site(site(), deep).notes == deep.notes != []


def test_the_host_in_an_address():
    assert (host_of("https://WWW.example.com:8443/a"), host_of("http://["), host_of("nothing")) == ("www.example.com", None, None)
