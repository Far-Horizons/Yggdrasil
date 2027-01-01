import asyncio
import ssl
import tempfile
import httpx
import pytest
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostHTTP import HttpClient
from Fulla.FullaCollection import Collection
from Fulla.FullaList import CopyList
from Gna.Gna import Gna
from Heimdall.HeimdallDecision import Rules
from common.path_scope import PathScope
from Muninn.MuninnAsking import Asker, addresses
from Muninn.MuninnConfig import MuninnConfig
from Muninn.MuninnResults import Hop, Host
from Bifrost.BifrostServers import Servers

WWW, API = "https://www.example.com/", "https://api.example.com/"


@pytest.mark.parametrize("port, urls", [(80, ["http://www.example.com/"]), (443, [WWW]), (8443, ["https://www.example.com:8443/", "http://www.example.com:8443/"])])
def test_what_is_asked_on_a_port(port, urls):
    assert addresses("www.example.com", port) == urls
    assert addresses("www.example.com", port, "/a%20b") == [url + "a%20b" for url in urls]


class Web:
    # url -> the answers in turn (the last one again and again): a status, a Response, an exception, or a function of the request.
    # Anything else gives no answer
    def __init__(self, pages):
        self.pages, self.asked = {url: list(answers) if isinstance(answers, list) else [answers] for url, answers in pages.items()}, []

    async def __call__(self, request):
        url = str(request.url)
        self.asked.append((url, request.headers["user-agent"]))
        answers = self.pages.get(url, [httpx.ConnectError("refused")])
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if callable(answer):
            answer = answer(request)
        if asyncio.iscoroutine(answer):
            answer = await answer
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer) if isinstance(answer, int) else httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)

    @property
    def urls(self):
        return [url for url, _ in self.asked]


def onward(url, status=301):
    return httpx.Response(status, headers={"Location": url})


def ask(pages, *hosts, web=None, before=None, paths=(), copies=None, **settings):
    # returns the finished sites by their address, and the asker. before: gets the asker, before it starts. copies: a folder that has some already
    web = web or Web(pages)
    config = MuninnConfig(**({"scope": ["*.example.com"], "ports": [443], "http_rate": 100_000} | settings))
    sites, events = {}, []

    class Clock:
        now, slept = 100.0, []

        def __call__(self):
            return self.now

        async def sleep(self, seconds):
            self.slept.append(seconds)
            self.now += seconds
            await asyncio.sleep(0)
    clock = Clock()
    clock.slept = []

    async def on_site(site, first, last):
        sites[site.url] = site
        site.first, site.last = first, last

    async def go():
        async with HttpClient(Gate(Rules(scope=config.scope, headers=config.headers, paths=paths), warn=events.append), 5, config.http_concurrency + 1, stand_in=httpx.MockTransport(web), as_browser=config.as_browser) as client:
            gna = Gna(client, Collection(folder), CopyList(None), "Muninn", events.append)
            asker = Asker(gna, config, [host if isinstance(host, Host) else Host(host) for host in hosts], on_site, lambda text, level=1, kind="site": events.append(f"{kind}: {text}"), clock, clock.sleep)
            if before is not None:
                before(asker)
            await asker.ask_all()
            return asker
    with tempfile.TemporaryDirectory() as made:
        folder = copies or made
        asker = asyncio.run(go())
        asker.copies = asker.gna.copies.index.find("1")
        asker.gna.close()
    asker.web, asker.events, asker.slept = web, events, clock.slept
    # a remark about a server is of another kind than what is said about every site: Skuld shows it with -v
    assert all(text.startswith("server: ") for text in events if "too many requests" in text or "still answers" in text)
    return sites, asker


# --- one name ---

def test_what_answered_is_written_down():
    answer = httpx.Response(200, headers=[("Server", "nginx"), ("Set-Cookie", "a=1"), ("Set-Cookie", "b=2")], text="hi")
    sites, asker = ask({WWW: answer}, "www.example.com")
    site = sites[WWW]
    assert (site.name, site.status, site.error, site.final_url, site.redirect, site.hops, site.cookies, site.headers["server"]) == ("www.example.com", 200, None, WWW, None, [], ["a=1", "b=2"], "nginx")
    assert (asker.jobs, asker.skipped, asker.stalled, site.as_browser) == (1, 0, False, True) and site.last.body == b"hi"


