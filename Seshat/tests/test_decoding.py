import pytest
from Seshat.SeshatDecoding import decoded, without_entities, without_escapes, without_percents


@pytest.mark.parametrize("text, meant", [
    (r"https:\/\/a.example.com\/x", "https://a.example.com/x"), (r"\u002fapi\x2Fv1\u{2f}x", "/api/v1/x"), (r"\\u002Flogin", "/login"), (r"\\\/a", "/a"), (r"a\"b", 'a"b'),
    (r"\nwww.example.com", " www.example.com"), (r"\\twww", " www"), (r"some\x2dhelp.example.com", "some-help.example.com"), (r"\u0000a\ud83d", " a "), ("nothing here", "nothing here"), (r"\w+", r"\w+"),
    (r"\u{fffff}", "\U000fffff"), (r"\n1", r"\n1"),
])
def test_backslashes(text, meant):
    assert without_escapes(text) == meant


def test_a_number_that_is_no_character_doesnt_end_anything():
    assert without_escapes(r"a\u{110000}b") == r"a b"       # there is no such character


@pytest.mark.parametrize("text, meant", [("%2Flogin", "/login"), ("%252Flogin", "/login"), ("%25252525252F", "%2F"), ("%2525252525252F", "%252F"), ("100%", "100%"), ("%ff", "\ufffd")])
def test_percents_are_undone_as_often_as_they_were_put_in(text, meant):
    assert without_percents(text) == meant


def test_entities():
    assert without_entities("&#x2F;a&amp;b=1&quot;") == '/a&b=1"' and without_entities("a") == "a"


@pytest.mark.parametrize("body, encoding, text", [
    ("é".encode(), "utf-8", "é"), ("é".encode("latin-1"), "latin-1", "é"), (b"\xff\xfe" + "é".encode("utf-16-le"), "utf-8", "é"), (b"\xfe\xff" + "é".encode("utf-16-be"), "utf-8", "é"),
    (b"a", "no-such-thing", "a"), (b"a", "hex", "a"), (b"a\xff", "utf-8", "a\ufffd"),
])
def test_bytes_become_text(body, encoding, text):
    assert decoded(body, encoding).lstrip("\ufeff") == text
