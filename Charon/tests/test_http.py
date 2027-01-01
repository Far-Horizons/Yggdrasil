import asyncio
import dataclasses
import re
import ssl
import tempfile
import zlib
import httpx
import time
from types import SimpleNamespace
import pytest
from Modgud.ModgudConfig import ModgudConfig
from Modgud.ModgudKnowledge import Knowledge
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostHTTP import HttpClient
from Charon.CharonConfig import CharonConfig
from Charon.CharonHTTP import HttpChecker, fingerprint_hit
from Fulla.FullaCollection import Collection
from Fulla.FullaList import CopyList
from Gna.Gna import Gna
from Heimdall.HeimdallDecision import Rules
from Charon.CharonJudge import judge
from Charon.CharonResults import NEEDS_REVIEW, NOT_CLAIMABLE, OUTSIDE_PATHS, TOO_MANY, Candidate, DnsCheck, Finding, HttpResult, Kind, Provider, ProviderMatch, Record
from common.path_scope import PathScope

# Every test hands the checker an httpx.MockTransport: nothing is sent. Names are under example.com: nothing here is real.
# How a request is sent, over real connections to this machine, is tested where that happens: Bifrost/tests/test_http.py


def provider(name, *texts, status=None, patterns=("provider.net",), source="curated"):
    return Provider(name=name, source=source, cname_patterns=patterns, takeover="http", status="vulnerable",
                    body_patterns=tuple(re.compile(re.escape(t)) for t in texts), http_status=status, how_to_claim="...",
                    sources=("https://example.com/",))


def finding(name="shop.example.com", curated=None, community=None, kind=Kind.RESOLVES, address="192.0.2.9"):
    candidate = Candidate(name=name, source="input", kind=kind, records=[Record(name, "CNAME", "x.provider.net"), Record("x.provider.net", "AAAA" if ":" in address else "A", address)], target="x.provider.net")
    matches = {}
    if curated:
        matches["curated"] = ProviderMatch(provider=curated, host="x.provider.net", pattern="provider.net")
    if community:
        matches["community"] = ProviderMatch(provider=community, host="x.provider.net", pattern="provider.net")
    return Finding(candidate=candidate, matches=matches, dns=DnsCheck(target="exists", domain="provider.net", domain_status=None, own_zone=False))


class Clock:
    """Time that only passes when somebody waits for a server."""

    def __init__(self):
        self.now, self.slept = 100.0, []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def folder(monkeypatch):
    # where a test's copies are
    with tempfile.TemporaryDirectory() as made:
        monkeypatch.setitem(globals(), "FOLDER", made)
        yield made


FOLDER = None


def checker(handler, sources="both", community=(), headers=(), events=None, rate=1000, clock=None, folder=None, **settings):
    config = CharonConfig(**({"scope": ["*.example.com"], "fingerprint_sources": sources, "http_rate": rate} | settings))
    gate = Gate(Rules(scope=["*.example.com"], headers=list(headers)))
    client = HttpClient(gate, 1, config.http_concurrency, config.http_rate, stand_in=httpx.MockTransport(handler), as_browser=config.as_browser)
    gna = Gna(client, Collection(folder or FOLDER), CopyList(None), "Charon", None)
    clock = clock or Clock()
    return HttpChecker(gna, config, list(community), (events if events is not None else []).append, clock, clock.sleep)


def pages(table):
    # url -> (status, body, headers); anything else 404 with an empty page
    asked = []

    def handler(request):
        asked.append(str(request.url))
        status, body, headers = table.get(str(request.url), (404, "", {}))
        return httpx.Response(status, text=body, headers=headers)
    handler.asked = asked
    return handler


# --- fingerprints ---

def test_a_fingerprint_is_found_in_the_page():
    assert fingerprint_hit(provider("S3", "NoSuchBucket"), 404, "<Code>NoSuchBucket</Code>") == "NoSuchBucket"


def test_a_fingerprint_with_a_status_needs_that_status():
    s3 = provider("S3", "NoSuchBucket", status=404)
    assert fingerprint_hit(s3, 200, "NoSuchBucket") is None
    assert fingerprint_hit(s3, 404, "NoSuchBucket") == "NoSuchBucket"


def test_no_response_or_no_fingerprint_finds_nothing():
    assert fingerprint_hit(provider("S3", "NoSuchBucket"), None, "NoSuchBucket") is None
    assert fingerprint_hit(provider("Empty"), 404, "anything") is None


