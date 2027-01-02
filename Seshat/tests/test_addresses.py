import pytest
from Seshat.SeshatAddresses import Scope, parameters_of, placed, whole
from Seshat.SeshatFound import Found
from Seshat.SeshatResults import ADDRESS, CALL, FORM, HEADER, LINK, NAME, SENDS, TEXT, Mention
from common.path_scope import PathScope

WWW = "https://www.example.com/shop/start?a=1"
OURS = Scope(["*.example.com"], ["*.corp.example.com"], (PathScope(exclude=("*/contact",)),))


@pytest.mark.parametrize("written, meant", [
    ("/api/x", "https://www.example.com/api/x"), ("more", "https://www.example.com/shop/more"), ("../x", "https://www.example.com/x"), ("?b=2", "https://www.example.com/shop/start?b=2"), ("//cdn.example.net/x", "https://cdn.example.net/x"),
    ("HTTPS://WWW.Example.com:443/X#top", "https://www.example.com/X"), ("http://a.example.com:80", "http://a.example.com/"), ("http://a.example.com:8080/", "http://a.example.com:8080/"), ("https://a.example.com./", "https://a.example.com/"),
    ("wss://a.example.com/live", "wss://a.example.com/live"), ("https://user:secret@a.example.com/", "https://a.example.com/"), ("https://[2001:db8::1]:8443/x", "https://[2001:db8::1]:8443/x"), ("/a b", "https://www.example.com/a%20b"),
    ("/u/{}/x", "https://www.example.com/u/{}/x"), ("{}/u/{}", "{}/u/{}"), ("https://{}.example.com/x", "https://{}.example.com/x"), ("#/orders", "https://www.example.com/shop/start?a=1"),
    ("mailto:a@example.com", None), ("intent://x/", None), ("http://[", None), ("http://a.example.com:port/", None), ("https:///x", "https://www.example.com/x"),
])
def test_what_is_meant(written, meant):
    assert whole(WWW, written) == meant


@pytest.mark.parametrize("url, answer", [
    ("https://a.example.com/x", True), ("https://example.com/", False), ("https://a.corp.example.com/", False), ("https://a.example.com/contact", False), ("https://a.example.com/contact?x=1", False), ("https://a.example.com/?x=/contact", True),
    ("https://{}.example.com/", True), ("https://a-{}.example.com/", True), ("https://a.{}.example.com/", True), ("https://{}/x", None), ("https://a.{}/x", None), ("https://{}.corp.example.com/", False), ("https://{}.example.net/", False), ("http://[", False),
])
def test_whether_it_is_in_scope(url, answer):
    assert OURS.has(url) is answer and Scope().has(url) is None


def test_names():
    found = [Found(NAME, name, HEADER) for name in ("a.example.com", "*.dev.example.com", "a.example.net")]
    assert [(one.value, one.in_scope, one.written) for one in placed(found, WWW, [], OURS)] == [("a.example.com", True, None), ("*.dev.example.com", True, None), ("a.example.net", False, None)]
    assert placed(found[:1], WWW, [], Scope())[0].in_scope is None


def test_parameters():
    assert parameters_of("https://a/?b=1&c=&d[]=2&b=3&{}=4&e=%7B&f") == ["b", "c", "d[]", "b", "e", "f"] and parameters_of("https://a/") == []
    assert parameters_of("https://a/?" + "a=1&" * 2_000) == []          # a trap, and not an address anybody made
    [one] = placed([Found(FORM, "/find?lang=en", SENDS, WWW, "POST", ("q", "lang"))], WWW, [], OURS)
    assert one == Mention(FORM, "https://www.example.com/find?lang=en", SENDS, True, "POST", ("lang", "q"), "/find?lang=en")


def test_an_address_in_a_script_is_about_every_page_that_uses_it():
    found = [Found(ADDRESS, "/api", CALL, None, "POST"), Found(ADDRESS, "/lib.js", LINK, "https://cdn.example.net/a.js"), Found(ADDRESS, "{}/x", CALL)]
    pages = ["https://a.example.com/", "https://b.example.com/app", "https://b.example.com/"]
    assert [(one.value, one.in_scope) for one in placed(found, "https://cdn.example.net/a.js", pages, OURS)] == [("https://cdn.example.net/lib.js", False), ("https://a.example.com/api", True), ("https://b.example.com/api", True), ("{}/x", None)]
    assert [one.value for one in placed(found[:1], "https://cdn.example.net/a.js", [], OURS)] == ["https://cdn.example.net/api"]        # nobody knows who uses it


def test_the_same_thing_in_the_strongest_way():
    found = [Found(ADDRESS, "/a?x=1", TEXT, WWW), Found(ADDRESS, "/a?x=1", LINK, WWW), Found(ADDRESS, "https://www.example.com/a?x=1", TEXT, WWW), Found(ADDRESS, "mailto:x", LINK, WWW)]
    assert placed(found, WWW, [], OURS) == [Mention(ADDRESS, "https://www.example.com/a?x=1", LINK, True, None, ("x",), "/a?x=1")]


def test_how_it_was_written_only_when_that_is_something_else():
    assert [one.written for one in placed([Found(ADDRESS, "https://a.example.com/x", LINK, WWW), Found(ADDRESS, "https://A.example.com/y", LINK, WWW)], WWW, [], OURS)] == [None, "https://A.example.com/y"]


def test_another_way_that_says_more_is_kept():
    def told(*found):
        return [(one.found_as, one.method, one.parameters) for one in placed([Found(ADDRESS, "/a", *one) for one in found], WWW, [], OURS)]
    assert told((CALL, WWW, "POST", ("b",)), (LINK, WWW)) == [(LINK, None, ()), (CALL, "POST", ("b",))]
    assert told((CALL, WWW, None, ("b",)), (CALL, WWW, None, ("c",)), (CALL, WWW, None, ("b",))) == [(CALL, None, ("b",)), (CALL, None, ("c",))]
    assert told((CALL, WWW, "POST", ("b",)), (TEXT, WWW, None, ("b",)), (TEXT, WWW, "GET")) == [(CALL, "POST", ("b",)), (TEXT, "GET", ())]
    # a form isn't an address, whatever they have in common
    assert [one.what for one in placed([Found(FORM, "/a", SENDS, WWW, "GET"), Found(ADDRESS, "/a", CALL, WWW, "GET")], WWW, [], OURS)] == [FORM, ADDRESS]
    assert len(placed([Found(ADDRESS, "/a", LINK, WWW), Found(FORM, "/a", SENDS, WWW, "GET")], WWW, [], OURS)) == 2