def test_no_answer_is_written_down_too():
    sites, _ = ask({}, "www.example.com")
    assert (sites[WWW].status, sites[WWW].final_url) == (None, None) and "refused" in sites[WWW].error


def test_every_name_on_every_port_https_first():
    sites, asker = ask({}, "www.example.com", "api.example.com", ports=[80, 443])
    assert asker.jobs == 4 and set(sites) == {WWW, API, "http://www.example.com/", "http://api.example.com/"}
    assert [url.split(":")[0] for url in asker.web.urls] == ["https", "https", "http", "http"]


@pytest.mark.parametrize("pages, answered, asked", [
    ({"https://www.example.com:8443/": 404}, "https://www.example.com:8443/", 1),
    ({"http://www.example.com:8443/": 200}, "http://www.example.com:8443/", 2), ({}, "http://www.example.com:8443/", 2)])
def test_another_port_is_asked_over_https_and_then_http(pages, answered, asked):
    sites, asker = ask(pages, "www.example.com", ports=[8443])
    assert list(sites) == [answered] and len(asker.web.asked) == asked


# --- redirects ---

def test_redirects_are_followed_within_the_scope_and_written_down():
    sites, asker = ask({WWW: onward("/home"), WWW + "home": onward(API, 302), API: 200}, "www.example.com")
    site = sites[WWW]
    assert site.hops == [Hop(WWW, 301, WWW + "home"), Hop(WWW + "home", 302, API)] and (site.status, site.final_url, site.redirect) == (200, API, None)
    assert site.first.url == WWW and site.last.url == API


def test_a_redirect_out_of_scope_is_written_down_and_not_followed():
    sites, asker = ask({WWW: onward("https://login.example.org/")}, "www.example.com")
    assert (sites[WWW].status, sites[WWW].redirect, sites[WWW].hops) == (301, "https://login.example.org/", []) and asker.web.urls == [WWW] and asker.events == []


@pytest.mark.parametrize("most, asked", [(0, 1), (1, 2), (2, 3)])
def test_there_is_an_end_to_following(most, asked):
    pages = {WWW: onward("/1")} | {f"{WWW}{n}": onward(f"/{n + 1}") for n in range(1, 9)}
    sites, asker = ask(pages, "www.example.com", redirects=most)
    assert len(asker.web.asked) == asked and len(sites[WWW].hops) == most and sites[WWW].status == 301 and sites[WWW].redirect == f"/{most + 1}"


def test_the_same_page_isnt_asked_for_twice():
    # http sends on to https, which is asked anyway
    sites, asker = ask({"http://www.example.com/": onward(WWW), WWW: 200}, "www.example.com", ports=[80, 443])
    assert sorted(asker.web.urls) == ["http://www.example.com/", WWW] and sites["http://www.example.com/"].final_url == WWW


# --- as a normal browser (Eidolon's decision SH21) ---

@pytest.mark.parametrize("settings, as_browser, agent", [({}, True, "Chrome/"), ({"as_browser": False}, False, "Yggdrasil"), ({"headers": ["X-A: 1", "user-AGENT: research"]}, False, "research")])
def test_who_a_site_meets_and_that_it_is_written_down(settings, as_browser, agent):
    # a User-Agent that the program wants, or I do, is never replaced
    sites, asker = ask({WWW: onward("/home"), WWW + "home": 200}, "www.example.com", **settings)
    assert sites[WWW].as_browser is as_browser and all(agent in said for _, said in asker.web.asked) and len(asker.web.asked) == 2


@pytest.mark.parametrize("status", [401, 403, 404, 406, 500])
def test_a_refusal_is_an_answer_and_isnt_asked_again(status):
    sites, asker = ask({WWW: status}, "www.example.com")
    assert sites[WWW].status == status and len(asker.web.asked) == 1


