import asyncio
import contextlib
import tempfile
import httpx
import pytest
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostHTTP import HttpClient
from Bifrost.BifrostParts import Wanted
from Eidolon.EidolonConfig import EidolonConfig
from Eidolon.EidolonResults import ELSEWHERE, SENDS, UNSTYLED, NotGot, Place
from Eidolon.EidolonVisits import Visits, marks_of, own_agent, servers_of
from Fulla.FullaCollection import Collection
from Fulla.FullaList import CopyList
from Gna.Gna import Gna
from Heimdall.HeimdallDecision import Rules
from Viracocha.ViracochaFiles import Files
from Viracocha.ViracochaPage import PageCrashed, PageHangs, Visit
from Viracocha.ViracochaPipe import BrowserGone


def place(name, path="", status=200, **more):
    return Place(f"https://{name}.example.com/{path}", f"{name}.example.com", status, reached_from=(f"http://{name}.example.com/",), **more)


class Browser:
    """A stand-in for Viracocha's: a page asks for itself, and then for what `loads` says. does: address -> an exception that opening it, or
    ("picture", exception) that its picture raises, or a function that is called while it is open. moves: address -> the address and status
    the page has after its picture (None: that one didn't come yet), and the address its HTML is of."""

    def __init__(self, loads=None, does=None, moves=None):
        self.loads, self.does, self.moves = loads or {}, does or {}, moves or {}
        self.opened, self.now, self.most, self.sizes = [], 0, 0, set()

    @contextlib.asynccontextmanager
    async def page(self, files, width, height, account=None):
        self.sizes.add((width, height))
        self.now += 1
        self.most = max(self.most, self.now)
        try:
            yield Page(self, files)
        finally:
            self.now -= 1


class Page:
    def __init__(self, browser, files):
        self.browser, self.files, self.visit = browser, files, Visit("")

    async def go(self, url, most, settle):
        self.browser.opened.append(url)
        self.visit = visit = Visit(url)
        answer = await self.files.answer(Wanted(url, "document", main=True))
        await asyncio.sleep(0.001)
        does = self.browser.does.get(url)
        if isinstance(does, list):
            does = does.pop(0) if does else None
        if callable(does) and not isinstance(does, type):
            does = await does()
        if isinstance(does, Exception):
            raise does
        for wanted in self.browser.loads.get(url, []):
            got = await self.files.answer(wanted)
            answer = got if wanted.main else answer          # it sends on to there
        if answer is None:
            missing = self.files.missing[-1]
            visit.error = f"{missing.why}: {missing.detail}"
        else:
            visit.status, visit.finished = answer.status, True
        self.does = does
        return visit

    async def picture(self):
        if isinstance(self.does, tuple):
            raise self.does[1]
        png, self.shows = b"PNG of " + self.visit.url.encode(), None
        if self.visit.url in self.browser.moves:        # the same Visit changes, as in Viracocha's page
            self.visit.url, self.visit.status, self.shows = self.browser.moves[self.visit.url]
        return png

    async def html(self):
        if self.shows is not None:
            return self.shows, "<p>moved"
        # what its scripts made of it. does: "silent" when it doesn't say
        return None if self.does == "silent" else (self.visit.url + "now", f"<p>{self.visit.status}")


