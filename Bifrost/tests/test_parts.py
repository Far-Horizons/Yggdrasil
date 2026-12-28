import asyncio
import json
import ssl
import httpx
import pytest
from Bifrost import BifrostConnection, BifrostParts
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostChrome import USER_AGENT
from Bifrost.BifrostHTTP import HttpClient
from Bifrost.BifrostParts import (BUSY, CALL, DOCUMENT, FAILED, FONT, IMAGE, MEDIA, NOT_ALLOWED, OTHER, PING, SCRIPT, SENDS_DATA, STYLE, TOO_LARGE, TOO_MANY_FILES,
                                  Missing, Parts, Wanted)
from Bifrost.BifrostRecord import Record
from Bifrost.BifrostServers import Server, Servers
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallTarget import HTTP
from common.path_scope import PathScope

WWW, CDN = "https://www.example.com/", "https://cdn.provider.org/a.js"


class Web:
    # url -> a Response, an exception, or a function of the request; anything else is a page with "ok"
    def __init__(self, pages=None):
        self.pages, self.asked = pages or {}, []

    async def __call__(self, request):
        self.asked.append(request)
        await asyncio.sleep(0)
        answer = self.pages.get(str(request.url), httpx.Response(200, content=b"ok"))
        answer = answer(request) if callable(answer) else answer
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)

    @property
    def urls(self):
        return [str(request.url) for request in self.asked]


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


def visit(web, *wanted, began=WWW, warnings=None, rules=None, together=False, most_files=50, most_bytes=1000, outside=True, pages=1, clock=None):
    """What one page (or several, one after the other) gets for what it wants. Returns the answers and the last page's PageParts."""
    async def go():
        gate = Gate(Rules(**({"scope": ["*.example.com"], "scope_exclude": ["*.corp.example.com"]} | (rules or {}))), warn=(warnings if warnings is not None else []).append)
        times = clock or Clock()
        servers = Servers({}, lambda: Server(2, 30, 3, times))
        async with HttpClient(gate, timeout=1, stand_in=httpx.MockTransport(web)) as client:
            parts = Parts(client, servers, most_files, most_bytes, outside, times)
            answers = []
            for _ in range(pages):
                page = parts.page(began)
                answers += await asyncio.gather(*map(page.answer, wanted)) if together else [await page.answer(one) for one in wanted]
            page.servers, page.gate = servers, gate
            await parts.close()
            return answers, page
    return asyncio.run(go())


# --- at the target ---

@pytest.mark.parametrize("what", [DOCUMENT, STYLE, SCRIPT, FONT, IMAGE, CALL, OTHER])
@pytest.mark.parametrize("method", ["GET", "OPTIONS"])
def test_the_target_is_asked_for_everything_that_sends_no_data(what, method):
    web = Web()
    (page,), found = visit(web, Wanted("https://api.example.com/x", what, method))
    assert (page.status, page.body, found.missing, found.asked) == (200, b"ok", [], 1)
    assert [request.method for request in web.asked] == [method]


@pytest.mark.parametrize("url", [WWW, CDN])
@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "HEAD"])
def test_nothing_that_sends_data_leaves_and_the_page_is_marked(url, method):
    web = Web()
    (page,), found = visit(web, Wanted(url, CALL, method))
    assert page is None and web.asked == [] and (found.asked, found.pings) == (0, 0)
    assert found.missing == [Missing(url, CALL, method, SENDS_DATA)]


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_statistics_are_only_counted(method):
    web = Web()
    (page,), found = visit(web, Wanted(WWW + "beacon", PING, method))
    assert page is None and web.asked == [] and (found.pings, found.missing) == (1, [])


def test_films_arent_loaded():
    web = Web()
    (page,), found = visit(web, Wanted(WWW + "a.mp4", MEDIA))
    assert page is None and web.asked == [] and found.missing[0].why == NOT_ALLOWED


def test_the_browsers_headers_go_along_but_who_we_are_is_ours_to_say():
    web = Web()
    visit(web, Wanted(WWW, DOCUMENT, headers={"User-Agent": "HeadlessChrome", "Host": "evil.example.org", "Accept-Encoding": "br", "Cookie": "a=1; b=2", "X-Requested-With": "x", "Authorization": "Bearer t"}),
          rules={"headers": ["X-Bug-Bounty: me"]})
    sent = web.asked[0].headers
    assert (sent["user-agent"], sent["host"], sent["accept-encoding"]) == (USER_AGENT, "www.example.com", "gzip, deflate, br, zstd")
    assert (sent["cookie"], sent["x-requested-with"], sent["authorization"], sent["x-bug-bounty"]) == ("a=1; b=2", "x", "Bearer t", "me")


