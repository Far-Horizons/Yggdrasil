import asyncio
import json
import httpx
import pytest
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostHTTP import HttpClient
from Heimdall.HeimdallDecision import Rules
from Vor import VorAsking
from Vor.VorAsking import Asker
from Vor.VorConfig import VorConfig
from Vor.VorNames import Names
from Vor.VorResults import CUT_OFF, DNS_DATA, DONE, FAILED, PARTIAL, SKIPPED, Hit, Previous, SourceReport
from Vor.VorSource import OPTIONAL_KEY, REQUIRED_KEY, Answer, Question, Source


@pytest.fixture(autouse=True)
def paces(monkeypatch):
    # the pace of every client, noted instead of kept: Bifrost's own tests watch that it is, and here it would only take time
    asked_for = []

    def client(gate, timeout, concurrency, rate, *rest):
        asked_for.append((concurrency, rate))
        return HttpClient(gate, timeout, concurrency, None, *rest)
    monkeypatch.setattr(VorAsking, "HttpClient", client)
    return asked_for


class Made(Source):
    # a made-up source at a listed address: {"names": [...], "next": "2"}, pages at ?domain=...&page=...
    name, knows_from = "thc", DNS_DATA

    def __init__(self, **traits):
        for trait, value in traits.items():
            setattr(self, trait, value)

    def question(self, domain, place, key):
        return Question(f"https://ip.thc.org/{domain}" + (f"/{place}" if place else ""), {"X-Key": key} if key else {}, {"domain": domain} if getattr(self, "posts", False) else None)

    def read(self, domain, data, headers, place):
        return Answer([Hit(name) for name in data["names"]], data.get("next"), data.get("place"), data.get("missing", ""))


def page(*names, status=200, headers=None, **more):
    return httpx.Response(status, json={"names": list(names)} | more, headers=headers)


class Web:
    # "example.com" or "example.com/2" -> the answers in turn, the last one again and again
    def __init__(self, **pages):
        self.pages, self.asked = {name.replace("_", "."): list(answers) for name, answers in pages.items()}, []

    def __call__(self, request):
        path = request.url.path.strip("/")
        self.asked.append(request)
        answers = self.pages[path]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer.status_code, content=answer.content, headers=answer.headers)

    @property
    def paths(self):
        return [request.url.path.strip("/") for request in self.asked]


def run(web, source=None, domains=("example.com",), keys=None, continue_from=None, asked=None, scope=("*.example.com", "*.example.net"), **settings):
    config = VorConfig(**({"scope": list(scope), "source_rate": 1000, "http_timeout": 30} | settings))
    names, waits, events, answered, places = Names(config.scope), [], [], [], continue_from if continue_from is not None else {}
    report = SourceReport("thc", DNS_DATA)

    async def sleep(seconds):
        waits.append(seconds)

    async def go():
        asker = Asker(Gate(Rules(scope=config.scope), warn=events.append), config, keys or {}, names, Previous(places, asked if asked is not None else {}), lambda text, level=1: events.append(text), answered.append,
                      httpx.MockTransport(web), sleep, lambda: "2026-12-25T12:00:00Z")
        await asker.ask_all([source or Made()], [report], list(domains))
    asyncio.run(go())
    run.names, run.waits, run.events, run.answered, run.places = names, waits, events, sum(answered), places
    return report


def test_every_page_of_every_domain_is_asked_for():
    web = Web(**{"example_com": [page("a.example.com", next="2")], "example_com/2": [page("b.example.com", "a.example.com")], "example_net": [page("c.example.net")]})
    report = run(web, domains=["example.com", "example.net"])
    assert (report.outcome, report.message, report.requests, run.answered) == (DONE, "", 3, 2)
    assert sorted(run.names.found) == ["a.example.com", "b.example.com", "c.example.net"]
    assert web.paths == ["example.com", "example.com/2", "example.net"]
    assert "thc: 2 names about example.com, 1 new" in run.events