# --- pushing back: 429 (decision HP8) ---

def test_after_too_many_requests_the_server_is_left_alone_and_asked_again():
    sites, asker = ask({WWW: [429, httpx.Response(429, headers={"Retry-After": "60"}), 200]}, "www.example.com", pause=30)
    assert (sites[WWW].status, asker.slept, asker.skipped) == (200, [30.0, 60.0], 0)


def test_a_server_that_keeps_saying_no_is_given_up_with_its_other_names():
    same, other = ("192.0.2.1",), ("192.0.2.2",)
    busy = [f"https://{name}/" for name in names(5)]
    sites, asker = ask({url: 429 for url in busy} | {"https://shop.example.com/": 200}, *(Host(name, same) for name in names(5)), Host("shop.example.com", other), per_address=1, max_pauses=2)
    # three answers, two pauses; the ones that got a 429 say so, the others were never asked
    asked = {url for url in asker.web.urls if url in busy}
    assert len(asker.web.asked) == 4 and asker.skipped == 5 - len(asked) > 0 and {url for url in busy if url in sites} == asked and {sites[url].status for url in asked} == {429}
    assert sites["https://shop.example.com/"].status == 200 and any("giving up on its server" in text for text in asker.events)


def test_a_request_that_was_in_line_when_its_server_wanted_rest_is_asked_after_that():
    # Bifrost doesn't send it then. Its server is known to Bifrost by other addresses than Muninn has for it, so only the page says it
    rests = [300.0]

    def before(asker):
        asker.client.gate.knowledge.rest_left = lambda who: rests.pop() if rests and "www.example.com" in who else 0.0
    sites, asker = ask({WWW: 200, API: 200}, Host("www.example.com", ("192.0.2.1",)), Host("api.example.com", ("192.0.2.2",)), before=before)
    assert (sites[WWW].status, sites[API].status, asker.slept, asker.skipped) == (200, 200, [300.0], 0) and sorted(asker.web.urls) == [API, WWW]
    assert [text for text in asker.events if "left alone" in text] == ["server: www.example.com: its server wants to be left alone for 300 seconds; the others go on"]


def test_a_rest_is_said_once_for_all_who_wait_for_it():
    hosts = [Host(name, ("192.0.2.1",)) for name in names(5)]
    sites, asker = ask({f"https://{name}/": [200] for name in names(5)} | {f"https://{names(5)[0]}/": [429, 200]}, *hosts, per_address=1)
    assert len(sites) == 5 and {site.status for site in sites.values()} == {200} and sum("left alone for 30 seconds" in text for text in asker.events) == 1
    # also when they begin to wait at the same moment; a new rest is said again
    server = asker.servers.of(names(5)[0])
    server.open_from = asker.clock() + 50
    for name in names(5):
        asker._say_rest(server, name)
    server.open_from += 30
    asker._say_rest(server, "a")
    assert [text.split("for ")[1] for text in asker.events if "left alone" in text] == ["30 seconds; the others go on", "50 seconds; the others go on", "80 seconds; the others go on"]


def test_a_rest_longer_than_is_waited_for_is_a_site_that_was_skipped():
    def before(asker):
        asker.client.gate.knowledge.rest_left = lambda who: 601.0
    sites, asker = ask({WWW: 200}, "www.example.com", before=before)
    assert (sites, asker.skipped, asker.slept, asker.web.urls) == ({}, 1, [], []) and not any("the others go on" in text for text in asker.events)


def test_the_target_didnt_stop_when_the_one_to_ask_wants_rest():
    def before(asker):
        rest = asker.client.gate.knowledge
        rest.rest_left = lambda who: 300.0 if "www.example.com" in who and asker.silent else 0.0
    _, asker = ask({WWW: 200}, "www.example.com", *names(4), http_concurrency=1, stall_after=2, before=before)
    assert not asker.stalled and len(asker.web.urls) == 5


def test_a_date_as_retry_after_is_the_usual_pause():
    assert ask({WWW: [httpx.Response(429, headers={"Retry-After": "Fri, 25 Dec 2026 10:00:00 GMT"}), 200]}, "www.example.com", pause=7)[1].slept == [7.0]


