import time
import pytest
from Seshat.SeshatFound import Found
from Seshat.SeshatResults import ADDRESS, CALL, COMMENT, DATA, FILE, LINK, NAME, ROUTE, TEXT
from Seshat.SeshatScript import read_script

DOMAINS, PAGE, OWN = ("example.com",), "https://www.example.com/start", "https://cdn.example.net/app.js"


def found(script, base=PAGE, own=None):
    return read_script(script, DOMAINS, base, own)


def only(script):
    """The one address in it: (written, how, method, parameters)."""
    [one] = [one for one in found(script) if one.what == ADDRESS]
    return one.written, one.found_as, one.method, one.parameters


@pytest.mark.parametrize("script, written", [
    ('x("/orders/" + id + "/lines")', "/orders/{}/lines"), ("x(`/orders/${order.id}/lines?a=${b}`)", "/orders/{}/lines?a={}"), ('x("/orders/".concat(id, "/lines"))', "/orders/{}/lines"),
    ('x("https://" + host + "/a")', "https://{}/a"), ('x(base + "/users/" + a + b)', "{}/users/{}"), ('x("/a" + ("/b" + "/c"))', "/a/b/c"), ("x('\\u002fa\\x2Fb')", "/a/b"), ('x(`/a${""}/b`)', "/a/b"),
    ('const API = "/api/v1"; x(API + "/users")', "/api/v1/users"), ('x(a.b("/x"))', "/x"), ('x(a ? "/only" : b)', "/only"), ('x(`${base}/a`)', "{}/a"),
])
def test_an_address_in_pieces_is_one(script, written):
    assert [one.written for one in found(script) if one.what == ADDRESS][-1] == written


def test_a_name_that_is_used_again_isnt_known():
    addresses = [one.written for one in found('const API = "/v1"; function x() { const API = z(); y(API + "/users") }')]
    assert addresses == ["/v1", "{}/users"]
    assert "{}/users" in [one.written for one in found('const a = "/v1"; y(a + "/users")')]         # a short name is somebody else's too


@pytest.mark.parametrize("script, how", [
    ('fetch("/x")', (CALL, None, ())), ('fetch("/x", {method: "post", body: JSON.stringify({user: u, password})})', (CALL, "POST", ("user", "password"))),
    ('axios.get("/x", {params: {page: 1}})', (CALL, "GET", ("page",))), ('api.post("/x", {name: a, "last-name": b})', (CALL, "POST", ("name", "last-name"))), ('$.ajax({url: "/x", type: "PUT", data: {a: 1}})', (CALL, "PUT", ("a",))),
    ('r("/x", {data: {id: 1}, returnPromise: !0})', (CALL, None, ("id",))), ('r("/x", {data: e})', (CALL, None, ())), ('q.open("DELETE", "/x", true)', (CALL, "DELETE", ())), ('q.open(m, "/x")', (CALL, None, ())),
    ('window.open("/x")', (TEXT, None, ())), ('navigator.sendBeacon("/x", d)', (CALL, "POST", ())), ('new WebSocket("/x")', (CALL, None, ())), ('new URLSearchParams("/x")', (TEXT, None, ())),
    ('fetch("/x", {body: new URLSearchParams({q: 1})})', (CALL, None, ("q",))), ('fetch("/x", {method: "TEXT"})', (CALL, None, ())), ('fetch(a || "/x")', (CALL, None, ())), ('fetch((b, "/x"))', (CALL, None, ())),
    ('router.push("/x")', (ROUTE, None, ())), ('history.pushState({}, "", "/x")', (ROUTE, None, ())), ('e({path: "/x", component: C})', (ROUTE, None, ())), ('t("/x/:id")', (ROUTE, None, ())),
    ('e("a", {href: "/x"})', (LINK, None, ())), ('location.href = "/x"', (LINK, None, ())), ('window.location = "/x"', (LINK, None, ())), ('img.src = "/x"', (FILE, None, ())), ('y = <a href="/x">b</a>', (LINK, None, ())),
    ('if (p === "/x") go()', (TEXT, None, ())), ('fetch(p === "/x")', (TEXT, None, ())), ('p.indexOf("/x")', (TEXT, None, ())), ('a = "/x"', (TEXT, None, ())), ('e({title: "/x"})', (TEXT, None, ())), ('t("/x", {name: 1})', (TEXT, None, ())),
    ('c({apiUrl: "/x"})', (CALL, None, ())), ('c({get: "/x"})', (CALL, None, ())), ('c({delete: "/x"})', (TEXT, None, ())), ('importScripts("/x")', (FILE, None, ())), ('new Worker("/x")', (FILE, None, ())), ('fetch("/x", {body: "a=1"})', (CALL, None, ())),
])
def test_how_it_is_used(script, how):
    written, *rest = only(script)
    assert written.split("/:")[0] == "/x" and tuple(rest) == how


