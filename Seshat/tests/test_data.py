import json
from Seshat.SeshatData import read_css, read_json, read_xml
from Seshat.SeshatFound import Found
from Seshat.SeshatResults import ADDRESS, DATA, FILE, NAME, TEXT

DOMAINS, BASE = ("example.com",), "https://www.example.com/a/"


def test_json():
    data = {"api": "https://api.example.com/v1", "next": "/orders?page=2", "deep": [{"host": "db.example.com"}, {"cdn": "cdn.example.net"}], "text": "ask help.example.com for it", "version": "1.2.3", "ip": "192.0.2.1",
            "file": "logo.png", "n": 5, "paths": {"/users/{id}": {}}, "empty": "", "kind": "text/html"}
    found = read_json(json.dumps(data), DOMAINS, BASE)
    assert set(found) == {Found(ADDRESS, "https://api.example.com/v1", DATA, BASE), Found(ADDRESS, "/orders?page=2", DATA, BASE), Found(NAME, "db.example.com", DATA), Found(NAME, "cdn.example.net", DATA),
                          Found(NAME, "help.example.com", DATA), Found(ADDRESS, "/users/{id}", DATA, BASE)}


def test_an_address_in_a_value_that_is_an_address():
    assert read_json('["https://a.example.com/go?to=https%3A%2F%2Fb.example.com%2Fx"]', DOMAINS, BASE) == [
        Found(ADDRESS, "https://a.example.com/go?to=https%3A%2F%2Fb.example.com%2Fx", DATA, BASE), Found(ADDRESS, "https://b.example.com/x", DATA, BASE)]


def test_what_isnt_json():
    assert read_json("{a: 1}", DOMAINS, BASE) is None and read_json("[" * 200_000, DOMAINS, BASE) is None
    assert read_json("3", DOMAINS, BASE) == []


def test_css():
    css = """@import "base.css"; @import url('theme.css'); a { background: url( "/img/a.png" ) } b { src: url(../f.woff2) } /* url(old.png) */ c { background: url(data:image/png;base64,AA) url(#x) url() }"""
    assert read_css(css, DOMAINS, BASE) == [Found(ADDRESS, file, FILE, BASE) for file in ("base.css", "theme.css", "/img/a.png", "../f.woff2")]
    assert read_css("/* made by build.example.com */", DOMAINS, BASE) == [Found(NAME, "build.example.com", TEXT)]


def test_xml():
    xml = '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas" xmlns:x=\'http://www.w3.org/1999\'><loc>https://www.example.com/a?b=1&amp;c=2</loc><host>files.example.com</host></urlset>'
    assert read_xml(xml, DOMAINS, BASE) == [Found(ADDRESS, "https://www.example.com/a?b=1&c=2", DATA, BASE), Found(NAME, "www.example.com", DATA), Found(NAME, "files.example.com", DATA)]