@pytest.mark.parametrize("per_address, most", [(1, 1), (2, 2), (5, 4)])
def test_so_many_at_once_at_one_server(per_address, most):
    now, highest = [0], []

    async def busy(request):
        now[0] += 1
        highest.append(now[0])
        await asyncio.sleep(0.01)
        now[0] -= 1
        return 200
    names = [f"n{n}.example.com" for n in range(4)]
    ask({f"https://{name}/": busy for name in names}, *(Host(name, ("192.0.2.1",)) for name in names), per_address=per_address)
    assert max(highest) == most


# --- a target that stops answering (decision HP8) ---

def names(n):
    return [f"n{i}.example.com" for i in range(n)]


def test_when_nothing_answers_any_more_the_run_stops():
    # www answers first and is silent when it's asked again
    sites, asker = ask({WWW: [200, httpx.ReadTimeout("x")]}, "www.example.com", *names(40), http_concurrency=1, stall_after=5)
    assert asker.stalled and asker.web.urls.count(WWW) == 2 and len(asker.web.asked) == 7
    assert sites[WWW].status == 200 and len(sites) < 10


def test_names_without_a_website_dont_look_like_that():
    # the site that did answer still does
    sites, asker = ask({WWW: 200}, "www.example.com", *names(12), http_concurrency=1, stall_after=5)
    assert not asker.stalled and len(sites) == 13 and asker.web.urls.count(WWW) == 4        # twice in between, and once at the end


def test_an_answer_starts_the_count_again():
    pages = {WWW: 200, "https://n4.example.com/": 200}
    assert ask(pages, "www.example.com", *names(9), http_concurrency=1, stall_after=5)[1].web.urls.count(WWW) == 1


def test_a_target_without_any_website_is_asked_to_the_end():
    sites, asker = ask({}, *names(12), stall_after=5)
    assert not asker.stalled and len(sites) == 12


def test_what_the_gate_refuses_isnt_a_silent_target():
    # a name out of scope is a mistake in the list, and says nothing about the target
    sites, asker = ask({WWW: [200, httpx.ReadTimeout("x")]}, "www.example.com", *(f"n{i}.example.org" for i in range(9)), http_concurrency=1, stall_after=3)
    assert not asker.stalled and len(sites) == 10


def test_so_many_wait_for_an_answer_at_once():
    now, highest = [0], []

    async def busy(request):
        now[0] += 1
        highest.append(now[0])
        await asyncio.sleep(0.01)
        now[0] -= 1
        return 200
    ask({f"https://{name}/": busy for name in names(9)}, *names(9), http_concurrency=3)
    assert max(highest) == 3


def test_during_the_check_nothing_else_is_sent():
    async def slowly(request):
        await asyncio.sleep(0.05)
        return 200
    sites, asker = ask({WWW: [200, slowly]}, "www.example.com", *names(12), http_concurrency=1, stall_after=5)
    asked = asker.web.urls
    assert asked[6] == WWW and len(sites) == 13 and not asker.stalled


# --- cookies (decision RV9 of the logic review) ---

def test_a_page_that_sets_a_cookie_first_and_sends_us_back_is_read():
    def front(request):
        return 200 if request.headers.get("cookie") == "seen=1" else onward("/set")
    web = Web({WWW: front, WWW + "set": httpx.Response(302, headers={"Location": "/", "Set-Cookie": "seen=1"})})
    sites, _ = ask({}, "www.example.com", web=web)
    assert sites[WWW].status == 200 and web.urls == [WWW, WWW + "set", WWW] and [hop.to for hop in sites[WWW].hops] == [WWW + "set", WWW]


def test_a_cookie_never_reaches_another_site():
    seen = []

    def answer(request):
        seen.append(request.headers.get("cookie"))
        return httpx.Response(403, headers={"Set-Cookie": "refused=1; Domain=.example.com"})
    ask({WWW: answer, API: answer}, "www.example.com", "api.example.com")
    assert seen == [None] * 2


