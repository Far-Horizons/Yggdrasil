import pytest
from Seshat.SeshatFound import Found
from Seshat.SeshatPage import read_page
from Seshat.SeshatResults import ADDRESS, CALL, COMMENT, DATA, FILE, FORM, LINK, NAME, REDIRECT, SENDS, TEXT

DOMAINS, URL = ("example.com",), "https://www.example.com/shop/start"


def page(html, url=URL):
    """What was found, and the scripts that were handed on."""
    scripts = []
    found = read_page(html, url, DOMAINS, lambda text, domains, base: scripts.append((text, base)) or [Found(ADDRESS, "/from-script", CALL, base)])
    return found, scripts


def written(html, found_as):
    return [one.written for one in page(html)[0] if one.found_as == found_as]


def test_links():
    html = '<a href="/a">x</a><a href=" b?c=1&amp;d=2 ">x</a><map><area href="/c"></map><link rel="canonical" href="/d"><link rel="Next prefetch" href="/e">'
    assert page(html)[0][:5] == [Found(ADDRESS, address, LINK, URL) for address in ("/a", "b?c=1&d=2", "/c", "/d", "/e")]


@pytest.mark.parametrize("address", ["#top", "", "mailto:a@example.org", "tel:1", "JavaScript:go()", "data:text/html,x", "about:blank"])
def test_what_leads_to_no_address(address):
    assert written(f'<a href="{address}">x</a><img src="{address}">', LINK) == [] and written(f'<img src="{address}">', FILE) == []


@pytest.mark.parametrize("content, to", [("0;url=/next", "/next"), ("5; URL='/next'", "/next"), ("0; /next", "/next"), ("0,url=/next", "/next"), ("30", None), ("1.5", None)])
def test_a_page_that_sends_on(content, to):
    assert written(f'<meta http-equiv="Refresh" content="{content}">', REDIRECT) == ([to] if to else [])


def test_what_a_page_loads():
    html = """<script src="/a.js"></script><link rel="stylesheet" href="b.css"><img src="/c.png" srcset="/c1.png 1x, /c2,w.png 2x"><iframe src="https://pay.example.net/f"></iframe><video poster="/p.jpg"><source src="/v.mp4"></video>
              <object data="/o.swf"></object><svg><use href="/i.svg#x"></use></svg><link rel="icon" href="/f.ico">"""
    assert sorted(written(html, FILE)) == sorted(["/a.js", "b.css", "/c.png", "/c1.png", "/c2,w.png", "https://pay.example.net/f", "/p.jpg", "/v.mp4", "/o.swf", "/i.svg#x", "/f.ico"])


def test_a_form_and_its_fields():
    html = """<form id="f" method="post" action="/login"><input name="user"><input name="user"><input type="submit"><select name="lang"></select><textarea name="note"></textarea><button name="go" formaction="/other" formmethod="get"></button></form>
              <input name="outside" form="f"><input name="nobody">"""
    fields = ("user", "lang", "note", "go", "outside")
    assert [one for one in page(html)[0] if one.what == FORM] == [Found(FORM, "/login", SENDS, URL, "POST", fields), Found(FORM, "/other", SENDS, URL, "GET", fields)]


def test_a_form_without_anything_goes_to_its_own_page():
    assert [one for one in page('<base href="/app/"><form><input name="q"></form>')[0] if one.what == FORM] == [Found(FORM, URL, SENDS, "https://www.example.com/app/", "GET", ("q",))]
    assert written('<form action="javascript:void(0)"></form>', SENDS) == []


def test_another_base():
    found, scripts = page('<base href="/app/"><a href="x">x</a><script>go()</script>')
    assert Found(ADDRESS, "x", LINK, "https://www.example.com/app/") in found and scripts == [("go()", "https://www.example.com/app/")]
    assert page('<base href="http://["><a href="x">x</a>')[0][0].base == URL


def test_scripts_are_handed_on_with_the_ones_in_tags():
    found, scripts = page('<script>a()</script><script type="module">b()</script><script type="text/javascript; charset=utf-8">c()</script><script> </script><a onclick="d()" href="javascript:e()">x</a><p onclick="d()">')
    assert [text for text, _ in scripts] == ["a()", "b()", "c()", "d()", "e()"] and Found(ADDRESS, "/from-script", CALL, URL) in found


def test_json_in_a_page_and_what_isnt():
    html = '<script type="application/ld+json">{"url": "/about"}</script><script type="application/json">broken api.example.com</script>'
    found, scripts = page(html)
    assert Found(ADDRESS, "/about", DATA, URL) in found and Found(NAME, "api.example.com", TEXT) in found and scripts == []


def test_a_template_is_a_page_too():
    assert written('<script type="text/ng-template"><a href="/in-template">x</a><form action="/f"></form></script>', LINK) == ["/in-template"]
    deep = "<a href='/deep'>x</a>"
    for _ in range(4):
        deep = f'<script type="text/html">{deep.replace("</script>", "&lt;/script>")}</script>'
    page(deep)              # ends


def test_values_for_a_pages_own_scripts():
    html = '<div data-url="/api/orders" data-n="5" data-host="https://api.example.com/x" hx-post="/save" data-hx-get="/more" ng-href="/x/{{id}}" title="/not"></div>'
    assert [(one.written, one.found_as, one.method) for one in page(html)[0] if one.found_as in (DATA, CALL)] == [
        ("/api/orders", DATA, None), ("https://api.example.com/x", DATA, None), ("/save", CALL, "POST"), ("/more", CALL, "GET"), ("/x/{{id}}", DATA, None)]


def test_a_comment_keeps_what_was_switched_off():
    html = '<!-- <a href="/old-admin">x</a><form method=post action="/old"><input name=a></form> see wiki.example.com --><p>'
    found = page(html)[0]
    assert [one for one in found if one.found_as == COMMENT] == [Found(ADDRESS, "/old-admin", COMMENT, URL), Found(FORM, "/old", COMMENT, URL, "POST", ("a",)), Found(NAME, "wiki.example.com", COMMENT)]
    assert Found(ADDRESS, "/open-end", COMMENT, URL) in page('<!-- <a href="/open-end">')[0]


def test_styles_and_the_words_on_a_page():
    found = page('<style>a { background: url(/bg.png) }</style><p>Mail to help.example.com or https:&#x2F;&#x2F;docs.example.com/x</p><meta property="og:url" content="https://www.example.com/og">')[0]
    assert {Found(ADDRESS, "/bg.png", FILE, URL), Found(NAME, "help.example.com", TEXT), Found(ADDRESS, "https://docs.example.com/x", TEXT, URL), Found(ADDRESS, "https://www.example.com/og", DATA, URL)} <= set(found)


@pytest.mark.parametrize("html", ["", "   ", "no page at all", "<", "<a href", "<form><form><form>", "\x00\x01"])
def test_what_is_hardly_a_page(html):
    page(html)
