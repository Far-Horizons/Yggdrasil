import pytest
from Seshat.SeshatFound import Found
from Seshat.SeshatReader import CSS, JSON, PAGE, PLAIN, SCRIPT, XML, Text, kind_of, read, read_as_text
from Seshat.SeshatResults import ADDRESS, CALL, DATA, FILE, LINK, NAME, TEXT

DOMAINS, URL = ("example.com",), "https://www.example.com/a"


@pytest.mark.parametrize("content_type, url, body, kind", [
    ("text/html; charset=utf-8", "/", b"", PAGE), ("application/xhtml+xml", "/", b"", PAGE), ("application/javascript", "/x", b"a()", SCRIPT), ("text/ecmascript", "/x", b"a()", SCRIPT),
    ("application/javascript", "/x.js", b"\n<!doctype html><p>", PAGE), ("application/manifest+json", "/", b"", JSON), ("text/css", "/", b"", CSS), ("application/rss+xml", "/", b"", XML), ("image/svg+xml", "/", b"", XML),
    ("image/png", "/x.js", b"<html>", None), ("font/woff2", "/", b"", None), ("application/pdf", "/", b"", None), ("application/octet-stream", "/", b"GIF\x00", None), ("application/octet-stream", "/x.mjs?v=1", b"a()", SCRIPT),
    ("", "/", b"<!-- x --> <!DOCTYPE HTML>", PAGE), ("text/plain", "/", b"<html lang=en>", PAGE), ("text/plain", "/", b"<?xml version='1.0'?>", XML), ("", "/", b"\xef\xbb\xbf<html>", PAGE), ("", "/", ' {"a": 1}'.encode("utf-16"), JSON),
    ("text/plain", "/robots.txt", b"User-agent: *", PLAIN), ("", "/app.JS", b"a()", SCRIPT), ("", "/x.css", b"a {}", CSS), ("text/plain", "/app.js.map", b"{}", JSON), ("", "/", b"[1]", JSON), ("", "/", b"", PLAIN),
])
def test_what_kind_of_text_it_is(content_type, url, body, kind):
    assert kind_of(Text("https://www.example.com" + url, body, content_type)) == kind


def test_an_address_that_isnt_one():
    assert kind_of(Text("http://[", b"a")) == PLAIN


@pytest.mark.parametrize("content_type, body, one", [
    ("text/html", b'<a href="/x">', Found(ADDRESS, "/x", LINK, URL)), ("text/javascript", b'fetch("/x")', Found(ADDRESS, "/x", CALL, None)), ("text/javascript", b'import "/x"', Found(ADDRESS, "/x", FILE, URL)),
    ("application/json", b'{"a": "/x"}', Found(ADDRESS, "/x", DATA, URL)), ("application/json", b'{"a": "/x", "b": ', Found(ADDRESS, "/x", TEXT, URL)), ("text/css", b"a { b: url(/x) }", Found(ADDRESS, "/x", FILE, URL)),
    ("text/xml", b"<a>https://example.com/x</a>", Found(ADDRESS, "https://example.com/x", DATA, URL)), ("text/plain", b"db.example.com", Found(NAME, "db.example.com", TEXT)),
])
def test_every_kind_has_its_reader(content_type, body, one):
    assert one in read(Text(URL, body, content_type), DOMAINS)


def test_nothing_twice_nothing_from_a_picture_and_the_right_letters():
    assert read(Text(URL, b'<a href="/x"></a><a href="/x"></a>', "text/html"), DOMAINS) == [Found(ADDRESS, "/x", LINK, URL)]
    assert read(Text(URL, b"db.example.com", "image/png"), DOMAINS) == [] == read_as_text(Text(URL, b"db.example.com", "image/png"), DOMAINS)
    assert read(Text(URL, '<a href="/é">'.encode("latin-1"), "text/html", "latin-1"), DOMAINS)[0].written == "/é"


def test_only_as_text():
    assert read_as_text(Text(URL, b"fetch('/x')", "text/javascript"), DOMAINS) == [Found(ADDRESS, "/x", TEXT, None)]
    assert read_as_text(Text(URL, b"<a href='/x'>", "text/html"), DOMAINS) == [Found(ADDRESS, "/x", TEXT, URL)]


def test_what_a_page_wanted_to_send():
    one = Found(ADDRESS, URL, "wanted", URL, "POST", ("a",))
    assert read(Text(URL, b'{"a": "db.example.com"}', "text/html", unsent="POST"), DOMAINS) == [one]
    # also when it can't be read as it should: a value is never searched
    assert read_as_text(Text(URL, b'{"a": "db.example.com"}', "text/html", unsent="POST"), DOMAINS) == [Found(ADDRESS, URL, "wanted", URL, "POST")]
