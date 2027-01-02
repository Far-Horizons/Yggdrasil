import asyncio
import contextlib
import json
import ssl
import tempfile
import time
import httpx
import pytest
from Bifrost import BifrostConnection
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostChrome import USER_AGENT
from Bifrost.BifrostHTTP import HttpClient
from Bifrost.BifrostPage import Page
from Bifrost.BifrostParts import CALL, DOCUMENT, FONT, IMAGE, MEDIA, NOT_ALLOWED, OTHER, PING, SCRIPT, SENDS_DATA, STYLE, Wanted
from Modgud.ModgudConfig import ModgudConfig
from Modgud.ModgudKnowledge import Knowledge
from Bifrost.BifrostRecord import Record
from Bifrost.BifrostServers import Server, Servers
from Fulla.FullaCollection import Collection
from Fulla.FullaList import CopyList
from Gna.Gna import Gna
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallTarget import HTTP
from Viracocha.ViracochaFiles import BUSY, FAILED, TOO_LARGE, TOO_MANY_FILES, Files, Missing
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


@contextlib.asynccontextmanager
async def files_of(client, servers=None, most_files=50, most_bytes=1000, outside=True, max_age=0.0, clock=None, folder=None):
    with tempfile.TemporaryDirectory() as temporary:
        gna = Gna(client, Collection(folder or temporary), CopyList(None), "test", print)
        try:
            yield Files(gna, servers or Servers({}, lambda: Server(2, 30, 3, 90)), most_files, most_bytes, outside, max_age, clock or time.monotonic)
        finally:
            await gna.stop()
            gna.close()


def visit(web, *wanted, began=WWW, warnings=None, rules=None, together=False, most_files=50, most_bytes=1000, outside=True, pages=1, clock=None, max_age=0.0, folder=None):
    """What one page (or several, one after the other) gets for what it wants. Returns the answers and the last page's VisitFiles."""
    async def go():
        gate = Gate(Rules(**({"scope": ["*.example.com"], "scope_exclude": ["*.corp.example.com"]} | (rules or {}))), warn=(warnings if warnings is not None else []).append)
        times = clock or Clock()
        servers = Servers({}, lambda: Server(2, 30, 3, 90, times))
        async with HttpClient(gate, timeout=1, stand_in=httpx.MockTransport(web)) as client, files_of(client, servers, most_files, most_bytes, outside, max_age, times, folder) as files:
            answers = []
            for _ in range(pages):
                page = files.visit(began)
                answers += await asyncio.gather(*map(page.answer, wanted)) if together else [await page.answer(one) for one in wanted]
            page.servers, page.gate, page.reused = servers, gate, files.gna.reused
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
        async with HttpClient(Gate(Rules(scope=["*.example.com"])), timeout=1, stand_in=httpx.MockTransport(web), as_browser=False) as client, files_of(client) as files:
            await files.visit(WWW).answer(Wanted(WWW, DOCUMENT, main=True))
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


def test_what_draws_a_page_is_asked_for_once_and_a_page_and_its_calls_every_time():
    drawing = [Wanted(url, what) for url in (CDN, WWW + "a") for what in (SCRIPT, STYLE, FONT, IMAGE)]
    web = Web()
    answers, page = visit(web, *drawing, pages=3, max_age=600)
    assert sorted(web.urls) == sorted([CDN, WWW + "a"]) and [one.body for one in answers] == [b"ok"] * 24 and page.reused == 22
    web = Web()
    visit(web, Wanted(WWW, DOCUMENT, main=True), Wanted(WWW + "api", CALL), Wanted(WWW + "x", OTHER), pages=2, max_age=600)
    assert web.urls == [WWW, WWW + "api", WWW + "x"] * 2


def test_a_file_from_an_earlier_run(tmp_path):
    web = Web()
    for _ in range(2):
        visit(web, Wanted(CDN, SCRIPT), Wanted(WWW + "a.css", STYLE, headers={"Cookie": "visit=1"}), max_age=600, folder=tmp_path)
    visit(web, Wanted(WWW + "a.css", STYLE, headers={"Cookie": "visit=2"}), max_age=600, folder=tmp_path)
    assert web.urls == [CDN, WWW + "a.css"]
    visit(web, Wanted(CDN, SCRIPT), folder=tmp_path)        # and with 0 it is always a new one
    assert web.urls == [CDN, WWW + "a.css", CDN]