@pytest.mark.parametrize("url, what, headers, site, mode, dest", [
    (WWW + "a.css", STYLE, {}, "same-origin", "no-cors", "style"), ("https://api.example.com/a.js", SCRIPT, {}, "same-site", "no-cors", "script"),
    ("http://www.example.com/x", CALL, {}, None, None, None),      # Chrome doesn't say it over http
    (CDN, SCRIPT, {}, "cross-site", "no-cors", "script"), (CDN, SCRIPT, {"Origin": "https://www.example.com"}, "cross-site", "cors", "script"),
    (CDN, FONT, {}, "cross-site", "cors", "font"), (WWW + "x", CALL, {}, "same-origin", "cors", "empty"), (WWW + "f", DOCUMENT, {}, "same-origin", "navigate", "iframe"),
    (WWW + "i", IMAGE, {}, "same-origin", "no-cors", "image"), (WWW + "sw.js", OTHER, {}, "same-origin", "no-cors", "empty"),
])
def test_a_server_hears_what_a_file_is_for(url, what, headers, site, mode, dest):
    web = Web()
    visit(web, Wanted(url, what, headers=headers))
    assert [web.asked[0].headers.get(f"sec-fetch-{name}") for name in ("site", "mode", "dest")] == [site, mode, dest]


def test_the_page_itself_is_asked_for_as_somebody_who_typed_its_address():
    web = Web()
    visit(web, Wanted(WWW, DOCUMENT, main=True, headers={"Accept": "text/html"}))
    sent = web.asked[0].headers
    assert (sent["sec-fetch-site"], sent["sec-fetch-user"], sent["sec-fetch-dest"], sent["accept"]) == ("none", "?1", "document", "text/html")


def test_after_a_redirect_the_files_belong_to_the_new_page():
    web = Web()
    visit(web, Wanted("https://shop.example.com/", DOCUMENT, main=True), Wanted("https://shop.example.com/a.css", STYLE), Wanted(WWW + "a.css", STYLE))
    assert [request.headers["sec-fetch-site"] for request in web.asked] == ["none", "same-origin", "same-site"]


def test_as_ourselves_none_of_that_is_said():
    async def go():
        async with HttpClient(Gate(Rules(scope=["*.example.com"])), timeout=1, stand_in=httpx.MockTransport(web), as_browser=False) as client:
            await Parts(client, Servers({}, lambda: Server(2, 30, 3)), 50, 1000).page(WWW).answer(Wanted(WWW, DOCUMENT, main=True))
    web = Web()
    asyncio.run(go())
    assert "Yggdrasil" in web.asked[0].headers["user-agent"] and not any(name.startswith("sec-") for name in web.asked[0].headers)


def test_a_redirect_is_given_to_the_browser_which_asks_again():
    web = Web({WWW: httpx.Response(302, headers=[("Location", "https://example.org/"), ("Set-Cookie", "a=1"), ("Set-Cookie", "b=2")])})
    (page, onward), found = visit(web, Wanted(WWW, DOCUMENT, main=True), Wanted("https://example.org/", DOCUMENT, main=True))
    assert (page.status, page.redirect, page.cookies) == (302, "https://example.org/", ["a=1", "b=2"])
    assert onward is None and web.urls == [WWW] and found.missing[0].url == "https://example.org/"


# --- at another company ---

@pytest.mark.parametrize("what", [STYLE, SCRIPT, FONT, IMAGE])
def test_what_draws_the_page_may_come_from_another_company(what):
    warnings, web = [], Web()
    (page,), found = visit(web, Wanted(CDN, what), warnings=warnings)
    assert page.body == b"ok" and (found.missing, warnings) == ([], [])


@pytest.mark.parametrize("what, method", [(DOCUMENT, "GET"), (CALL, "GET"), (OTHER, "GET"), (SCRIPT, "OPTIONS"), (FONT, "OPTIONS")])
def test_nothing_else_does(what, method):
    warnings, web = [], Web()
    (page,), found = visit(web, Wanted(CDN, what, method), warnings=warnings)
    assert page is None and web.asked == [] and warnings == []
    assert found.missing[0].why == NOT_ALLOWED and "cdn.provider.org isn't in scope" in found.missing[0].detail


@pytest.mark.parametrize("url", ["https://x.corp.example.com/a.css", "https://example.com/a.css", "https://203.0.113.7/a.css", "http://192.168.1.1/a.css", "https://[/a.css", "file:///etc/passwd", "ftp://www.example.com/a", "chrome://version"])
def test_a_name_the_program_left_out_isnt_asked_and_that_is_no_mistake_of_a_module(url):
    warnings, web = [], Web()
    (page,), found = visit(web, Wanted(url, STYLE), warnings=warnings)
    assert page is None and web.asked == [] and warnings == [] and found.missing[0].why == NOT_ALLOWED and found.missing[0].detail