def test_the_question_goes_out_with_its_key_as_get_or_post():
    web = Web(example_com=[page()])
    run(web, Made(key=OPTIONAL_KEY), keys={"thc": "abc"})
    run(web, Made(posts=True))
    assert [(asked.method, asked.headers.get("x-key")) for asked in web.asked] == [("GET", "abc"), ("POST", None)]


@pytest.mark.parametrize("keys, outcome", [({}, SKIPPED), ({"chaos": "x"}, SKIPPED), ({"thc": "x"}, DONE)])
def test_a_source_that_needs_a_key_is_skipped_without_it(keys, outcome):
    web = Web(example_com=[page()])
    report = run(web, Made(key=REQUIRED_KEY), keys=keys, keys_path="my-keys.toml")
    assert report.outcome == outcome and len(web.asked) == (outcome == DONE) and run.answered == 1
    assert ("it needs a key (thc in my-keys.toml)" == report.message) is (outcome == SKIPPED)


# --- when it goes wrong ---

@pytest.mark.parametrize("bad, why", [
    (httpx.Response(502), "it answers 502"), (httpx.Response(408), "it answers 408"), (httpx.ConnectError("no route"), "ConnectError: no route"),
    (httpx.ReadTimeout("x"), "timeout"), (httpx.Response(200, text="<html>"), "its answer isn't JSON"), (httpx.Response(200, text="[" * 200_000), "its answer isn't JSON"),
])
def test_what_can_pass_is_tried_again_with_longer_waits(bad, why):
    report = run(Web(example_com=[bad, bad, page("a.example.com")]), source_rate=2)
    assert (report.outcome, report.requests, run.waits) == (DONE, 3, [1.0, 2.0])
    report = run(Web(example_com=[bad]), source_rate=2)
    assert (report.outcome, report.message, report.requests, run.waits) == (FAILED, why, 3, [1.0, 2.0])


def test_the_number_of_tries_is_a_setting_and_no_wait_is_longer_than_a_request():
    report = run(Web(example_com=[httpx.Response(500)]), tries=1)
    assert (report.requests, run.waits) == (1, [])
    run(Web(example_com=[httpx.Response(500)]), tries=4, source_rate=1, http_timeout=5)
    assert run.waits == [2.0, 4.0, 5.0]


def test_the_waits_follow_the_sources_own_pace():
    # its limit of 2 per second counts here, not the 1,000 of the setting
    run(Web(example_com=[httpx.Response(500)]), Made(most_per_second=2), tries=2)
    assert run.waits == [1.0]


@pytest.mark.parametrize("settings, own, rate", [(0.5, None, 0.5), (0.5, 4 / 60, 4 / 60), (0.1, 0.5, 0.1)])
def test_requests_go_one_at_a_time_at_the_lowest_rate(paces, settings, own, rate):
    run(Web(example_com=[page()]), Made(most_per_second=own), source_rate=settings)
    assert paces == [(1, rate)]


@pytest.mark.parametrize("bad, why", [(httpx.Response(400), "it answers 400"), (httpx.Response(404), "it answers 404"), (httpx.Response(302, headers={"Location": "https://ip.thc.org/x"}), "it answers 302")])
def test_what_wont_pass_isnt_tried_again_but_the_next_domain_is(bad, why):
    web = Web(example_com=[bad], example_net=[page("a.example.net")])
    report = run(web, domains=["example.com", "example.net"])
    assert (report.outcome, report.message, web.paths) == (PARTIAL, f"example.com: {why}", ["example.com", "example.net"])


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("keys", [{}, {"thc": "x"}])
def test_a_refused_key_ends_that_source(status, keys):
    web = Web(example_com=[httpx.Response(status)], example_net=[page()])
    report = run(web, Made(key=OPTIONAL_KEY), domains=["example.com", "example.net"], keys=keys)
    assert (report.outcome, report.requests, run.answered) == (FAILED, 1, 2)
    assert report.message == f"example.com: it refuses the request ({status})" + ("; is its key right?" if keys else "") + "; not asked about example.net: they go first next time"


@pytest.mark.parametrize("headers, waits", [({"Retry-After": "7"}, [7.0, 7.0]), ({"Retry-After": "3600"}, []), ({"Retry-After": "30"}, [30.0, 30.0]),
                                            ({}, [2.0, 4.0]), ({"Retry-After": "Fri, 25 Dec 2026 09:08:52 GMT"}, [2.0, 4.0])])
