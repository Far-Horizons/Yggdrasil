import asyncio
import dns.asyncquery
import dns.exception
import dns.message
import dns.rcode
import dns.rrset
import httpx
import pytest
from Bifrost import BifrostNetworkCheck
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostNetworkCheck import (CHECKS, NOBODY, OFFLINE, TAMPERED, Check, NetworkUnusable, Problem, check_network,
                                  provider_of, require_network)
from Bifrost.BifrostHTTP import HttpClient
from Bifrost.BifrostPage import Page
from Bifrost.BifrostServices import EMPTY_PAGE
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallTarget import DNS, HTTP

REAL_ASK = BifrostNetworkCheck.ask
REAL_FETCH = BifrostNetworkCheck.fetch       # conftest.py puts a stand-in in its place for every test
GATE = Gate(Rules(scope=["*.example.org"]))

FOUR = ["1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4"]
CLOUDFLARES, GOOGLES = "172.71.87.71", "172.253.5.20"
GOOD = {"1.1.1.1": [CLOUDFLARES], "1.0.0.1": ["2400:cb00:12::1"], "8.8.8.8": ["edns0-client-subnet 192.0.2.0/24", GOOGLES], "8.8.4.4": ["2404:6800:4005::1"]}
SILENT = None


@pytest.fixture
def network(monkeypatch):
    # what each address answers; anything not named is silent. asked: every question, in order
    def make(answers):
        asked = []

        async def ask(gate, server, name, rtype):
            asked.append(server)
            answer = answers.get(server, SILENT)
            if isinstance(answer, tuple):       # these in turn, the last one again and again
                answers[server], answer = answer[1:] or answer, answer[0]
            return answer
        monkeypatch.setattr(BifrostNetworkCheck, "ask", ask)
        return asked
    return make


def check(resolvers=FOUR, kinds=frozenset({DNS})):
    return asyncio.run(check_network(set(kinds), list(resolvers)))


# --- networks ---

def test_a_normal_network_can_be_used(network):
    asked = network(GOOD)
    found = check()
    assert found.usable and (found.kind, found.notes) == (None, [])
    assert sorted(asked) == sorted([*FOUR, NOBODY])


def test_a_hotel_that_passes_everything_on_to_google(network):
    # seen 2026-12-24: every question answered by Google, whoever it was for. "A known provider" isn't good enough: 1.1.1.1
    # has to be Cloudflare
    network({server: ["173.194.93.28"] for server in [*FOUR, NOBODY]})
    found = check()
    assert not found.usable and found.kind == TAMPERED
    texts = " | ".join(problem.text for problem in found.problems)
    assert "1.1.1.1 isn't Cloudflare's resolver on this network: its lookups come from 173.194.93.28" in texts
    assert f"something answers DNS on {NOBODY}" in texts and "8.8.8.8" not in texts


def test_a_carrier_that_answers_for_the_big_resolvers_only(network):
    # seen 2026-12-22 on a phone's hotspot: Globe Telecom answered for 1.1.1.1 and 8.8.8.8, and left other addresses alone
    network({server: ["2001:fd8:3b0:3::9"] for server in FOUR})
    found = check()
    assert found.kind == TAMPERED and len(found.problems) == 4
    assert all("2001:fd8:3b0:3::9" in problem.text for problem in found.problems)


def test_no_internet(network):
    asked = network({})
    found = check()
    assert found.kind == OFFLINE and "no internet" in found.problems[0].text and len(found.problems) == 1
    assert [asked.count(server) for server in FOUR] == [2, 2, 2, 2]        # a lost packet isn't no internet: asked twice


def test_one_silent_resolver_is_a_note_not_a_problem(network):
    network(GOOD | {"1.0.0.1": SILENT})
    found = check()
    assert found.usable and found.notes == ["1.0.0.1 doesn't answer; the other resolvers do"]


def test_a_lost_first_packet_is_asked_again(monkeypatch):
    tries = []

    async def ask(gate, server, name, rtype):
        if server == NOBODY:
            return None
        tries.append(server)
        return None if tries.count(server) == 1 else GOOD[server]
    monkeypatch.setattr(BifrostNetworkCheck, "ask", ask)
    found = check()
    assert found.usable and found.notes == []


def test_a_resolver_of_another_provider_cant_be_checked_and_says_so(network):
    network(GOOD | {"9.9.9.10": ["192.0.2.77"]})
    found = check([*FOUR, "9.9.9.10"])
    assert found.usable and found.notes == ["9.9.9.10 can't be checked: its provider's addresses aren't known here"]