def test_another_company_can_be_left_out_altogether():
    web = Web()
    answers, found = visit(web, Wanted(CDN, SCRIPT), Wanted(WWW, DOCUMENT), outside=False)
    assert answers[0] is None and web.urls == [WWW] and found.missing[0].why == NOT_ALLOWED


def test_another_company_hears_nothing_it_shouldnt():
    web = Web()
    visit(web, Wanted(CDN, SCRIPT, headers={"Cookie": "a=1", "Authorization": "Bearer t", "X-Api-Key": "k", "Origin": "https://www.example.com", "Referer": WWW, "Accept": "*/*", "User-Agent": "x"}),
          rules={"headers": ["X-Bug-Bounty: me", "User-Agent: hunter"]})
    sent = web.asked[0].headers
    assert not {"cookie", "authorization", "x-api-key", "x-bug-bounty"} & set(sent)
    assert (sent["origin"], sent["referer"], sent["accept"], sent["user-agent"]) == ("https://www.example.com", WWW, "*/*", USER_AGENT)


def test_it_is_asked_for_each_file_once_in_a_run():
    web = Web()
    answers, _ = visit(web, Wanted(CDN, SCRIPT), Wanted(CDN, SCRIPT), together=True, pages=3)
    assert web.urls == [CDN] and [page.body for page in answers] == [b"ok"] * 6
    # but the target's own files are asked again for every page, with that page's cookies
    web = Web()
    visit(web, Wanted(WWW, DOCUMENT), pages=2)
    assert web.urls == [WWW, WWW]


def test_an_answer_for_one_site_isnt_given_to_another():
    web = Web()
    visit(web, Wanted(CDN, FONT, headers={"Origin": "https://a.example.com"}), Wanted(CDN, FONT, headers={"origin": "https://b.example.com"}), Wanted(CDN, FONT))
    assert len(web.asked) == 3


def test_memory_for_shared_files_has_an_end(monkeypatch):
    monkeypatch.setattr(BifrostParts, "MOST_KEPT", 3)
    web, others = Web(), [f"https://cdn.provider.org/{n}.js" for n in range(3)]
    visit(web, *(Wanted(url, SCRIPT) for url in others), pages=2)
    assert web.urls == others + [others[2]]         # the first two were kept, which was more than 3 bytes


def test_a_page_that_is_given_up_doesnt_take_a_shared_file_from_the_others():
    async def go():
        come = asyncio.Event()

        async def slow(request):
            await come.wait()
            return httpx.Response(200, content=b"ok")
        async with HttpClient(Gate(Rules(scope=["*.example.com"])), timeout=5, stand_in=httpx.MockTransport(slow)) as client:
            parts = Parts(client, Servers({}, lambda: Server(2, 30, 3)), 50, 1000)
            first, second = (asyncio.create_task(parts.page(WWW).answer(Wanted(CDN, SCRIPT))) for _ in range(2))
            await asyncio.sleep(0.01)
            first.cancel()
            await asyncio.sleep(0)
            come.set()
            assert (await second).body == b"ok"
    asyncio.run(go())


def test_what_is_still_on_its_way_at_the_end_is_dropped():
    async def go():
        async def never(request):
            await asyncio.sleep(60)
        async with HttpClient(Gate(Rules(scope=["*.example.com"])), timeout=60, stand_in=httpx.MockTransport(never)) as client:
            parts = Parts(client, Servers({}, lambda: Server(2, 30, 3)), 50, 1000)
            asking = asyncio.create_task(parts.page(WWW).answer(Wanted(CDN, SCRIPT)))
            await asyncio.sleep(0.01)
            asking.cancel()
            await asyncio.wait_for(parts.close(), 1)
            assert len(asyncio.all_tasks()) <= 2
    asyncio.run(go())


# --- how much, and how fast ---

def test_a_page_gets_so_many_files_and_no_more():
    web = Web()
    answers, found = visit(web, *(Wanted(f"{WWW}{n}.js", SCRIPT) for n in range(4)), Wanted(CDN, SCRIPT), most_files=3)
    assert len(web.asked) == found.asked == 3 and [page is None for page in answers] == [False] * 3 + [True] * 2
    assert {one.why for one in found.missing} == {TOO_MANY_FILES}