def test_a_limit_is_waited_for_when_thats_short_and_ends_that_source(headers, waits):
    web = Web(**{"example_com": [page("a.example.com", next="2")], "example_com/2": [httpx.Response(429, headers=headers)], "example_net": [page()]})
    report = run(web, domains=["example.com", "example.net"], source_rate=1)
    assert (report.outcome, report.message, run.waits) == (PARTIAL, "example.com: its limit is reached; not asked about example.net: they go first next time", waits)
    assert list(run.names.found) == ["a.example.com"] and "example.net" not in web.paths


def test_a_domain_it_never_heard_of_is_an_answer():
    report = run(Web(example_com=[httpx.Response(404)]), Made(knows_nothing=frozenset({404})))
    assert (report.outcome, report.message, report.requests) == (DONE, "", 1)


def test_an_answer_of_another_shape_isnt_asked_again():
    report = run(Web(example_com=[httpx.Response(200, json={"hosts": []})]))
    assert report.outcome == FAILED and report.requests == 1 and "doesn't look the way it should (KeyError" in report.message


def test_an_answer_that_is_too_large_isnt_half_read(monkeypatch):
    monkeypatch.setattr("Vor.VorAsking.MOST_ANSWER", 1024 ** 2)
    report = run(Web(example_com=[httpx.Response(200, text="[]" + " " * 1024 ** 2)]))
    assert (report.outcome, report.message, report.requests) == (FAILED, "its answer is larger than 1 MB", 1)


def test_what_a_source_holds_back_makes_it_partial():
    report = run(Web(example_com=[page("a.example.com", missing="only half")]))
    assert (report.outcome, report.message) == (PARTIAL, "only half")


# --- pages without an end ---

def test_pages_stop_at_the_setting():
    web = Web(**{"example_com": [page("a.example.com", next="2")], "example_com/2": [page("b.example.com", next="3")], "example_com/3": [page()]})
    report = run(web, max_pages=2)
    assert (report.outcome, report.message, report.requests) == (PARTIAL, "stopped after 2 pages (max_pages)", 2)
    assert run(web, max_pages=3).outcome == DONE


def test_pages_that_go_in_a_circle_end():
    web = Web(**{"example_com": [page("a.example.com", next="2")], "example_com/2": [page(next="3")], "example_com/3": [page(next="2")]})
    report = run(web)
    assert (report.outcome, report.message, report.requests) == (PARTIAL, "it keeps sending the same pages", 3)


# --- going on where the last run stopped (decision CO8) ---

def test_a_source_that_can_goes_on_where_it_stopped():
    web = Web(**{"example_com/7": [page("b.example.com", next="9", place="9")], "example_com/9": [httpx.Response(429, headers={"Retry-After": "3600"})]})
    report = run(web, Made(continues=True), continue_from={"thc": {"example.com": "7", "example.net": "3"}, "other": {"x": "1"}})
    assert web.paths == ["example.com/7", "example.com/9"] and report.outcome == PARTIAL
    # its place moved on with the page that did come, and nothing else was touched
    assert run.places == {"thc": {"example.com": "9", "example.net": "3"}, "other": {"x": "1"}}


def test_a_source_that_cant_starts_over():
    web = Web(example_com=[page("a.example.com")])
    run(web, continue_from={"thc": {"example.com": "7"}})
    assert web.paths == ["example.com"] and run.places == {"thc": {"example.com": "7"}}


# --- stopping, and several at once ---