def visit(places, web=None, browser=None, rests=None, **settings):
    """web: url -> a status, a Response or an exception; the rest is 200. rests: name -> how long Bifrost says its server
    wants rest, in turn. Returns the looks by address, the Visits, and the browser."""
    config = EidolonConfig(**({"scope": ["*.example.com"], "http_rate": 100_000} | settings))
    answers, asked, looks, events, slept = web or {}, [], {}, [], []
    browser = browser or Browser()

    class Clock:
        now = 100.0

        def __call__(self):
            return self.now

        async def sleep(self, seconds):
            slept.append(seconds)
            self.now += seconds
            await asyncio.sleep(0)
    clock = Clock()

    def answer(request):
        asked.append(str(request.url))
        what = answers.get(str(request.url), 200)
        if isinstance(what, list):
            what = what.pop(0) if len(what) > 1 else what[0]
        if isinstance(what, Exception):
            raise what
        return httpx.Response(what) if isinstance(what, int) else what

    async def on_look(look, picture):
        looks[look.url] = look
        look.png = picture

    async def go():
        async with HttpClient(Gate(Rules(scope=config.scope, headers=config.headers)), 1, stand_in=httpx.MockTransport(answer)) as client:
            client.gate.knowledge.rest_left = lambda who: next((rests[name].pop(0) for name in who if (rests or {}).get(name)), 0.0)
            servers = servers_of(places, config, clock, clock.sleep)
            gna = Gna(client, Collection(folder), CopyList(None), "Eidolon", events.append)
            visits = Visits(browser, Files(gna, servers, config.max_parts, config.max_part, clock=clock), servers, config, on_look, lambda text, level=1, kind="site": events.append(f"{kind}: {text}"))
            try:
                await visits.go(places)
            finally:
                await gna.stop()
                gna.close()
            return visits
    with tempfile.TemporaryDirectory() as folder:
        visits = asyncio.run(asyncio.wait_for(go(), 10))
        with Collection(folder) as copies:
            visits.finished = [(copy.url, copy.status, copies.read(copy.body)) for copy in copies.index.find("kind = 'finished page'")]
    visits.asked, visits.events, visits.slept = asked, events, slept
    # a remark about a server is of another kind than what is said about every site: Skuld shows it with -v
    assert all(text.startswith("server: ") for text in events if "too many requests" in text or "the browser ended while" in text)
    return looks, visits, browser


def test_a_place_is_visited_and_written_down():
    looks, visits, browser = visit([place("www", title="Home", firewall="Cloudflare")], width=800, height=600)
    look = looks["https://www.example.com/"]
    assert (look.name, look.status, look.error, look.final_url, look.finished, look.visited, look.requests) == ("www.example.com", 200, None, "https://www.example.com/", True, True, 1)
    assert look.png == b"PNG of https://www.example.com/" and look.taken_at.endswith("Z") and look.reached_from == ["http://www.example.com/"] and browser.sizes == {(800, 600)}
    assert look.seen == {"status": 200, "title": "Home", "firewall": "Cloudflare"} and look.as_browser and look.account is None and (look.missing, look.marks) == ([], [])


@pytest.mark.parametrize("status, is_kept", [(200, True), (404, True), (403, True), (429, False), (500, False), (503, False)])
def test_the_page_as_its_scripts_made_it_is_kept_when_it_says_something(status, is_kept):
    www = "https://www.example.com/"
    _, visits, _ = visit([place("www")], {www: status}, max_pauses=0)
    assert visits.finished == ([(www + "now", status, f"<p>{status}".encode())] if is_kept else [])


def test_a_page_that_doesnt_say_what_it_became_still_has_its_picture():
    async def silent():
        return "silent"
    www = "https://www.example.com/"
    looks, visits, _ = visit([place("www")], browser=Browser(does={www: silent}))
    assert looks[www].png is not None and visits.finished == [] and looks[www].error is None


@pytest.mark.parametrize("status, shows, kept", [
    (None, "old", ("old", 200)),        # the next page was asked for, and the old one is still there
    (404, "old", ("old", 200)),         # its answer came, but it isn't shown yet
    (404, "new", ("new", 404)),
    (None, "new", ("new", 200)),        # it moves on once more, to itself
    (429, "new", None), (503, "new", None)])
def test_a_page_that_moves_on_during_its_picture_is_the_page_it_was(status, shows, kept):
    address = {"old": "https://www.example.com/", "new": "https://www.example.com/login"}
    looks, visits, _ = visit([place("www"), place("other")], browser=Browser(moves={address["old"]: (address["new"], status, address[shows])}))
    look = looks[address["old"]]
    assert (look.status, look.error, look.final_url, look.finished, look.png) == (200, None, address["old"], True, b"PNG of https://www.example.com/")
    assert [one for one in visits.finished if "www" in one[0]] == ([(address[kept[0]], kept[1], b"<p>moved")] if kept else [])
    assert looks["https://other.example.com/"].png          # and it costs the others nothing


def test_what_a_page_didnt_get_is_marked():
    www = "https://www.example.com/"
    loads = {www: [Wanted(www + "api", "call", "POST"), Wanted(www + "ping", "ping", "POST"), Wanted("https://api.provider.org/x", "call")]}
    look = visit([place("www")], browser=Browser(loads))[0][www]
    assert look.marks == [SENDS, ELSEWHERE] and look.pings == 1 and [one.url for one in look.missing] == [www + "api", "https://api.provider.org/x"] and look.png