# --- requests ---

def test_https_then_http_are_asked_and_their_pages_matched():
    handler = pages({"https://shop.example.com/": (404, "<Code>NoSuchBucket</Code>", {})})
    found = finding(curated=provider("S3", "NoSuchBucket"))
    checker(handler, sources="curated").run([found])
    assert handler.asked == ["https://shop.example.com/", "http://shop.example.com/"]
    assert [(r.status, r.matched) for r in found.http] == [(404, {"curated": "NoSuchBucket"}), (404, {"curated": None})]


def test_only_resolves_candidates_are_asked():
    handler = pages({})
    findings = [finding(kind=Kind.DANGLING), finding(kind=Kind.DANGLING_WILDCARD), finding()]
    checker(handler).run(findings)
    assert [f.http is not None for f in findings] == [False, False, True]


@pytest.mark.parametrize("elsewhere", ["https://elsewhere.example.org/", "https://elsewhere.example.com/"])
def test_a_redirect_is_recorded_not_followed_also_inside_the_scope(elsewhere):
    handler = pages({"https://shop.example.com/": (301, "", {"Location": elsewhere})})
    found = finding()
    checker(handler).run([found])
    assert (found.http[0].status, found.http[0].redirect) == (301, elsewhere) and elsewhere not in handler.asked


def copies():
    with Collection(FOLDER) as kept:
        return {copy.url: (copy, kept.read(copy.body)) for copy in kept.index.find("1")}


def test_all_of_a_page_is_kept_and_only_its_beginning_is_looked_through():
    late = "x" * 3000 + "NoSuchBucket"
    found = finding(curated=provider("S3", "NoSuchBucket"))
    checker(pages({"https://shop.example.com/": (404, late, {})}), fingerprint_body=2000).run([found])
    assert len(found.http[0].body) == 2000 and found.http[0].matched["curated"] is None
    copy, body = copies()["https://shop.example.com/"]
    assert body == late.encode() and (copy.asked_by, copy.whole, copy.cut, copy.most) == ("Charon", True, False, 512 * 1024)


def test_reading_stops_after_max_body():
    # the cap is about not downloading a huge page, so it's counted in chunks pulled from the server
    pulled = []

    async def chunks():
        for i in range(1000):
            pulled.append(i)
            yield b"x" * 1024

    checker(lambda request: httpx.Response(200, content=chunks()), max_body=65536, fingerprint_body=65536).run([finding()])
    assert len(pulled) <= 2 * 65    # two requests (https and http), each stops at max_body, far from 2 x 1000


# Since Gna's step GF-8 Charon reads 512 KB, so that Muninn can use the page. This is how it was before: 64 KB read, and all of that looked through
OLD_MOST = 64 * 1024
TEXT = b"There isn't a GitHub Pages site here."