def test_a_source_that_is_cut_off_says_so_and_keeps_what_it_gave():
    names, places, report = Names(["*.example.com"]), {}, SourceReport("thc", DNS_DATA)
    config = VorConfig(scope=["*.example.com"], source_rate=1000)

    async def answer(request):
        if request.url.path.endswith("/2"):
            await asyncio.sleep(30)
        return page("a.example.com", next="2", place="2")

    async def go():
        asker = Asker(Gate(Rules(scope=config.scope)), config, {}, names, Previous(places), stand_in=httpx.MockTransport(answer))
        task = asyncio.create_task(asker.ask_all([Made(continues=True)], [report], ["example.com"]))
        await asyncio.sleep(0.1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    assert (report.outcome, report.requests, list(names.found), places) == (CUT_OFF, 2, ["a.example.com"], {"thc": {"example.com": "2"}})


def test_sources_are_asked_side_by_side_and_one_that_fails_doesnt_stop_the_others():
    config, names = VorConfig(scope=["*.example.com"], source_rate=1000, tries=1), Names(["*.example.com"])
    both, waiting = asyncio.Event(), []

    async def answer(request):
        # neither gets an answer before both have asked
        waiting.append(request.url.path)
        if len(waiting) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), 5)
        return httpx.Response(500) if "bad" in request.headers.get("x-key", "") else page("a.example.com")
    good, bad = Made(), Made(name="chaos", key=REQUIRED_KEY)
    reports = [SourceReport("thc", DNS_DATA), SourceReport("chaos", DNS_DATA)]
    asyncio.run(Asker(Gate(Rules(scope=config.scope)), config, {"chaos": "bad"}, names, Previous(), stand_in=httpx.MockTransport(answer)).ask_all([good, bad], reports, ["example.com"]))
    assert [report.outcome for report in reports] == [DONE, FAILED] and list(names.found) == ["a.example.com"]


def test_a_mistake_in_the_code_isnt_a_source_that_failed():
    class Broken(Made):
        def question(self, *_):
            raise ZeroDivisionError
    with pytest.raises(ZeroDivisionError):
        run(Web(), Broken())


def test_an_answer_that_breaks_off_is_tried_again_and_never_half_read(monkeypatch):
    from Bifrost.BifrostHTTP import Page
    pages = [Page("u", status=200, body=b'{"names": ["a.exam', cut=True, broken="timeout"), Page("u", status=200, body=b'{"names": ["a.example.com"]}')]

    async def get(self, *args, **kwargs):
        return pages.pop(0)
    monkeypatch.setattr(HttpClient, "get", get)
    report = run(Web())
    assert report.outcome == DONE and list(run.names.found) == ["a.example.com"] and any("broke off: timeout" in event for event in run.events)


# --- the logic review of 2026-12-25 ---

def test_the_domains_that_waited_longest_go_first():
    # ten requests an hour and twelve domains: with a fixed order the last two were never asked (RV3)
    domains = ["a.net", "b.net", "c.net", "d.net"]
    web = Web(**{domain.replace(".", "_"): [page()] for domain in domains})
    asked = {"thc": {"a.net": "2026-12-24T00:00:00Z", "b.net": "2026-12-20T00:00:00Z", "d.net": "2026-12-22T00:00:00Z"}}
    run(web, domains=domains, asked=asked)
    assert web.paths == ["c.net", "b.net", "d.net", "a.net"] and set(asked["thc"].values()) == {"2026-12-25T12:00:00Z"}


def test_the_domains_there_was_no_room_for_are_named_and_keep_their_turn():
    domains = [f"n{n}.net" for n in range(8)]
    web = Web(n0_net=[page("a.example.com")], n1_net=[page(status=429, headers={"Retry-After": "3600"})])
    asked = {}
    report = run(web, domains=domains, asked=asked)
    assert report.outcome == PARTIAL and report.message == "n1.net: its limit is reached; not asked about n2.net, n3.net, n4.net, n5.net, n6.net and 1 more: they go first next time"
    assert asked == {"thc": {"n0.net": "2026-12-25T12:00:00Z"}}


@pytest.mark.parametrize("odd", [{"a": 1}, 7, "\ud800", "x" * 70_000, "a\nb"])
@pytest.mark.parametrize("which", ["next", "place"])
def test_a_next_page_nobody_can_ask_for_is_a_message(which, odd):
    web = Web(example_com=[httpx.Response(200, text=json.dumps({"names": ["a.example.com"], which: odd}))])
    report = run(web, Made(continues=True))
    assert report.outcome == FAILED and "what it says about its next page can't be used" in report.message and run.places == {"thc": {}}