def test_a_page_that_was_asked_already_gives_its_cookie_along():
    # http sends on to https, whose first page came from the run's own memory: its cookie has to count there too
    def front(request):
        return 200 if request.headers.get("cookie") == "seen=1" else httpx.Response(302, headers={"Location": "/", "Set-Cookie": "seen=1"})
    sites, asker = ask({"http://www.example.com/": onward(WWW), WWW: front}, "www.example.com", ports=[80, 443])
    assert [sites[url].status for url in ("http://www.example.com/", WWW)] == [200, 200] and asker.web.urls.count(WWW) == 2          # without a cookie, and once with it: both sites want that one at the same moment, and it is the same page


def test_a_page_behind_a_wrong_certificate_is_read_anyway():
    def wrong(request):
        raise httpx.ConnectError("certificate verify failed") from ssl.SSLCertVerificationError("Hostname mismatch")
    sites, asker = ask({WWW: [wrong, 200]}, "www.example.com")
    assert (sites[WWW].status, asker.web.urls) == (200, [WWW, WWW]) and "mismatch" in sites[WWW].tls_error


def test_who_waited_for_a_place_looks_once_more_whether_its_server_wants_rest():
    # both are on one server, and only one request may be on its way: api waits while www is told "too many requests"
    async def slowly(request):
        await asyncio.sleep(0.02)       # long enough for api to come and stand in line
        return httpx.Response(429)
    sites, asker = ask({WWW: slowly, API: 200}, Host("www.example.com", ("192.0.2.1",)), Host("api.example.com", ("192.0.2.1",)), http_concurrency=1, per_address=2, max_pauses=0)
    assert asker.web.urls == [WWW] and asker.skipped == 1 and list(sites) == [WWW]


# --- the logic review of 2026-12-25 ---

@pytest.mark.parametrize("ports", [[443], [8443]])
def test_a_site_that_sends_on_to_a_name_that_doesnt_answer_did_answer(ports):
    # it was "no answer", so the site was gone; and on another port http was asked, and counted instead
    url = WWW if ports == [443] else "https://www.example.com:8443/"
    sites, asker = ask({url: onward("https://old.example.com/", 302)}, "www.example.com", ports=ports)
    site = sites[url]
    assert (site.status, site.redirect, site.final_url, site.hops) == (302, "https://old.example.com/", url, []) and site.error.startswith("it sends on to https://old.example.com/: ")
    assert list(sites) == [url] and site.last.redirect is not None


def test_a_site_that_sends_on_to_a_server_that_is_too_busy_did_answer_too():
    pages = {WWW: onward(API, 302), API: 429}
    sites, asker = ask(pages, "www.example.com", max_pauses=0)
    assert sites[WWW].status in (302, 429)
    sites, asker = ask(pages, "api.example.com", "www.example.com", max_pauses=0, http_concurrency=1, per_address=1)
    assert sites[WWW].status in (302, 429) and asker.skipped == 0


def test_a_target_that_goes_silent_near_the_end_is_noticed():
    # fewer silent ones than stall_after, so nobody looked, and every site of the tail was "gone"
    sites, asker = ask({WWW: [200, httpx.ReadTimeout("x")]}, "www.example.com", *names(3), http_concurrency=1, stall_after=20)
    assert asker.stalled and asker.web.urls[-1] == WWW
    assert not ask({WWW: 200, "https://n0.example.com/": 200}, "www.example.com", "n0.example.com")[1].stalled


def test_nothing_is_asked_once_more_when_the_last_ones_answered():
    assert ask({WWW: 200}, "www.example.com")[1].web.urls == [WWW]


def test_a_request_that_waited_for_a_place_minds_the_pause():
    # two at one server, and one place in the whole run: the second had looked at the pause before it got that place
    first, second = "https://a.example.com/", "https://b.example.com/"
    server = {}

    def when(request):
        # whether the server is being left alone at this moment
        server.setdefault(str(request.url), []).append(server["it"].paused)
        return 429 if str(request.url) == first and len(server[first]) == 1 else 200
    real = Servers.of

    def of(self, name):
        server["it"] = real(self, name)
        return server["it"]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Servers, "of", of)
        ask({first: when, second: when}, Host("a.example.com", ("192.0.2.1",)), Host("b.example.com", ("192.0.2.1",)), http_concurrency=1, per_address=2, pause=30)
    assert server[first] == [False, False] and server[second] == [False]