def test_a_file_that_is_too_large_is_missing_but_a_page_is_what_came_of_it():
    web = Web({url: httpx.Response(200, content=b"x" * 11) for url in (WWW, WWW + "a.js")})
    (page, script), found = visit(web, Wanted(WWW, DOCUMENT, main=True), Wanted(WWW + "a.js", SCRIPT), most_bytes=10)
    assert page.body == b"x" * 10 and script is None and [one.why for one in found.missing] == [TOO_LARGE]


def test_a_file_that_didnt_come_says_why():
    web = Web({WWW: httpx.ConnectError("refused")})
    (page,), found = visit(web, Wanted(WWW, DOCUMENT, main=True))
    assert page is None and (found.missing[0].why, "refused" in found.missing[0].detail) == (FAILED, True)


def test_half_a_script_is_missing(monkeypatch):
    async def broke_off(self, url, *rest, **more):
        return BifrostParts.Page(url, status=200, body=b"half", cut=True, broken="timeout")
    monkeypatch.setattr(HttpClient, "part", broke_off)
    (script, page), found = visit(Web(), Wanted(WWW + "a.js", SCRIPT), Wanted(WWW, DOCUMENT, main=True))
    assert script is None and page.body == b"half" and [(one.why, one.detail) for one in found.missing] == [(FAILED, "timeout")]


def test_a_server_that_says_too_many_is_left_alone():
    clock = Clock()
    web = Web({WWW + "a.js": httpx.Response(429, headers={"Retry-After": "40"})})
    (first, second, other), found = visit(web, Wanted(WWW + "a.js", SCRIPT), Wanted(WWW + "b.js", SCRIPT), Wanted("https://api.example.com/x", CALL), clock=clock)
    assert first.status == 429 and second is None and other.status == 200
    assert web.urls == [WWW + "a.js", "https://api.example.com/x"]
    assert [one.why for one in found.missing] == [BUSY, BUSY] and found.servers.of("www.example.com").open_from == 140


def test_a_shared_file_whose_server_was_busy_is_asked_for_by_the_next_page():
    clock, web = Clock(), Web({CDN: httpx.Response(429)})

    async def go():
        async with HttpClient(Gate(Rules(scope=["*.example.com"])), timeout=1, stand_in=httpx.MockTransport(web)) as client:
            parts, other = Parts(client, Servers({}, lambda: Server(2, 30, 3, clock)), 50, 1000, clock=clock), Wanted("https://cdn.provider.org/b.js", SCRIPT)
            await parts.page(WWW).answer(Wanted(CDN, SCRIPT))
            assert await parts.page(WWW).answer(other) is None
            clock.now += 31
            assert (await parts.page(WWW).answer(other)).body == b"ok"
    asyncio.run(go())


def test_no_more_at_once_at_one_server_than_the_setting():
    busy = {"now": 0, "most": 0}

    async def web(request):
        busy["now"] += 1
        busy["most"] = max(busy["most"], busy["now"])
        await asyncio.sleep(0.005)
        busy["now"] -= 1
        return httpx.Response(200)
    visit(web, *(Wanted(f"{WWW}{n}.js", SCRIPT) for n in range(8)), together=True)
    assert busy["most"] == 2


def test_a_programs_limit_counts_the_targets_files_and_nobody_elses(tmp_path):
    waits = []

    class Counting:
        def next_free(self, now):
            return now

        def claim(self, start):
            waits.append(1)

        def close(self):
            pass

    async def go():
        gate = Gate(Rules(scope=["*.example.com"], target="acme", folder=tmp_path, allowed=frozenset({HTTP}), rate_limits={HTTP: 5}))
        gate.limits = {HTTP: Counting()}
        async with HttpClient(gate, timeout=1, stand_in=httpx.MockTransport(Web())) as client:
            page = Parts(client, Servers({}, lambda: Server(2, 30, 3)), 50, 1000).page(WWW)
            for url in (WWW, CDN, WWW + "a.css"):
                await page.answer(Wanted(url, STYLE))
    asyncio.run(go())
    assert len(waits) == 2


# --- how it is sent ---

def test_a_wrong_certificate_is_no_objection_at_the_target_but_it_is_elsewhere():
    def wrong_certificate(request):
        raise httpx.ConnectError("refused") from ssl.SSLCertVerificationError("for another name")
    web = Web({WWW: wrong_certificate, CDN: wrong_certificate})
    visit(web, Wanted(WWW, DOCUMENT), Wanted(CDN, SCRIPT))
    assert web.urls == [WWW, WWW, CDN]          # the second time without checking it