@pytest.mark.parametrize("what, why, marks", [("call", "sends data", [SENDS]), ("call", "not allowed", [ELSEWHERE]), ("style", "failed", [UNSTYLED]), ("script", "too many files", [UNSTYLED]), ("image", "failed", []), ("font", "not allowed", []),
                                              ("document", "not allowed", []), ("call", "failed", [])])
def test_which_mark(what, why, marks):
    assert marks_of([NotGot("u", what, "GET", why)]) == marks


def test_no_more_pages_at_once_than_the_setting():
    places = [place(f"n{n}") for n in range(8)]
    assert visit(places, pages_at_once=3)[2].most == 3 and visit(places, pages_at_once=1)[2].most == 1


# --- pages that go wrong ---

@pytest.mark.parametrize("problem, status, error", [(PageCrashed("it crashed"), None, "it crashed"), (("picture", PageHangs("busy")), 200, "busy")])
def test_a_page_that_goes_wrong_costs_itself(problem, status, error):
    looks, _, _ = visit([place("bad"), place("good")], browser=Browser(does={"https://bad.example.com/": problem}))
    bad = looks["https://bad.example.com/"]
    assert (bad.status, bad.error, bad.png, bad.taken_at) == (status, error, None, None) and looks["https://good.example.com/"].png


def test_when_the_browser_ends_the_pages_that_were_open_are_tried_by_themselves():
    # one of the two takes the browser with it, every time; the other was only there
    bad, good = "https://bad.example.com/", "https://good.example.com/"
    browser = Browser(does={bad: [BrowserGone("x"), BrowserGone("x")], good: [BrowserGone("x"), None]})
    looks, visits, _ = visit([place("bad"), place("good"), place("last")], browser=browser)
    assert looks[bad].status is None and "made the browser end" in looks[bad].error and looks[good].status == 200 and looks[good].png
    assert sorted(browser.opened) == sorted([bad, bad, good, good, "https://last.example.com/"]) and visits.stalled is False


def test_those_are_opened_one_at_a_time():
    urls = [f"https://n{n}.example.com/" for n in range(4)]
    browser = Browser(does={url: [BrowserGone("x"), None] for url in urls})
    counts = []

    async def count():
        counts.append(browser.now)
    for url in urls:
        browser.does[url][1] = count
    visit([place(f"n{n}") for n in range(4)], browser=browser, pages_at_once=4)
    assert counts == [1, 1, 1, 1]


# --- pushing back ---

def test_after_too_many_requests_the_server_is_left_alone_and_the_page_opened_again():
    www = "https://www.example.com/"
    looks, visits, browser = visit([place("www")], {www: [429, httpx.Response(429, headers={"Retry-After": "60"}), 200]}, pause=30)
    assert looks[www].status == 200 and visits.slept == [30.0, 60.0] and browser.opened == [www] * 3 and len(looks) == 1


def test_a_server_that_keeps_saying_no_is_given_up_with_its_other_places():
    shared = [place("a", address="192.0.2.1"), place("b", address="192.0.2.1"), place("c", address="192.0.2.2")]
    looks, visits, _ = visit(shared, {"https://a.example.com/": 429, "https://b.example.com/": 429}, pages_at_once=1, max_pauses=1)
    assert sorted(one.name for one in visits.skipped) == ["a.example.com", "b.example.com"] and list(looks) == ["https://c.example.com/"] and visits.slept == [30.0]


def test_the_others_go_on_while_a_server_wants_rest():
    a, b, c = (f"https://{name}.example.com/" for name in "abc")
    places = [place("a", address="192.0.2.1"), place("b", address="192.0.2.1"), place("c", address="192.0.2.2")]
    looks, visits, browser = visit(places, {a: [429, 200]}, pages_at_once=1)
    assert browser.opened == [a, c, b, a] and visits.slept == [30.0] and {look.status for look in looks.values()} == {200} and len(looks) == 3
    assert any("waiting 30 seconds for its server" in text for text in visits.events)