def test_the_collection_knows_which_page_uses_a_file(tmp_path):
    # the page where the visit ended up, since that is where its scripts run; and a page isn't a file of itself
    web = Web({WWW: lambda request: httpx.Response(302, headers={"Location": WWW + "home"})})
    visit(web, Wanted(WWW, DOCUMENT, main=True), Wanted(WWW + "home", DOCUMENT, main=True), Wanted(CDN, SCRIPT), Wanted(WWW + "frame", DOCUMENT), folder=tmp_path)
    with Collection(tmp_path, create=False) as copies:
        assert [(copy.url, copies.pages_of(copy.number)) for copy in copies.index.find("1")] == [(WWW, []), (WWW + "home", []), (CDN, [WWW + "home"]), (WWW + "frame", [WWW + "home"])]


def test_at_the_same_moment_it_is_one_request():
    web = Web()
    answers, _ = visit(web, Wanted(CDN, SCRIPT), Wanted(CDN, SCRIPT), Wanted(CDN, SCRIPT), together=True)
    assert web.urls == [CDN] and [page.body for page in answers] == [b"ok"] * 3


def test_a_page_of_one_visit_is_never_that_of_another():
    web = Web()
    answers, _ = visit(web, Wanted(WWW, DOCUMENT, headers={"Cookie": "a=1"}, main=True), Wanted(WWW, DOCUMENT, headers={"Cookie": "a=2"}, main=True), together=True)
    assert len(web.asked) == 2


def test_an_answer_for_one_site_isnt_given_to_another():
    web = Web()
    visit(web, Wanted(CDN, FONT, headers={"Origin": "https://a.example.com"}), Wanted(CDN, FONT, headers={"origin": "https://b.example.com"}), Wanted(CDN, FONT), max_age=600)
    assert len(web.asked) == 3


def test_a_copy_that_was_too_large_isnt_a_whole_script_later(tmp_path):
    web = Web({CDN: httpx.Response(200, content=b"x" * 20)})
    for most_bytes, comes in ((10, False), (30, True), (10, False)):
        (page,), found = visit(web, Wanted(CDN, SCRIPT), most_bytes=most_bytes, max_age=600, folder=tmp_path)
        assert (page is not None, [one.why for one in found.missing]) == (comes, [] if comes else [TOO_LARGE])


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
        return Page(url, status=200, body=b"half", cut=True, broken="timeout")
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


def test_a_file_whose_server_was_busy_is_asked_for_by_the_next_page():
    clock, web, other = Clock(), Web({CDN: httpx.Response(429)}), Wanted("https://cdn.provider.org/b.js", SCRIPT)

    async def go():
        async with HttpClient(Gate(Rules(scope=["*.example.com"])), timeout=1, stand_in=httpx.MockTransport(web)) as client:
            async with files_of(client, Servers({}, lambda: Server(2, 30, 3, 90, clock)), clock=clock, max_age=600) as files:
                await files.visit(WWW).answer(Wanted(CDN, SCRIPT))
                assert await files.visit(WWW).answer(other) is None
                clock.now += 31
                assert (await files.visit(WWW).answer(other)).body == b"ok"
    asyncio.run(go())


def test_a_copy_is_there_also_while_its_server_is_left_alone(tmp_path):
    clock, web = Clock(), Web({WWW + "busy": httpx.Response(429)})
    (style, busy, again), found = visit(web, Wanted(WWW + "a.css", STYLE), Wanted(WWW + "busy", CALL), Wanted(WWW + "a.css", STYLE), clock=clock, max_age=600)
    assert again.body == b"ok" and web.urls == [WWW + "a.css", WWW + "busy"] and [one.why for one in found.missing] == [BUSY]


def test_a_server_that_asked_another_module_for_rest_is_busy(tmp_path):
    Knowledge(tmp_path / "limits", ModgudConfig()).refused(["cdn.provider.org", "www.example.com"], 0, 300)
    web = Web()
    _, found = visit(web, Wanted(CDN, SCRIPT), Wanted(WWW, DOCUMENT, main=True), rules={"folder": tmp_path})
    assert web.asked == [] and {one.why for one in found.missing} == {BUSY}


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
        async with HttpClient(gate, timeout=1, stand_in=httpx.MockTransport(Web())) as client, files_of(client) as files:
            page = files.visit(WWW)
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
        async with HttpClient(gate, timeout=1) as client, files_of(client) as files:
            page = files.visit(WWW)
            assert await page.answer(Wanted(CDN, SCRIPT)) is None and await page.answer(Wanted(WWW, DOCUMENT)) is None
        return gate.record.counts
    assert asyncio.run(go()) == {("provider.org", "third party"): 1, ("example.com", "in scope"): 1}


