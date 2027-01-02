import time
import pytest
from Seshat.SeshatFound import Found
from Seshat.SeshatResults import ADDRESS, COMMENT, NAME, TEXT
from Seshat.SeshatText import LONGEST, addresses_in, is_a_path, is_whole, names_in, search, trimmed

DOMAINS = ("example.com",)


@pytest.mark.parametrize("text, names", [
    ("see db.Example.com, and example.com.", ["db.example.com", "example.com"]), ("badexample.com", []), ("example.com.au", []), ("example.community", []), ("example.com-x", []),
    ("*.dev.example.com", ["dev.example.com"]), ("user@mail.example.com", ["mail.example.com"]), ("...example.com", ["example.com"]), ("a..example.com", []), ("a_b.example.com", ["a_b.example.com"]),
    ("a.example.com a.example.com b.example.com", ["a.example.com", "b.example.com"]), ("-x.example.com", ["x.example.com"]), ("example.com.", ["example.com"]), ("", []),
])
def test_names_below_our_domains(text, names):
    assert names_in(text, DOMAINS) == names


def test_names_of_several_domains():
    assert names_in("a.example.net b.example.com c.example.org", ("example.com", "example.net")) == ["b.example.com", "a.example.net"]


@pytest.mark.parametrize("text, addresses", [
    ("go to https://a.example.com/x?y=1#z.", ["https://a.example.com/x?y=1#z"]), ("(http://a.example.com/a_(b))", ["http://a.example.com/a_(b)"]), ("WSS://a.example.com/live", ["WSS://a.example.com/live"]),
    ('"https://a.example.com/x"', ["https://a.example.com/x"]), ("<https://a.example.com/>", ["https://a.example.com/"]), ("https://", []), ("ftp://a.example.com/", []),
    ("/login?next=https%3A%2F%2Fb.example.com%2Fhome%3Fa%3D1&x=2", ["https://b.example.com/home?a=1"]), ("u=https%253A%252F%252Fb.example.com%252Fhome", ["https://b.example.com/home"]),
    ("`https://a.example.com/u/${user.id}/x`", ["https://a.example.com/u/{}/x"]), ("https://a.example.com/x, https://a.example.com/x", ["https://a.example.com/x"]),
])
def test_addresses(text, addresses):
    assert addresses_in(text) == addresses


def test_what_is_too_long_isnt_an_address():
    fits = "https://a.example.com/" + "x" * (LONGEST - 22)
    assert addresses_in(fits) == [fits] and addresses_in(fits + "x") == []
    assert is_whole(fits) and not is_whole(fits + "x")
    assert is_a_path("/" + "x" * (LONGEST - 1)) and not is_a_path("/" + "x" * LONGEST)


def test_an_end_that_belongs_to_the_sentence():
    assert [trimmed(one) for one in ("a).", "a(b)", "a]}", "a?!", "a/{id}", "")] == ["a", "a(b)", "a", "a", "a/{id}", ""]


@pytest.mark.parametrize("text, answer", [("/api/v1", True), ("/a?b=1&c[]=2", True), ("/users/{}", True), ("/", False), ("//cdn.example.com", False), ("/*", False), ("/{}", False), ("/-/", False), ("api/v1", False),
                                          ("/a b", False), ("/a\n", False), ("", False), ("/mXZM5UwlQ==", True)])
def test_what_can_be_a_path(text, answer):
    assert is_a_path(text) is answer


@pytest.mark.parametrize("text, answer", [("https://a.example.com/x", True), ("//a.example.com/x", True), ("//a.example.com:8443?x", True), ("//a.example.com", True), ("//x", False), ("// a comment.", False), ("/a", False),
                                          ("see https://a.example.com", False), ("//{}.example.com/x", True)])
def test_what_is_a_whole_address(text, answer):
    assert is_whole(text) is answer


def test_searching_undoes_everything_first():
    found = search(r'x="https:\/\/a.example.com\/x" u002f \u002fdev.example.com %2Flogin.example.com', DOMAINS, COMMENT, "https://b.example.com/")
    assert found == [Found(ADDRESS, "https://a.example.com/x", COMMENT, "https://b.example.com/"), *(Found(NAME, name, COMMENT) for name in ("a.example.com", "dev.example.com", "login.example.com"))]


def test_paths_only_when_asked_and_between_quotes():
    text = "a('/api/x'), `/u/${id}`, \"/y\", '/z\", / 2 /, '//cdn'"
    assert search(text, DOMAINS) == []
    assert [one.written for one in search(text, DOMAINS, paths=True)] == ["/api/x", "/u/{}", "/y"]
    assert search("'/a'", DOMAINS, paths=True) == [Found(ADDRESS, "/a", TEXT, None)]


@pytest.mark.parametrize("trap", ["example.com" * 90_000, "a." * 500_000 + "example.com", "https://" * 125_000, "'/" * 500_000, "${" * 500_000, "https%3a" * 125_000, "\\" * 1_000_000, "(" * 500_000 + "https://a" + ")" * 500_000, "%25" * 333_000])
def test_a_text_made_to_choke_a_reader_takes_no_time(trap):
    began = time.monotonic()
    search(trap, DOMAINS, paths=True)
    assert time.monotonic() - began < 3