async def broken_after(size, error=httpx.ReadError("reset")):
    for _ in range(size // 1024):
        yield b"x" * 1024
    raise error


def packed(body, damaged_from=None):
    data = zlib.compress(body, 0)
    return data if damaged_from is None else data[:damaged_from] + b"\xff" * 2000


SAME = {
    "at the start": lambda: httpx.Response(404, content=TEXT + b"x" * 300_000),
    "the last that fits": lambda: httpx.Response(404, content=b"x" * (OLD_MOST - len(TEXT)) + TEXT + b"x" * 1000),
    "one byte too far": lambda: httpx.Response(404, content=b"x" * (OLD_MOST - len(TEXT) + 1) + TEXT + b"x" * 1000),
    "right behind it": lambda: httpx.Response(404, content=b"x" * OLD_MOST + TEXT),
    "far behind it": lambda: httpx.Response(404, content=b"x" * 400_000 + TEXT),
    "more than is read now": lambda: httpx.Response(404, content=TEXT + b"x" * 700_000),
    "exactly 64 KB": lambda: httpx.Response(404, content=TEXT + b"x" * (OLD_MOST - len(TEXT))),
    "half a letter at the end": lambda: httpx.Response(404, content=b"x" * (OLD_MOST - 1) + "é".encode() + TEXT),
    "two bytes per letter": lambda: httpx.Response(404, headers={"Content-Type": "text/html; charset=utf-16-le"}, content=(TEXT.decode() + "x" * 100_000).encode("utf-16-le")),
    "two bytes per letter, too far": lambda: httpx.Response(404, headers={"Content-Type": "text/html; charset=utf-16-le"}, content=("x" * 40_000 + TEXT.decode()).encode("utf-16-le")),
    "breaks off later": lambda: httpx.Response(404, content=broken_after(100_000)),
    "breaks off before": lambda: httpx.Response(404, content=broken_after(10_000)),
    "too slow after the first part": lambda: httpx.Response(404, content=broken_after(100_000, httpx.ReadTimeout("slow"))),
    "packed": lambda: httpx.Response(404, headers={"Content-Encoding": "deflate"}, stream=Packed(packed(TEXT + b"x" * 200_000))),
    "packed, and damaged further on": lambda: httpx.Response(404, headers={"Content-Encoding": "deflate"}, stream=Packed(packed(TEXT + b"x" * 200_000, 150_000))),
    "an ordinary page": lambda: httpx.Response(200, content=b"<title>Home</title>" * 9000),
    "a redirect": lambda: httpx.Response(302, headers={"Location": "https://elsewhere.example.org/"}, content=b"x" * 100_000),
    "a refusal": lambda: httpx.Response(403, content=b"no"),
    "nothing": lambda: httpx.Response(404),
}


class Packed(httpx.AsyncByteStream):
    def __init__(self, data):
        self.data = data

    async def __aiter__(self):
        for start in range(0, len(self.data), 1000):
            yield self.data[start:start + 1000]


@pytest.mark.parametrize("https", SAME)
@pytest.mark.parametrize("http", ["at the start", "far behind it", "a redirect"])
def test_reading_more_of_a_page_never_changes_a_verdict(https, http):
    def handler(request):
        return SAME[https if request.url.scheme == "https" else http]()

    def judged(found):
        judge(found, ["curated", "community"])
        return found.verdict, found.score, found.evidence, found.next_step, found.opinions, [{name: value for name, value in vars(one).items()} for one in found.http], found.matches
    github = provider("GitHub Pages", TEXT.decode())
    now = finding(curated=github)
    checker(handler, community=[GITHUB]).run([now])

    before = finding(curated=github)
    one = checker(handler, community=[GITHUB])

    async def as_it_was():
        before.http = []
        async with one.client:
            for scheme in ("https", "http"):
                page = await one.client.get(f"{scheme}://shop.example.com/", any_certificate=True, most=OLD_MOST)
                result = HttpResult(url=page.url, status=page.status, redirect=page.redirect, tls_error=page.tls_error, error=page.error, body=page.text, refused=page.refused)
                one._match(before, result)
                before.http.append(result)
    asyncio.run(as_it_was())
    assert judged(now) == judged(before)
    assert now.http[0].status is not None


def test_both_sides_of_that_comparison_are_there():
    # or it could say "the same" about pages that were never read
    found = {}
    for what in SAME:
        one = finding(curated=provider("GitHub Pages", TEXT.decode()))
        checker(lambda request: SAME[what]()).run([one])
        found[what] = one.http[0].matched["curated"] is not None
    assert {what for what, hit in found.items() if hit} == {"at the start", "the last that fits", "more than is read now", "exactly 64 KB", "two bytes per letter", "packed", "packed, and damaged further on"}


def test_an_unknown_charset_is_read_as_utf8():
    def handler(request):
        return httpx.Response(404, content="Repository not found".encode(), headers={"Content-Type": "text/html; charset=no-such-charset"})
    found = finding(curated=provider("Bitbucket", "Repository not found"))
    checker(handler).run([found])
    assert found.http[0].matched["curated"] == "Repository not found"


@pytest.mark.parametrize("error, expected", [(httpx.ReadTimeout("slow"), "timeout"), (httpx.ConnectError("refused"), "ConnectError: refused")])
def test_no_response_is_an_error(error, expected):
    def handler(request):
        raise error
    found = finding(curated=provider("S3", "NoSuchBucket"))
    checker(handler).run([found])
    assert [(r.status, r.error, r.tls_error, r.matched["curated"]) for r in found.http] == [(None, expected, None, None)] * 2


def test_the_headers_are_sent_and_the_user_agent_can_be_replaced():
    seen = []

    def handler(request):
        seen.append(request.headers)
        return httpx.Response(404)
    checker(handler, headers=["X-Bug-Bounty: me"]).run([finding()])
    assert "Chrome/" in seen[0]["user-agent"] and seen[0]["x-bug-bounty"] == "me"          # Eidolon's decision SH21
    checker(handler, headers=["X-Bug-Bounty: me"], as_browser=False).run([finding()])
    assert seen[-1]["user-agent"] == "Mozilla/5.0 (compatible; Yggdrasil)" and seen[-1]["x-bug-bounty"] == "me"
    checker(handler, headers=["User-Agent: research"]).run([finding()])
    assert seen[-1]["user-agent"] == "research"


def test_at_most_http_concurrency_requests_wait_at_once():
    waiting, most = [], []

    async def handler(request):
        waiting.append(request)
        most.append(len(waiting))
        await asyncio.sleep(0.01)
        waiting.remove(request)
        return httpx.Response(404)
    checker(handler, http_concurrency=3).run([finding(f"n{i}.example.com", address=f"192.0.2.{i}") for i in range(8)])
    assert max(most) == 3


# --- recognising a service by its page alone (decision H2) ---

GITHUB = provider("Github", "There isn't a GitHub Pages site here.", patterns=(), source="community")


def test_the_community_list_recognises_a_service_by_its_page():
    handler = pages({"https://shop.example.com/": (404, "There isn't a GitHub Pages site here.", {})})
    found = finding()
    checker(handler, community=[GITHUB]).run([found])
    match = found.matches["community"]
    assert (match.provider.name, match.matched_by, match.host, match.pattern) == ("Github", "fingerprint", "shop.example.com", None)
    # recognised on the https page, the http page is checked against the same service
    assert [r.matched["community"] for r in found.http] == ["There isn't a GitHub Pages site here.", None]


def test_a_community_match_by_cname_is_not_replaced_by_the_page():
    handler = pages({"https://shop.example.com/": (404, "There isn't a GitHub Pages site here.", {})})
    by_cname = provider("Other", "Nothing here", source="community")
    found = finding(community=by_cname)
    checker(handler, community=[GITHUB]).run([found])
    assert found.matches["community"].provider.name == "Other" and found.http[0].matched["community"] is None


def test_entries_with_cname_patterns_never_match_by_page():
    handler = pages({"https://shop.example.com/": (404, "NoSuchBucket", {})})
    found = finding()
    checker(handler, community=[provider("AWS/S3", "NoSuchBucket", source="community")]).run([found])
    assert "community" not in found.matches


def test_no_page_matching_when_the_community_list_isnt_used():
    handler = pages({"https://shop.example.com/": (404, "There isn't a GitHub Pages site here.", {})})
    found = finding()
    checker(handler, sources="curated", community=[GITHUB]).run([found])
    assert found.matches == {} and found.http[0].matched == {"curated": None}


# --- a refused request ---

def test_a_name_outside_the_scope_is_never_asked_and_says_so():
    # Charon drops those before it gets here; should it ever forget, the gate doesn't
    handler = pages({})
    found = finding(name="shop.example.org")
    checker(handler).run([found])
    assert handler.asked == [] and [(r.refused, r.status, r.error) for r in found.http] == [(True, None, "not sent: shop.example.org isn't in scope")] * 2


# --- generic fingerprints (checkpoint M1, decision CH2) ---

NGINX_404 = "<html><head><title>404 Not Found</title></head><body><center><h1>404 Not Found</h1></center><hr><center>nginx</center></body></html>"


def test_an_ordinary_404_page_is_not_recognised_as_a_service():
    # before CH2: Cargo Collective's fingerprint is "404 Not Found", so nginx's 404 "was" Cargo Collective, vulnerable
    cargo = provider("Cargo Collective", "404 Not Found", patterns=(), source="community")
    handler = pages({"https://shop.example.com/": (404, NGINX_404, {})})
    found = finding()
    checker(handler, community=[cargo]).run([found])
    assert "community" not in found.matches


def test_a_specific_fingerprint_is_still_recognised_next_to_a_generic_one():
    cargo = provider("Cargo Collective", "404 Not Found", patterns=(), source="community")
    handler = pages({"https://shop.example.com/": (404, "<title>404 Not Found</title> There isn't a GitHub Pages site here.", {})})
    found = finding()
    checker(handler, community=[cargo, GITHUB]).run([found])
    assert found.matches["community"].provider.name == "Github"


def test_the_shipped_community_list_has_three_generic_page_fingerprints():
    from Charon.CharonConfig import CharonConfig
    from Charon.CharonHTTP import is_generic
    from Charon.CharonProviders import load_community
    community = load_community(CharonConfig(scope=["example.com", "*.example.com"]).community_path)
    generic = {p.name for p in community if not p.cname_patterns and p.body_patterns and is_generic(p)}
    assert generic == {"Cargo Collective", "Fly.io", "Unbounce"}


# --- pacing and the User-Agent (Heimdall step H3) ---

def test_a_user_agent_in_any_case_replaces_ours_instead_of_going_next_to_it():
    # a target file may write "user-agent: ..." in lower case; only one User-Agent may go out
    seen = []

    def handler(request):
        seen.append(request.headers.get_list("user-agent"))
        return httpx.Response(404)
    checker(handler, headers=["user-agent: research-bot"]).run([finding()])
    assert seen[0] == ["research-bot"]


class CountingPace:
    def __init__(self):
        self.waits = 0

    def next_free(self, now):
        return now

    def claim(self, start):
        self.waits += 1


def test_every_request_waits_for_its_turn_a_retry_without_the_certificate_check_too():
    calls = {}

    def handler(request):
        # the first try of each page fails on its certificate, the second (unchecked) gets the page
        calls[str(request.url)] = calls.get(str(request.url), 0) + 1
        if calls[str(request.url)] == 1:
            raise httpx.ConnectError("refused") from ssl.SSLCertVerificationError("certificate is for another name")
        return httpx.Response(404)
    http = checker(handler)
    http.client._pace = CountingPace()
    http.run([finding()])
    assert http.requests == 4 and http.client._pace.waits == 4      # https and http, each tried twice


def test_requests_start_no_faster_than_the_rate():
    http = checker(lambda request: httpx.Response(404), rate=50)
    started = time.monotonic()
    http.run([finding(name=f"n{i}.example.com") for i in range(3)])      # 6 requests: 5 intervals of 1/50 s
    assert http.requests == 6 and time.monotonic() - started >= 5 / 50


# --- a part of a website ---

def test_a_front_page_outside_the_path_scope_isnt_asked_for_and_the_verdict_says_so():
    handler, warnings = pages({}), []
    found = finding(curated=provider("S3", "NoSuchBucket"))
    one = checker(handler, sources="curated")
    one.client.gate.rules = dataclasses.replace(one.client.gate.rules, paths=(PathScope(include=("shop.example.com/app",)),))
    one.client.gate.warn = warnings.append
    one.run([found])
    assert handler.asked == [] and warnings == [] and [(r.url, r.error, r.refused) for r in found.http] == [
        ("https://shop.example.com/", OUTSIDE_PATHS, True), ("http://shop.example.com/", OUTSIDE_PATHS, True)]
    found.dns = SimpleNamespace(changed=None, target="exists", own_zone=False, domain=None, domain_status=None, rdap=None)
    judge(found, ["curated"])
    assert found.verdict == NEEDS_REVIEW and "Only a part of shop.example.com is in scope" in found.next_step


# --- a server that says "too many requests" (Gna's decision RQ17) ---

S3 = provider("S3", "NoSuchBucket")
UNCLAIMED = httpx.Response(404, text="<Code>NoSuchBucket</Code>")
BOTH = ("https://shop.example.com/", "http://shop.example.com/")


def busy(retry_after=None, text="error 1015"):
    return httpx.Response(429, headers={"Retry-After": str(retry_after)} if retry_after is not None else {}, text=text)


def in_turn(table):
    # url -> its answers in turn, the last one again and again; anything else is an ordinary page
    asked = []

    def handler(request):
        asked.append(str(request.url))
        answers = table.get(str(request.url), [httpx.Response(200, text="Home")])
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        return httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)
    handler.asked = asked
    return handler