# --- a part of a website (decision PA3 in commonPathScope) ---

PARTS = (PathScope(include=("www.example.com/settings", "www.example.com/dashboard"), exclude=("*/contact",)),)


def test_every_part_in_scope_is_a_site_of_its_own():
    sites, asker = ask({WWW + "settings": 200, WWW + "dashboard": 403, API: 200}, "www.example.com", "api.example.com", paths=PARTS)
    assert {url: site.status for url, site in sites.items()} == {WWW + "settings": 200, WWW + "dashboard": 403, API: 200}
    assert asker.jobs == 3 and WWW not in asker.web.urls


def test_a_part_that_sends_on_elsewhere_is_followed_but_never_to_an_excluded_page():
    sites, asker = ask({WWW + "settings": onward("/login"), WWW + "login": onward("/welcome"), WWW + "welcome": 200, WWW + "dashboard": onward("/contact")}, "www.example.com", paths=PARTS)
    assert sites[WWW + "settings"].final_url == WWW + "welcome" and [hop.to for hop in sites[WWW + "settings"].hops] == [WWW + "login", WWW + "welcome"]
    assert (sites[WWW + "dashboard"].status, sites[WWW + "dashboard"].redirect) == (301, "/contact") and WWW + "contact" not in asker.web.urls


def test_a_part_that_sets_a_cookie_on_the_way_is_followed_too():
    first = httpx.Response(302, headers={"Location": "/login", "Set-Cookie": "seen=1"})
    sites, asker = ask({WWW + "settings": first, WWW + "login": lambda request: 200 if request.headers.get("cookie") == "seen=1" else 500, WWW + "dashboard": 200}, "www.example.com", paths=PARTS)
    assert sites[WWW + "settings"].status == 200


def test_whether_the_target_still_answers_is_asked_for_the_same_reason():
    # the last page that answered was /login, which may only be asked as part of the visit that began at /settings
    there = asyncio.Event()

    def login(request):
        there.set()
        return 200

    async def silent():
        await asyncio.wait_for(there.wait(), 5)
        await asyncio.sleep(0.01)
        return httpx.ConnectError("refused")
    pages = {WWW + "settings": onward("/login"), WWW + "login": login} | {f"https://n{n}.example.com/": lambda request: silent() for n in range(4)}
    sites, asker = ask(pages, "www.example.com", *(f"n{n}.example.com" for n in range(4)), stall_after=3, paths=(PathScope(include=("www.example.com/settings",)),))
    assert asker.answered == WWW + "login" and asker.web.urls.count(WWW + "login") > 1
    assert not asker.stalled and len(sites) == 5


# --- answers that Charon got right before (Gna's step GF-8) ---

def test_a_copy_is_only_asked_whether_the_target_still_answers_when_nobody_answered_now(tmp_path):
    ask({API: 200}, "api.example.com", copies=tmp_path)
    # www answers now and sends on to a page that is a copy: www is the one that says something about now
    new = "https://new.example.com/"
    assert ask({new: onward(API)}, "new.example.com", copies=tmp_path)[1].answered == new
    _, asker = ask({WWW: [onward(API), httpx.ReadTimeout("x")]}, "www.example.com", *names(9), http_concurrency=1, stall_after=3, copies=tmp_path)
    assert asker.stalled and asker.web.urls.count(WWW) == 2 and API not in asker.web.urls
    _, asker = ask({}, "api.example.com", *names(9), http_concurrency=1, stall_after=3, copies=tmp_path)
    assert asker.stalled and asker.web.urls[-1] == API and asker.web.urls.count(API) == 1
    _, asker = ask({API: 200}, "api.example.com", *names(4), http_concurrency=1, stall_after=3, copies=tmp_path)
    assert not asker.stalled and asker.jobs == 5