def test_a_wait_is_said_once_for_all_who_wait_and_again_for_the_next_one():
    _, visits, _ = visit([place("a")])
    server = visits.servers.of("a.example.com")

    async def until_it_is_over(seconds):
        await asyncio.sleep(0.01)
        server.open_from = 0.0
    server.sleep = until_it_is_over

    async def go():
        for _ in range(2):
            server.open_from = server.clock() + 30
            await asyncio.gather(*(visits._wait_for(place("a")) for _ in range(3)))
    asyncio.run(go())
    assert [text for text in visits.events if "for its server" in text] == ["server: https://a.example.com/: waiting 30 seconds for its server; everything else is done or open"] * 2


def test_a_page_that_was_in_line_when_its_server_wanted_rest_is_opened_after_that():
    www, other = "https://www.example.com/", "https://other.example.com/"
    looks, visits, browser = visit([place("www"), place("other")], rests={"www.example.com": [300.0]}, pages_at_once=1)
    assert browser.opened == [www, other, www] and visits.slept == [300.0] and looks[www].status == 200 and visits.skipped == []
    # longer than is waited for
    looks, visits, browser = visit([place("www")], rests={"www.example.com": [601.0]})
    assert looks == {} and browser.opened == [www] and [one.url for one in visits.skipped] == [www] and visits.slept == []


@pytest.mark.parametrize("web, rests, slept", [({}, {"login.example.com": [300.0]}, 300.0), ({"https://login.example.com/": [429, 200]}, {}, 30.0)])
def test_a_page_that_is_sent_on_waits_for_the_server_it_ends_at(web, rests, slept):
    www, login, other = (f"https://{name}.example.com/" for name in ("www", "login", "other"))
    browser = Browser({www: [Wanted(login, "document", main=True)]})
    looks, visits, _ = visit([place("www"), place("other")], web, browser, rests, pages_at_once=1)
    assert browser.opened == [www, other, www] and visits.slept == [slept] and looks[www].status == 200


# --- a target that stops answering ---

def test_many_silent_pages_in_a_row_end_the_run():
    silent = httpx.ConnectError("refused")
    places = [place(f"n{n}") for n in range(9)]
    looks, visits, browser = visit(places, {one.url: silent for one in places[1:]}, stall_after=3, pages_at_once=1)
    assert visits.stalled and visits.silent == 3 and len(browser.opened) == 4
    # an answer in between starts the count again
    looks, visits, browser = visit(places, {one.url: silent for one in places if one.name[1] not in "258"}, stall_after=3, pages_at_once=1)
    assert not visits.stalled and len(looks) == 9


def test_a_page_that_isnt_one_is_no_silence():
    # it may not be asked, or it broke: that says nothing about whether the target still answers
    places = [place(f"n{n}") for n in range(4)]
    assert not visit(places, browser=Browser(does={one.url: PageCrashed("x") for one in places}), stall_after=2)[1].stalled


def test_the_places_that_were_lost_arent_tried_at_a_target_that_stopped():
    places = [place(f"n{n}") for n in range(4)]
    browser = Browser(does={places[0].url: [BrowserGone("x"), None]})
    _, visits, _ = visit(places, {one.url: httpx.ConnectError("x") for one in places[1:]}, browser, stall_after=3, pages_at_once=1)
    assert visits.stalled and browser.opened.count(places[0].url) == 1


# --- who we are ---

@pytest.mark.parametrize("settings, as_browser, agent", [({}, True, None), ({"as_browser": False}, False, None), ({"headers": ["X-A: 1", "user-AGENT: research"]}, False, "research")])
def test_who_a_place_met_is_written_down(settings, as_browser, agent):
    looks, _, _ = visit([place("www")], **settings)
    assert looks["https://www.example.com/"].as_browser is as_browser and own_agent(EidolonConfig(scope=["example.com"], **settings)) == agent


def test_places_share_a_server_when_an_address_does():
    config = EidolonConfig(scope=["example.com"], per_address=1)
    servers = servers_of([place("a", address="192.0.2.1"), place("a", "x", address="192.0.2.2"), place("b", address="192.0.2.2"), place("c")], config)
    assert servers.of("a.example.com") is servers.of("b.example.com") is not servers.of("c.example.com") and servers.count == 2