def test_an_address_without_a_slash_in_front_only_when_it_is_asked_for():
    assert only('r("ingredients/" + e + "/sync", {data: e})') == ("ingredients/{}/sync", CALL, None, ())
    assert found('a("ingredients/sync")') == [] and found('fetch("text/plain")') == [] and found('x.setData("application/json", {data: 1})') == []


def test_what_it_loads_is_about_the_script_itself_and_the_rest_about_the_page():
    script = 'import a from "./a.js"; const b = import("../b.js"); fetch("/x");\n//# sourceMappingURL=app.js.map'
    assert set(found(script, None, OWN)) == {Found(ADDRESS, "app.js.map", FILE, OWN), Found(ADDRESS, "./a.js", FILE, OWN), Found(ADDRESS, "../b.js", FILE, OWN), Found(ADDRESS, "/x", CALL, None)}
    assert Found(ADDRESS, "./a.js", FILE, PAGE) in found('import "./a.js"')
    # a picture is the page's, wherever the script came from
    assert found('import "/lib.js"; img.src = "/a.png"; new Worker("/w.js")', None, OWN) == [Found(ADDRESS, "/lib.js", FILE, OWN), Found(ADDRESS, "/a.png", FILE, None), Found(ADDRESS, "/w.js", FILE, None)]
    assert found("//# sourceMappingURL=data:application/json;base64,AA") == []


def test_texts_with_something_in_them():
    assert Found(ADDRESS, "/in", DATA, PAGE) in found("""x = JSON.parse('{"next": "/in"}')""")
    assert Found(ADDRESS, "/old", TEXT, PAGE) in found("""x = '<a href="/old">b</a>'""")
    assert Found(ADDRESS, "https://docs.example.com/a", TEXT, PAGE) in found('x = "see https://docs.example.com/a for more"')
    assert Found(ADDRESS, "https://b.example.com/x", TEXT, PAGE) in found('go("/login?next=https%3A%2F%2Fb.example.com%2Fx")')
    assert found('x = "a / b or c"') == [] and found('x = "data:image/png;base64,AA/BB"') == []


def test_comments_and_names():
    assert found('// see wiki.example.com\n/* https://old.example.com/x */ a("db.example.com")') == [Found(NAME, "wiki.example.com", COMMENT), Found(ADDRESS, "https://old.example.com/x", COMMENT, PAGE),
                                                                                                         Found(NAME, "old.example.com", COMMENT), *(Found(NAME, name, TEXT) for name in ("wiki.example.com", "old.example.com", "db.example.com"))]
    assert Found(NAME, "hidden.example.com", TEXT) in found('x = "to=%2Fhidden.example.com"')
    assert found(r'x = "https%3A%2F%2Flogin" + "\x2fapp.example.com"')[-1] == Found(NAME, "app.example.com", TEXT)


def test_what_a_format_is_called_isnt_a_place():
    assert found('d.createElementNS("http://www.w3.org/2000/svg", "svg")') == []


@pytest.mark.parametrize("script", ["", "}{", "a(", '"', "`${", "x = ", "fetch()", "new X", "fetch(...a)", '"/a" + ', "a.concat()", "`/a${}/b`", "é = '/ü'", "({get: '/x'}"])
def test_what_is_hardly_a_script(script):
    found(script)


def test_thousands_of_pieces():
    assert only("x(" + '"/a" + ' * 300 + '"/b")')[0] == "/a" * 300 + "/b"
    # no address as a whole: its beginnings aren't worked out one by one. Ten times as many is for the box: the parser's own search gets slow then
    began = time.monotonic()
    found("x(" + '"/a" + b + ' * 3_000 + '"/b")')
    assert time.monotonic() - began < 3


def test_a_piece_of_what_is_no_address_as_a_whole():
    assert only('say("GET " + "/x" + id)') == ("/x", TEXT, None, ())
    assert only('say("GET " + fetch("/x"))') == ("/x", CALL, None, ())