def one_after(handler, found=None, events=None, before=None, clock=None, **settings):
    found, clock = found or finding(curated=S3), clock or Clock()
    one = checker(handler, sources="curated", events=events, clock=clock, **settings)
    if before is not None:
        before(one, clock)
    one.run([found])
    judge(found, ["curated"])
    return found, clock


@pytest.mark.parametrize("busy_ones", [BOTH, BOTH[:1], BOTH[1:]])
def test_a_page_its_server_refused_is_asked_for_again_later(busy_ones):
    # both pages, or one of the two
    handler = in_turn({url: [busy(60), UNCLAIMED] if url in busy_ones else [UNCLAIMED] for url in BOTH})
    found, clock = one_after(handler)
    assert (found.verdict, found.score, [r.status for r in found.http]) == ("claimable", 85, [404, 404])
    assert clock.slept == [60.0] * len(busy_ones) and len(handler.asked) == 2 + len(busy_ones)


@pytest.mark.parametrize("other", [httpx.Response(200, text="Home"), httpx.Response(301, headers={"Location": "https://shop.example.com/"}), httpx.Response(403), httpx.Response(404)])
@pytest.mark.parametrize("busy_ones", [BOTH, BOTH[:1], BOTH[1:]])
def test_a_refusal_never_makes_a_name_look_claimed(busy_ones, other):
    # its server never stops saying no. The text of the refusal isn't the service's page either
    handler = in_turn({url: [busy(text="NoSuchBucket")] if url in busy_ones else [other] for url in BOTH})
    found, clock = one_after(handler, max_pauses=1)
    assert found.verdict == NEEDS_REVIEW and "again later" in found.next_step and "too many requests" in found.evidence[-1].text and found.score == 40
    refused = [r for r in found.http if r.too_many]
    assert {r.url for r in refused} >= set(busy_ones) and all(r.matched == {"curated": None} for r in refused) and all(r.url in found.evidence[-1].text for r in refused)
    # without the refusal it would have been
    if busy_ones != BOTH:
        assert one_after(in_turn({url: [other] for url in BOTH}))[0].verdict == NOT_CLAIMABLE or other.status_code == 301