@pytest.mark.parametrize("answer", [[], ["something else"]])
def test_an_answer_without_an_address_isnt_that_resolver(network, answer):
    # a server that refuses the question, or knows the name differently, is something in between
    network(GOOD | {"8.8.8.8": answer})
    found = check()
    assert found.kind == TAMPERED and "8.8.8.8 answers, but not as Google's resolver does" in found.problems[0].text


def test_any_reply_from_nobody_counts_even_an_empty_one(network):
    network(GOOD | {NOBODY: []})
    assert check().kind == TAMPERED


def test_the_providers_other_addresses_are_known_however_they_are_written():
    assert provider_of("2606:4700:4700:0:0:0:0:1111").name == "Cloudflare" and provider_of("2001:4860:4860::8844").name == "Google"
    assert provider_of("9.9.9.9") is None


# --- made to be extended ---

def test_another_check_is_one_entry_and_runs_only_for_its_kind_of_traffic(network, monkeypatch):
    network(GOOD)

    async def login_page(gate, resolvers, findings):
        findings.problems.append(Problem(TAMPERED, "a login page answers for every website"))
    monkeypatch.setattr(BifrostNetworkCheck, "CHECKS", [*CHECKS, Check("no login page", frozenset({HTTP}), login_page)])
    assert check(kinds={DNS}).usable
    assert [problem.text for problem in check(kinds={DNS, HTTP}).problems] == ["a login page answers for every website"]


# --- for a module ---

class Display:
    def __init__(self):
        self.lines = []

    def info(self, message):
        self.lines.append(message)


def test_a_module_is_stopped_with_every_reason_and_the_way_around(network):
    network({server: ["173.194.93.28"] for server in [*FOUR, NOBODY]})
    with pytest.raises(NetworkUnusable) as error:
        asyncio.run(require_network({DNS}, FOUR, Display(), GATE))
    text = str(error.value)
    assert "this network can't be used: " in text and "1.1.1.1 isn't" in text and "1.0.0.1 isn't" in text and "--no-network-check" in text


def test_a_module_shows_the_notes_and_goes_on(network):
    network(GOOD | {"1.0.0.1": SILENT})
    display = Display()
    asyncio.run(require_network({DNS}, FOUR, display, GATE))
    assert display.lines == ["network check: 1.0.0.1 doesn't answer; the other resolvers do"]


# --- the one place that sends (the stand-in in conftest replaces it everywhere else) ---

REAL_ASK = BifrostNetworkCheck.ask


def reply(*texts, code=dns.rcode.NOERROR, rtype="TXT"):
    async def udp(query, where, timeout):
        response = dns.message.make_response(query)
        response.set_rcode(code)
        if texts:
            response.answer.append(dns.rrset.from_text(query.question[0].name, 60, "IN", rtype, *texts))
        return response
    return udp


def fails(error):
    async def udp(query, where, timeout):
        raise error
    return udp


@pytest.mark.parametrize("udp, expected", [
    (reply('"172.71.87.71"', '"edns0-client-subnet 192.0.2.0/24"'), ["172.71.87.71", "edns0-client-subnet 192.0.2.0/24"]),
    (reply(code=dns.rcode.REFUSED), []),            # a refusal is still somebody
    (reply("192.0.2.5", rtype="A"), []),
    (fails(dns.exception.Timeout()), None),
    (fails(OSError("Network is unreachable")), None),
])
def test_what_one_question_can_give(monkeypatch, udp, expected):
    monkeypatch.setattr(dns.asyncquery, "udp", udp)
    answer = asyncio.run(REAL_ASK(GATE, "192.0.2.53", BifrostNetworkCheck.WHO_IS_ASKING, "TXT"))
    assert answer == expected if expected is None else sorted(answer) == sorted(expected)


def test_the_test_guard_covers_the_way_this_sends():
    with pytest.raises(AssertionError, match="tried to send a real DNS query"):
        asyncio.run(REAL_ASK(GATE, "192.0.2.53", BifrostNetworkCheck.WHO_IS_ASKING, "TXT"))


# --- through the gate ---

def test_the_checks_are_yggdrasils_own_and_ask_nothing_else(monkeypatch):
    sent = []

    async def udp(query, where, timeout):
        sent.append(where)
        raise OSError("Network is unreachable")
    monkeypatch.setattr(dns.asyncquery, "udp", udp)
    monkeypatch.setattr(BifrostNetworkCheck, "ask", REAL_ASK)
    one = Gate(Rules(scope=["*.example.org"]), warn=[].append)
    asyncio.run(check_network({DNS}, ["1.1.1.1"], one))
    assert sorted(sent) == ["1.1.1.1", "1.1.1.1", NOBODY] and one.record.counts == {("google.com", "own check"): 3}
    assert asyncio.run(REAL_ASK(one, "192.0.2.53", "www.example.org", "TXT")) is None and len(sent) == 3 and one.refused == 1


