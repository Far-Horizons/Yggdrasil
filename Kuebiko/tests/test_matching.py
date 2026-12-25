import pytest
from Kuebiko import KuebikoMatching
from Kuebiko.KuebikoClues import look_at_page, look_at_site
from Kuebiko.KuebikoMatching import Matcher
from Kuebiko.KuebikoResults import PLACES, Sign, WebSite
from Kuebiko.KuebikoSignatures import Clue, Signature
from Kuebiko.KuebikoWebappanalyzer import clue

URL = "https://www.example.com/"


def cookie(name, pattern=""):
    # as webappanalyzer's reader makes it: that one says when a name is a pattern
    return clue("cookie", name, pattern)


def matcher(*clues):
    # each clue is a signature of its own: P0, P1, ...
    return Matcher([Signature(f"P{place}", "made up", (clue,)) for place, clue in enumerate(clues)])


def site(**more):
    return look_at_site(WebSite(**({"name": "www.example.com", "asked": URL, "url": URL, "status": 200} | more)), None)


def on_site(clue, **more):
    return [(hit.sign.name, hit.sign.found, hit.version) for hit in matcher(clue).on_site(site(**more))]


def on_page(clue, html):
    return [(hit.sign.name, hit.sign.found, hit.version) for hit in matcher(clue).on_page(look_at_page(html.encode(), URL))]


@pytest.mark.parametrize("clue, more, hits", [
    (Clue("header", "Server", "swifty/([\\d.]+)", "\\1"), {"headers": (("server", "Swifty/1.2 (x)"),)}, [("server", "Swifty/1.2 (x)", "1.2")]),
    (Clue("header", "server", "swifty"), {"headers": (("x-other", "swifty"),)}, []), (Clue("header", "x-a"), {"headers": (("x-a", ""),)}, [("x-a", "", "")]),
    (Clue("header", "x-a", version="4"), {"headers": (("x-a", "b"),)}, [("x-a", "b", "4")]),
    (Clue("header", "server", "^mod_a/(\\S+)$", "\\1", pieces=True), {"headers": (("server", "Apache/2 mod_a/1.5 mod_b/3"),)}, [("server", "Apache/2 mod_a/1.5 mod_b/3", "1.5")]),
    (Clue("header", "server", "^mod_a/(\\S+)$", "\\1"), {"headers": (("server", "Apache/2 mod_a/1.5"),)}, []),
    (Clue("cookie", "RULERID"), {"cookies": ("rulerid=secret; Path=/",)}, [("rulerid", "", "")]),       # the value isn't written down
    (Clue("cookie", "a", "^x$"), {"cookies": ("a=x; Path=/",)}, [("a", "", "")]), (Clue("cookie", "a", "path"), {"cookies": ("a=x; Path=/",)}, []), (Clue("cookie", "a", "^b=c$"), {"cookies": ("a=b=c",)}, [("a", "", "")]),
    (Clue("cookie", None, "^a=.*httponly"), {"cookies": ("a=x; HttpOnly",)}, [("a", "", "")]),
    (cookie("sess[a-f0-9]{4}"), {"cookies": ("SESSab12=x",)}, [("SESSab12", "", "")]), (cookie("sess[a-f0-9]{4}"), {"cookies": ("mysessab12=x",)}, []),
    (cookie("_ga_*"), {"cookies": ("_ga_XY=1",)}, [("_ga_XY", "", "")]), (cookie("board[last]"), {"cookies": ("board[last]=1",)}, [("board[last]", "", "")]),
    (cookie("a|b", "^1$"), {"cookies": ("b=2", "a=1")}, [("a", "", "")]),
    (Clue("cookie", "a.c"), {"cookies": ("abc=1",)}, []),
    (Clue("title", None, "^Gatekeeper"), {"title": "Gatekeeper 5"}, [(None, "Gatekeeper 5", "")]), (Clue("address", None, "\\.rl$"), {"url": URL + "a.rl"}, [(None, URL + "a.rl", "")]),
    (Clue("icon", None, "md5:abc"), {"icon_md5": "abc"}, [(None, "md5:abc", "")]), (Clue("icon", None, "mmh3:-5"), {"icon_mmh3": -5}, [(None, "mmh3:-5", "")]), (Clue("icon", None, "mmh3:5"), {"icon_mmh3": 55}, []),
    (Clue("certificate subject", None, "CN=box"), {"subject": "CN=box"}, [(None, "CN=box", "")]), (Clue("certificate issuer", None, "O=Acme"), {"issuer": "O=Acme"}, [(None, "O=Acme", "")]),
    (Clue("certificate issuer", None, "O=Acme"), {"subject": "O=Acme"}, []),
])
def test_on_a_site(clue, more, hits):
    assert on_site(clue, **more) == hits