def test_the_page_that_was_seen_still_counts():
    found, _ = one_after(in_turn({BOTH[0]: [busy()], BOTH[1]: [UNCLAIMED]}), max_pauses=0)
    assert found.http[1].too_many and found.verdict == NEEDS_REVIEW        # given up after the first: the second isn't asked any more
    found, _ = one_after(in_turn({BOTH[0]: [UNCLAIMED], BOTH[1]: [busy()]}), max_pauses=0)
    assert (found.verdict, found.score) == ("claimable", 80)


def resting(tmp_path, seconds):
    # its server said so to another module, before this name is asked: a name on the same address is enough. Modgud's clock is the test's
    def before(one, clock):
        one.client.gate.knowledge = Knowledge(tmp_path, ModgudConfig(), clock)
        one.client.gate.knowledge.refused(["192.0.2.9", "shop.example.com"], 0, seconds)
    return before


def test_a_name_whose_server_wants_rest_already_is_waited_for(tmp_path):
    handler, events = in_turn({url: [UNCLAIMED] for url in BOTH}), []
    found, clock = one_after(handler, events=events, before=resting(tmp_path, 300))
    assert (found.verdict, found.score, clock.slept, handler.asked) == ("claimable", 85, [300.0], list(BOTH))
    assert events == ["shop.example.com: its server wants to be left alone for 300 seconds; the others go on"]