def test_the_record_says_what_was_asked_and_for_which_page(tmp_path):
    async def go():
        gate = Gate(Rules(scope=["*.example.com"]), record=Record(tmp_path / "x.jsonl"))
        async with HttpClient(gate, timeout=1, stand_in=httpx.MockTransport(Web())) as client, files_of(client) as files:
            page = files.visit(WWW)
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


def test_where_the_visit_began_is_kept_with_every_file(tmp_path):
    visit(Web(), Wanted(APP, DOCUMENT, main=True), Wanted("https://www.example.com/login", DOCUMENT, main=True), Wanted("https://www.example.com/login.js", SCRIPT), Wanted(CDN, SCRIPT), began=APP, rules=PATHS, folder=tmp_path)
    with Collection(tmp_path) as copies:
        assert [(copy.url.rpartition("/")[2], copy.began, copy.reason) for copy in copies.index.find("1")] == [("app", None, "in scope"), ("login", APP, "part of a visit"), ("login.js", APP, "part of a visit"), ("a.js", APP, "part of a page")]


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


# --- what is kept of a visit, besides the files (Seshat's decisions RD8 and RD12) ---

def kept(folder):
    with Collection(folder, create=False) as copies:
        return [(copy.kind, copy.method, copy.url, copies.read(copy.body), copy.cut, copy.began) for copy in copies.index.find("kind != 'answer'")]


def test_what_a_page_wanted_to_send_to_the_target_is_kept_and_nothing_else(tmp_path):
    web = Web()
    post = Wanted(WWW + "api", CALL, "POST", {"Content-Type": "application/json"}, data=b'{"a": 1}')
    _, page = visit(web, Wanted(WWW + "home", DOCUMENT, main=True), post, post, Wanted(WWW + "api", CALL, "POST", data=b"{}"), Wanted(WWW + "stats", PING, "POST", data=b"x"), Wanted(WWW + "gone", CALL, "HEAD"),
                    Wanted("https://api.provider.org/x", CALL, "POST", data=b"theirs"), Wanted("https://x.corp.example.com/x", CALL, "POST", data=b"excluded"), folder=tmp_path)
    assert kept(tmp_path) == [("not sent", "POST", WWW + "api", b'{"a": 1}', False, WWW), ("not sent", "POST", WWW + "api", b"{}", False, WWW), ("not sent", "POST", WWW + "stats", b"x", False, WWW), ("not sent", "HEAD", WWW + "gone", None, False, WWW)]
    assert web.urls == [WWW + "home"] and len(page.missing) == 6 and page.pings == 1


def test_no_more_of_it_than_a_page_gets_files(tmp_path):
    many = [Wanted(WWW + "api", CALL, "POST", data=b"%d" % n) for n in range(5)]
    visit(Web(), *many, most_files=3, folder=tmp_path)
    assert [data for _, _, _, data, _, _ in kept(tmp_path)] == [b"0", b"1", b"2"]


def test_a_part_of_it_says_so(tmp_path):
    visit(Web(), Wanted(WWW + "a", CALL, "POST", data=b"x" * 11), Wanted(WWW + "b", CALL, "POST", data=b"y" * 10), Wanted(WWW + "c", CALL, "POST", part=True), most_bytes=10, folder=tmp_path)
    assert [(data, cut) for _, _, _, data, cut, _ in kept(tmp_path)] == [(b"x" * 10, True), (b"y" * 10, False), (None, True)]


def test_a_finished_page_is_kept_with_where_its_visit_began(tmp_path):
    async def go():
        async with HttpClient(Gate(Rules(scope=["*.example.com"])), timeout=1, stand_in=httpx.MockTransport(Web())) as client, files_of(client, most_bytes=10, folder=tmp_path) as files:
            page = files.visit(WWW)
            page.keep_finished(WWW, 200, "<p>\u00e9\ud800")
            page.keep_finished(WWW + "home", 200, "x" * 11)
    asyncio.run(go())
    assert kept(tmp_path) == [("finished page", "GET", WWW, "<p>\u00e9?".encode(), False, None), ("finished page", "GET", WWW + "home", b"x" * 10, True, WWW)]