def test_looking_up_another_companys_name_counts_as_somebody_elses(monkeypatch):
    async def nowhere(host, port):
        raise OSError("no such name")
    monkeypatch.setattr(BifrostConnection, "addresses_of", nowhere)

    async def go():
        gate = Gate(Rules(scope=["*.example.com"]))
        async with HttpClient(gate, timeout=1) as client:
            page = Parts(client, Servers({}, lambda: Server(2, 30, 3)), 50, 1000).page(WWW)
            assert await page.answer(Wanted(CDN, SCRIPT)) is None and await page.answer(Wanted(WWW, DOCUMENT)) is None
        return gate.record.counts
    assert asyncio.run(go()) == {("provider.org", "third party"): 1, ("example.com", "in scope"): 1}


def test_the_record_says_what_was_asked_and_for_which_page(tmp_path):
    async def go():
        gate = Gate(Rules(scope=["*.example.com"]), record=Record(tmp_path / "x.jsonl"))
        async with HttpClient(gate, timeout=1, stand_in=httpx.MockTransport(Web())) as client:
            page = Parts(client, Servers({}, lambda: Server(2, 30, 3)), 50, 1000).page(WWW)
            await page.answer(Wanted(CDN, SCRIPT))
            await page.answer(Wanted(WWW, CALL, "OPTIONS"))
        return [json.loads(line) for line in (tmp_path / "x.jsonl").read_text().splitlines()][1:]
    first, second = asyncio.run(go())
    assert (first["request"], first["url"], first["reason"], first["because_of"], first["status"]) == ("GET", CDN, "part of a page", "www.example.com", 200)
    assert (second["request"], second["reason"], "because_of" in second) == ("OPTIONS", "in scope", False)


# --- which part of a website (decision PA4 in commonPathScope) ---

APP = "https://www.example.com/app"
PATHS = {"paths": (PathScope(include=("www.example.com/app",), exclude=("*/contact",)),)}


@pytest.mark.parametrize("url", ["https://www.example.com/static/a.js", "https://api.example.com/v1/me", "https://www.example.com/app/x"])
@pytest.mark.parametrize("what", [SCRIPT, CALL, DOCUMENT])
def test_a_page_gets_what_it_asks_for_outside_the_path_scope_too(url, what):
    web, warnings = Web(), []
    answers, page = visit(web, Wanted(url, what, headers={"cookie": "a=1"}), began=APP, rules=PATHS, warnings=warnings)
    assert answers[0].body == b"ok" and page.missing == [] and warnings == []
    assert web.asked[0].headers["cookie"] == "a=1"          # it is the target's own site: as in any browser


@pytest.mark.parametrize("url", ["https://www.example.com/contact/form.js", "https://api.example.com/%43ontact"])
def test_but_nothing_that_is_excluded(url):
    web, warnings = Web(), []
    answers, page = visit(web, Wanted(url, SCRIPT), began=APP, rules=PATHS, warnings=warnings)
    assert answers == [None] and web.asked == [] and warnings == []
    assert page.missing[0].why == NOT_ALLOWED and "is excluded from the scope (*/contact)" in page.missing[0].detail


def test_the_visit_stays_the_one_that_began_after_a_redirect():
    # /app sends us to /login, which isn't in the path scope and never becomes the start of anything itself
    web = Web()
    answers, page = visit(web, Wanted(APP, DOCUMENT, main=True), Wanted("https://www.example.com/login", DOCUMENT, main=True), Wanted("https://www.example.com/login.js", SCRIPT), began=APP, rules=PATHS)
    assert [one.status for one in answers] == [200, 200, 200] and page.missing == []
    assert page.url == "https://www.example.com/login" and page.began == APP


def test_a_page_outside_the_path_scope_gets_nothing():
    web = Web()
    answers, page = visit(web, Wanted("https://www.example.com/login", DOCUMENT, main=True), began="https://www.example.com/login", rules=PATHS)
    assert answers == [None] and web.asked == [] and "where the visit began" in page.missing[0].detail


def test_it_still_sends_no_data_and_the_rules_for_other_companies_stay():
    answers, page = visit(Web(), Wanted("https://www.example.com/x", CALL, "POST"), Wanted("https://api.provider.org/x", CALL), Wanted(CDN, SCRIPT), began=APP, rules=PATHS)
    assert [one.why for one in page.missing] == [SENDS_DATA, NOT_ALLOWED] and answers[2].body == b"ok"


def test_something_that_is_no_address_is_missing():
    answers, page = visit(Web(), Wanted("https://www.example.com/a\x01b", SCRIPT), Wanted("https://www.example.com/" + "a" * 70_000, SCRIPT))
    assert answers == [None, None] and all(one.why == NOT_ALLOWED and one.detail.startswith("not an address") for one in page.missing)