def test_names_that_wait_for_the_same_server_say_it_once_and_take_no_turns(tmp_path):
    handler, events, clock = pages({}), [], Clock()
    one = checker(handler, events=events, clock=clock, per_address=3)

    async def sleep(seconds):      # all three are waiting before the time is over
        until = clock.now + seconds
        await asyncio.sleep(0.02)
        clock.now = max(clock.now, until)
    one.sleep = sleep
    resting(tmp_path, 300)(one, clock)
    one.client._pace = CountingPace()
    one.run([finding(f"n{i}.example.com") for i in range(3)])
    assert len(events) == 1 and len(handler.asked) == one.client._pace.waits == 6       # a request that can't leave anyway would take a turn from another one


@pytest.mark.parametrize("seconds, longest, asked", [(600, 600, 2), (601, 600, 0), (300, 200, 0)])
def test_a_rest_that_takes_too_long_isnt_waited_for_and_isnt_a_verdict(tmp_path, seconds, longest, asked):
    handler = in_turn({url: [UNCLAIMED] for url in BOTH})
    found, clock = one_after(handler, before=resting(tmp_path, seconds), longest_wait=longest)
    assert len(handler.asked) == asked and clock.slept == ([600.0] if asked else [])
    if not asked:
        assert found.verdict == NEEDS_REVIEW and [(r.status, r.error, r.refused, r.too_many) for r in found.http] == [(None, TOO_MANY, True, True)] * 2