# --- the login page (Muninn's decision HP14) ---

def web(monkeypatch, page):
    asked = []

    async def fetch(gate, url, resolvers):
        asked.append((url, resolvers))
        return page
    monkeypatch.setattr(BifrostNetworkCheck, "fetch", fetch)
    return asked


@pytest.mark.parametrize("page, usable", [
    (Page("", status=204), True), (Page("", status=200, body=b"<h1>Welcome to the hotel"), False), (Page("", status=302, redirect="http://login.hotel.invalid/"), False),
    (Page("", status=204, body=b"x"), False), (Page("", status=200), False)])
def test_anything_but_an_empty_page_was_made_on_the_way(network, monkeypatch, page, usable):
    network(GOOD)
    asked = web(monkeypatch, page)
    found = check(kinds={HTTP})
    assert found.usable is usable and found.kind == (None if usable else TAMPERED) and asked == [(EMPTY_PAGE, FOUR)]
    if page.redirect:
        assert "(302, which sends us to http://login.hotel.invalid/): log in to the network first" in found.problems[0].text


def test_no_answer_for_the_empty_page_is_only_a_note(network, monkeypatch):
    # being offline shows in the DNS checks; Google can be blocked where the rest of the web isn't
    network(GOOD)
    web(monkeypatch, Page("", error="timeout"))
    found = check(kinds={HTTP})
    assert found.usable and found.notes == ["couldn't check for a login page: timeout"]


def test_a_run_without_http_doesnt_ask_for_a_page(network, monkeypatch):
    network(GOOD)
    asked = web(monkeypatch, Page("", status=200))
    assert check(kinds={DNS}).usable and asked == []


def test_the_page_is_asked_for_through_bifrosts_client(monkeypatch):
    # the real fetch, with a stand-in for the network
    asked = []

    class Client(HttpClient):
        def __init__(self, gate, timeout, resolvers, dns_timeout):
            super().__init__(gate, timeout, resolvers=resolvers, dns_timeout=dns_timeout, stand_in=httpx.MockTransport(lambda request: asked.append(str(request.url)) or httpx.Response(204)))
            assert (timeout, resolvers) == (5.0, ["192.0.2.53"])
    monkeypatch.setattr(BifrostNetworkCheck, "HttpClient", Client)
    page = asyncio.run(REAL_FETCH(GATE, EMPTY_PAGE, ["192.0.2.53"]))
    assert page.status == 204 and asked == [EMPTY_PAGE]


def test_a_login_page_on_an_address_of_the_hotel_itself(network, monkeypatch):
    # Bifrost refuses to connect to a private address, and that says enough
    network(GOOD)
    web(monkeypatch, Page("", error="not sent: connectivitycheck.gstatic.com points at an address that isn't on the internet (10.0.0.1)", refused=True))
    found = check(kinds={HTTP})
    assert found.kind == TAMPERED and "10.0.0.1" in found.problems[0].text and "log in to the network" in found.problems[0].text


def test_a_resolver_in_trouble_isnt_an_impostor(network):
    # one SERVFAIL made a whole pipeline go back in the queue
    trouble = BifrostNetworkCheck.IN_TROUBLE
    network(GOOD | {"1.1.1.1": (trouble, [CLOUDFLARES])})
    found = check()
    assert found.usable and found.notes == []
    network(GOOD | {"1.1.1.1": trouble})
    found = check()
    assert found.usable and found.notes == ["1.1.1.1 doesn't answer; the other resolvers do"]
    network(GOOD | {NOBODY: trouble})       # but where nothing exists, trouble is an answer too
    assert check().kind == TAMPERED


def test_servfail_is_told_apart_from_an_answer(monkeypatch):
    async def udp(query, *args, **kwargs):
        reply = dns.message.make_response(query)
        reply.set_rcode(dns.rcode.SERVFAIL)
        return reply
    monkeypatch.setattr(dns.asyncquery, "udp", udp)
    one = Gate(Rules(scope=[]))
    assert asyncio.run(REAL_ASK(one, "192.0.2.53", "o-o.myaddr.l.google.com", "TXT")) == BifrostNetworkCheck.IN_TROUBLE and one.record.lookups == 1
