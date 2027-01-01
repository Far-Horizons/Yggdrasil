import asyncio
import dataclasses
import re
import ssl
import httpx
import time
from types import SimpleNamespace
import pytest
from Modgud.ModgudConfig import ModgudConfig
from Modgud.ModgudKnowledge import Knowledge
from Bifrost.BifrostGate import Gate
from Charon.CharonHTTP import MAX_BODY, HttpChecker, fingerprint_hit
from Heimdall.HeimdallDecision import Rules
from Charon.CharonJudge import judge
from Charon.CharonResults import NEEDS_REVIEW, OUTSIDE_PATHS, Candidate, Finding, Kind, Provider, ProviderMatch, Record
from common.path_scope import PathScope

# Every test hands the checker an httpx.MockTransport: nothing is sent. Names are under example.com: nothing here is real.
# How a request is sent, over real connections to this machine, is tested where that happens: Bifrost/tests/test_http.py


def provider(name, *texts, status=None, patterns=("provider.net",), source="curated"):
    return Provider(name=name, source=source, cname_patterns=patterns, takeover="http", status="vulnerable",
                    body_patterns=tuple(re.compile(re.escape(t)) for t in texts), http_status=status, how_to_claim="...",
                    sources=("https://example.com/",))


def finding(name="shop.example.com", curated=None, community=None, kind=Kind.RESOLVES):
    candidate = Candidate(name=name, source="input", kind=kind, records=[Record(name, "CNAME", "x.provider.net")], target="x.provider.net")
    matches = {}
    if curated:
        matches["curated"] = ProviderMatch(provider=curated, host="x.provider.net", pattern="provider.net")
    if community:
        matches["community"] = ProviderMatch(provider=community, host="x.provider.net", pattern="provider.net")
    return Finding(candidate=candidate, matches=matches)


def checker(handler, sources=("curated", "community"), community=(), concurrency=10, headers=(), **more):
    gate = Gate(Rules(scope=["*.example.com"], headers=list(headers)))
    return HttpChecker(gate, timeout=1, concurrency=concurrency, rate=1000, sources=list(sources), community=list(community), stand_in=httpx.MockTransport(handler), **more)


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
    checker(handler, sources=["curated"]).run([found])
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


def test_at_most_max_body_of_a_page_is_read():
    late = "x" * (MAX_BODY + 10) + "NoSuchBucket"
    handler = pages({"https://shop.example.com/": (404, late, {})})
    found = finding(curated=provider("S3", "NoSuchBucket"))
    checker(handler).run([found])
    assert len(found.http[0].body) == MAX_BODY and found.http[0].matched["curated"] is None


def test_reading_stops_after_max_body():
    # the cap is about not downloading a huge page, so it's counted in chunks pulled from the server
    pulled = []

    async def chunks():
        for i in range(1000):
            pulled.append(i)
            yield b"x" * 1024

    checker(lambda request: httpx.Response(200, content=chunks())).run([finding()])
    assert len(pulled) <= 2 * (MAX_BODY // 1024 + 1)    # two requests (https and http), each stops at MAX_BODY, far from 2 x 1000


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
    checker(handler, concurrency=3).run([finding(f"n{i}.example.com") for i in range(8)])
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
    checker(handler, sources=["curated"], community=[GITHUB]).run([found])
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
    http = HttpChecker(Gate(Rules(scope=["*.example.com"])), timeout=1, concurrency=10, rate=50, sources=["curated"], community=[],
                       stand_in=httpx.MockTransport(lambda request: httpx.Response(404)))
    started = time.monotonic()
    http.run([finding(name=f"n{i}.example.com") for i in range(3)])      # 6 requests: 5 intervals of 1/50 s
    assert http.requests == 6 and time.monotonic() - started >= 5 / 50


# --- a part of a website ---

def test_a_front_page_outside_the_path_scope_isnt_asked_for_and_the_verdict_says_so():
    handler, warnings = pages({}), []
    found = finding(curated=provider("S3", "NoSuchBucket"))
    one = checker(handler, sources=["curated"])
    one.client.gate.rules = dataclasses.replace(one.client.gate.rules, paths=(PathScope(include=("shop.example.com/app",)),))
    one.client.gate.warn = warnings.append
    one.run([found])
    assert handler.asked == [] and warnings == [] and [(r.url, r.error, r.refused) for r in found.http] == [
        ("https://shop.example.com/", OUTSIDE_PATHS, True), ("http://shop.example.com/", OUTSIDE_PATHS, True)]
    found.dns = SimpleNamespace(changed=None, target="exists", own_zone=False, domain=None, domain_status=None, rdap=None)
    judge(found, ["curated"])
    assert found.verdict == NEEDS_REVIEW and "Only a part of shop.example.com is in scope" in found.next_step


def test_a_server_that_asked_for_rest_isnt_asked_and_the_verdict_says_to_look_later(tmp_path):
    handler = pages({})
    found = finding(curated=provider("S3", "NoSuchBucket"))
    one = checker(handler, sources=["curated"])
    one.client.gate.knowledge = Knowledge(tmp_path, ModgudConfig())
    one.client.gate.knowledge.refused(["shop.example.com"], 0, 300)
    one.run([found])
    assert handler.asked == [] and all(r.refused for r in found.http)
    found.dns = SimpleNamespace(changed=None, target="exists", own_zone=False, domain=None, domain_status=None, rdap=None)
    judge(found, ["curated"])
    assert found.verdict == NEEDS_REVIEW and "again later" in found.next_step and "asked to be left alone" in found.evidence[-1].text