def test_one_that_was_in_line_when_its_server_asked_for_rest_is_asked_after_that():
    # Bifrost doesn't send it then, and only the page says so
    rests, handler = [40.0], in_turn({url: [UNCLAIMED] for url in BOTH})

    def before(one, clock):
        one.client.gate.knowledge.rest_left = lambda who: rests.pop() if rests and "shop.example.com" in who else 0.0
    found, clock = one_after(handler, before=before)
    assert (found.verdict, clock.slept, handler.asked) == ("claimable", [40.0], list(BOTH))


def test_the_others_go_on_while_one_server_rests():
    done, clock = [], Clock()
    rest = asyncio.Event()

    async def sleep(seconds):
        await rest.wait()
        clock.now += seconds
    handler = in_turn({url: [busy(60), UNCLAIMED] for url in BOTH})
    names = [finding(curated=S3)] + [finding(f"n{i}.example.com", curated=S3, address="192.0.2.77") for i in range(3)]
    one = checker(handler, sources="curated", clock=clock)
    one.sleep = sleep

    def on_done(found):
        done.append(found.candidate.name)
        if len(done) == 3:
            rest.set()
    asyncio.run(asyncio.wait_for(one.check_all(names, on_done), 5))
    assert done[-1] == "shop.example.com" and len(done) == 4 and all(r.status is not None for found in names for r in found.http)


def test_names_on_one_server_are_given_up_together_and_said_once_each_time():
    # three answers (two pauses), and then nobody on that server is asked any more; another server has nothing to do with it
    handler, events = in_turn({f"https://n{i}.example.com/": [busy()] for i in range(5)}), []
    names = [finding(f"n{i}.example.com", curated=S3, address="192.0.2.1") for i in range(5)] + [finding("other.example.com", curated=S3, address="192.0.2.2")]
    clock = Clock()
    checker(handler, sources="curated", events=events, clock=clock, max_pauses=2, per_address=1, pause=30).run(names)
    for found in names:
        judge(found, ["curated"])
    assert [found.verdict for found in names] == [NEEDS_REVIEW] * 5 + [NOT_CLAIMABLE] and clock.slept == [30.0, 30.0]
    assert sum("giving up on its server" in text for text in events) == 1 and sum("left alone for 30 seconds" in text for text in events) == 2
    assert len([url for url in handler.asked if "other" not in url]) == 3


@pytest.mark.parametrize("per_address, most", [(1, 1), (2, 2), (5, 5)])
def test_so_many_at_once_at_one_server(per_address, most):
    now, highest = [0], []

    async def handler(request):
        now[0] += 1
        highest.append(now[0])
        await asyncio.sleep(0.01)
        now[0] -= 1
        return httpx.Response(404)
    checker(handler, rate=100_000, per_address=per_address).run([finding(f"n{i}.example.com") for i in range(8)])
    assert max(highest) == most


def test_one_that_waited_for_a_place_looks_again_whether_its_server_wants_rest():
    # one place in the whole run, two names on one server: the second came past the server's door before the first was refused
    first, second = "https://n0.example.com/", "https://n1.example.com/"
    clock, when = Clock(), {}

    async def handler(request):
        when.setdefault(str(request.url), []).append(clock.now)
        await asyncio.sleep(0.01)
        return busy() if str(request.url) == first and len(when[first]) == 1 else httpx.Response(404)
    checker(handler, clock=clock, http_concurrency=1, per_address=2, pause=30).run([finding("n0.example.com"), finding("n1.example.com")])
    assert when[second] == [130.0]


def test_every_check_asks_anew_and_the_server_is_known_by_its_addresses():
    handler = pages({})
    for _ in range(2):
        checker(handler).run([finding()])
    assert handler.asked == list(BOTH) * 2
    one = checker(handler)
    servers = one._servers_of([finding("a.example.com"), finding("b.example.com"), finding("c.example.com", address="2001:db8::1")])
    assert servers.count == 2 and servers.of("a.example.com") is servers.of("b.example.com")
    assert one._servers_of([finding(f"{name}.example.com", address="2001:db8::1") for name in "ab"]).count == 1


def test_what_is_on_its_way_is_let_go_when_the_checks_are_cut_off():
    async def go():
        there = asyncio.Event()

        async def handler(request):
            there.set()
            await asyncio.sleep(30)
        one = checker(handler)
        work = asyncio.create_task(one.check_all([finding()]))
        await there.wait()
        work.cancel()
        await asyncio.gather(work, return_exceptions=True)
        return len(one.gna._asking)
    assert asyncio.run(go()) == 0