@pytest.mark.parametrize("clue, html, hits", [
    (Clue("script", None, "/js/a-([\\d.]+)\\.js", "\\1"), "<script src=/js/a-1.2.js></script>", [(None, URL + "js/a-1.2.js", "1.2")]),
    (Clue("inline script", None, "var ruler = '([^']+)'", "\\1"), "<script>x; var ruler = '4'; y</script>", [(None, "var ruler = '4'", "4")]), (Clue("style", None, "\\.pm-"), "<style>.pm-x{}</style>", [(None, ".pm-", "")]),
    (Clue("html", None, "<!-- made\\s+by (\\w+)"), "<!-- made\n by hand -->", [(None, "<!-- made by hand", "")]), (Clue("text", None, "powered by x"), "<p>Powered <b>by</b> X</p>", [(None, "Powered by X", "")]),
    (Clue("text", None, "powered"), "<script>powered</script>", []),
    (Clue("meta", "generator", "^PM ([\\d.]+)", "\\1"), "<meta name=Generator content='PM 6.1'>", [("generator", "PM 6.1", "6.1")]), (Clue("meta", "generator"), "<meta name=other content=x>", []),
    (Clue("element", "a[href*='pm']"), "<a href=/pm>", [("a[href*='pm']", "", "")]), (Clue("element", ".gone"), "<a>", []), (Clue("element", "a["), "<a>", []),
    (Clue("element", "p", "v(\\d)", "\\1"), "<p>no</p><p>is v3 now</p>", [("p", "v3", "3")]), (Clue("element", "p", "v(\\d)"), "<p>no</p>", []),
    (Clue("element", "link", "v=(\\d)", "\\1", attribute="href"), "<link rel=x><link href=/a?v=2>", [("link", "v=2", "2")]), (Clue("element", "link", attribute="href"), "<link rel=x>", []),
    (Clue("element", "link", attribute="href", version="8"), "<link href=/a>", [("link", "/a", "8")]),
    # a pattern only Python's own engine can run isn't tried on a whole page
    (Clue("html", None, "a(?!b)"), "a", []), (Clue("script", None, "a(?!b)"), "<script src=a>", [(None, URL + "a", "")]),
])
def test_on_a_page(clue, html, hits):
    assert on_page(clue, html) == hits


def test_every_place_is_looked_at():
    # a place that is added has to get a line above as well
    import Kuebiko.tests.test_matching as this
    tried = {parameters[0].where for test in (this.test_on_a_site, this.test_on_a_page) for mark in test.pytestmark for parameters in mark.args[1]}
    assert tried == set(PLACES)


def test_a_sign_says_which_signature_list_and_how_certain():
    found = Matcher([Signature("A", "one", (Clue("title", None, "x"),)), Signature("B", "two", (Clue("title", None, "y"), Clue("title", None, "x", certainty=30)))]).on_site(site(title="x"))
    assert [(hit.signature, hit.sign) for hit in found] == [(0, Sign("title", None, "x", "one")), (1, Sign("title", None, "x", "two", 30))]


def test_what_is_found_is_short_and_safe_to_show():
    [(_, found, _)] = on_site(Clue("header", "x-a", "x"), headers=(("x-a", "x\x1b[31m \n y" + "z" * 500),))
    assert found.startswith("x[31m yzz") and len(found) == 200


def test_half_a_character_in_a_header_a_cookie_and_an_attribute():
    assert on_site(Clue("header", "x-a", "b"), headers=(("x-a", "\ud800b"),)) == [("x-a", "?b", "")]
    assert on_site(cookie("a|b"), cookies=("\ud800=1", "b=1")) == [("b", "", "")]


def test_clues_that_cant_be_used_are_said_and_the_others_work():
    found = matcher(Clue("title", None, "("), cookie("a["), Clue("title", None, "x"))
    assert [one.split(":")[0] for one in found.refused] == ["made up, P0", "made up, P1"] and [hit.signature for hit in found.on_site(site(title="x"))] == [2]


def test_a_text_that_comes_back_isnt_looked_at_twice(monkeypatch):
    monkeypatch.setattr(KuebikoMatching, "MOST_REMEMBERED", 3)
    one, looked = matcher(Clue("title", None, "x")), []
    look = one._look
    monkeypatch.setattr(one, "_look", lambda *key: looked.append(key) or look(*key))
    for _ in range(3):
        assert len(one.on_site(site(title="x"))) == 1
    assert len(looked) == 2                 # its title and its address
    long = "x" * (KuebikoMatching.REMEMBERED_TEXT + 1)
    one.on_site(site(title=long))
    assert not any(long in key for key in one._remembered)
    for number in range(9):
        one.on_site(site(title=str(number)))
    assert len(one._remembered) <= 3
