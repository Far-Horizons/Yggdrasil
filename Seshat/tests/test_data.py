import json
import pytest
from Seshat.SeshatData import LONGEST_KEY, MOST_NAMES, keys_in, names_sent, read_css, read_json, read_unsent, read_xml
from Seshat.SeshatFound import Found
from Seshat.SeshatResults import ADDRESS, DATA, FILE, NAME, TEXT, WANTED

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


# --- what a page wanted to send ---

MULTIPART = '--x\r\nContent-Disposition: form-data; name="user"\r\n\r\nme\r\n--x\r\nContent-Disposition: form-data; filename="a.txt"; name="file"\r\n\r\nname="inside"\r\n--x--'


@pytest.mark.parametrize("body, content_type, names", [
    ('{"user": "me", "n": 1, "user ": null}', "application/json", ("user", "n", "user ")), ('{"user": {"name": "a", "tags": []}, "items": [{"id": 1}, {"id": 2, "x": {}}], "n": [1, 2]}', "text/plain", ("user.name", "user.tags", "items[].id", "items[].x", "n")),
    ('[{"event": "a"}, {"at": 1}]', "", ("[].event", "[].at")), ("a=1&b=&a=2&c%5B%5D=3", "application/x-www-form-urlencoded;charset=UTF-8", ("a", "b", "c[]")), ("seen=1", "text/plain;charset=UTF-8", ("seen",)),
    (MULTIPART, "multipart/form-data; boundary=x", ("user", "file")), ("just text = nothing", "text/plain", ()), ("", "", ()), ("5", "application/json", ()), ('"a=1"', "", ()), ('{"a": ', "application/json", ()), ("[" * 200_000, "application/json", ()),
    ("PHN2Zz48L3N2Zz4=", "text/plain", ("PHN2Zz48L3N2Zz4",)),
])
def test_the_names_of_what_is_sent(body, content_type, names):
    assert names_sent(body, content_type) == names


def test_keys_that_are_values_and_too_many_of_them():
    assert names_sent(json.dumps({"k" * LONGEST_KEY: 1, "k" * (LONGEST_KEY + 1): 1}), "") == ("k" * LONGEST_KEY,)
    assert len(names_sent(json.dumps({f"k{n}": 1 for n in range(5_000)}), "")) == MOST_NAMES == len(names_sent("&".join(f"k{n}=1" for n in range(5_000)), ""))
    assert keys_in({"a": {"b": {"c": {"d": {"e": {"f": 1}}}}}}) == ["a.b.c.d.e"]


def test_where_it_was_for_and_never_what_it_held():
    assert read_unsent('{"token": "s3cret", "next": "https://x.example.com/"}', "application/json", "https://api.example.com/x", "PUT") == [
        Found(ADDRESS, "https://api.example.com/x", WANTED, "https://api.example.com/x", "PUT", ("token", "next"))]
