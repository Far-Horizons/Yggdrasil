import asyncio
import time
import dns.message
import dns.rcode
import dns.rrset
import pytest
from Bifrost.BifrostDNS import addresses, lookup
from Bifrost.BifrostGate import IN_SCOPE, Gate, ThirdParty
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallTarget import DNS

LED_THERE = ThirdParty("cdn.example.com")


class StubDns(asyncio.DatagramProtocol):
    """Answers on 127.0.0.1 (a random port, never 53) by name: "nxdomain", "noanswer" (the name exists, no records of
    the type), "servfail", "silent" (no answer at all), anything else: an A record 192.0.2.1 or an NS record."""

    def __init__(self, behaviour):
        self.behaviour = behaviour

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, address):
        query = dns.message.from_wire(data)
        question = query.question[0]
        what = self.behaviour.get(question.name.to_text().rstrip("."), "answer")
        if what == "silent":
            return
        response = dns.message.make_response(query)
        if what == "nxdomain":
            response.set_rcode(dns.rcode.NXDOMAIN)
        elif what == "servfail":
            response.set_rcode(dns.rcode.SERVFAIL)
        elif what == "answer":
            value = "ns1.provider.net." if question.rdtype == dns.rdatatype.NS else "192.0.2.1"
            response.answer.append(dns.rrset.from_text(question.name, 60, "IN", question.rdtype, value))
        self.transport.sendto(response.to_wire(), address)


def ask_stub(behaviour, name, rtype="A", timeout=0.5, gate=None, reason=LED_THERE):
    gate = gate or Gate(Rules(scope=["*.example.com"]))

    async def go():
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: StubDns(behaviour), local_addr=("127.0.0.1", 0))
        try:
            port = transport.get_extra_info("sockname")[1]
            return await lookup(gate, name, rtype, "127.0.0.1", timeout, reason, port=port)
        finally:
            transport.close()
    return asyncio.run(go())


@pytest.mark.parametrize("what, expected", [("nxdomain", "nxdomain"), ("noanswer", "exists"), ("answer", "exists"), ("servfail", "failed")])
def test_lookup_reads_each_kind_of_answer(what, expected):
    assert ask_stub({"x.provider.net": what}, "x.provider.net") == expected


def test_a_resolver_that_never_answers_fails_after_the_timeout():
    started = time.monotonic()
    assert ask_stub({"x.provider.net": "silent"}, "x.provider.net", timeout=0.3) == "failed"
    assert time.monotonic() - started < 2


def test_lookup_asks_ns_records_too():
    assert ask_stub({}, "provider.net", "NS") == "exists"


def test_the_test_guard_is_not_swallowed_as_a_failed_lookup():
    # a real resolver would be off this machine: the guard (conftest.py) refuses it, and lookup lets that through
    # instead of reporting "failed", so a test can never quietly depend on real DNS. 192.0.2.53 reaches nothing anyway
    with pytest.raises(AssertionError, match="a test tried to send a real DNS query"):
        asyncio.run(lookup(Gate(Rules(scope=["guard-check.invalid"])), "guard-check.invalid", "A", "192.0.2.53", 0.5))


# --- through the gate ---

class CountingLimit:
    waits = 0

    async def wait(self):
        self.waits += 1


def test_a_lookup_waits_for_the_programs_dns_limit_and_is_counted():
    gate = Gate(Rules(scope=["*.example.com"]))
    gate.limits = {DNS: CountingLimit()}
    assert ask_stub({}, "x.provider.net", gate=gate) == "exists" and ask_stub({}, "www.example.com", gate=gate, reason=IN_SCOPE) == "exists"
    assert gate.limits[DNS].waits == 2
    assert gate.record.counts == {("provider.net", "third party"): 1, ("example.com", "in scope"): 1}


def test_a_lookup_the_gate_refuses_is_never_sent():
    # to an address off this machine: sending it would trip the test guard
    gate = Gate(Rules(scope=["*.example.com"]), warn=[].append)
    gate.limits = {DNS: CountingLimit()}
    assert asyncio.run(lookup(gate, "x.provider.net", "A", "192.0.2.53", 0.5)) == "not sent"
    assert (gate.refused, gate.limits[DNS].waits, gate.record.lookups) == (1, 0, 0)


# --- the addresses of a name, for the HTTP client ---

class AddressDns(StubDns):
    """One resolver: (name, type) -> its addresses, "servfail" or "silent"; anything else is NXDOMAIN. asked: every question."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def datagram_received(self, data, address):
        query = dns.message.from_wire(data)
        question = query.question[0]
        name, rtype = question.name.to_text().rstrip("."), dns.rdatatype.to_text(question.rdtype)
        self.asked.append(rtype)
        what = self.answers.get((name, rtype), "nxdomain")
        if what == "silent":
            return
        response = dns.message.make_response(query)
        if what == "servfail":
            response.set_rcode(dns.rcode.SERVFAIL)
        elif what == "nxdomain":
            response.set_rcode(dns.rcode.NXDOMAIN)
        elif what:
            response.answer.append(dns.rrset.from_text(question.name, 60, "IN", rtype, *what))
        self.transport.sendto(response.to_wire(), address)


WWW = "www.example.com"


def ask_addresses(*resolvers, gate=None, timeout=0.3):
    # resolvers: what each one answers, on 127.0.0.1, 127.0.0.2, ... and the same port. Returns the addresses, or the
    # error's text, and what each was asked
    async def go():
        loop, stubs, transports, port = asyncio.get_running_loop(), [], [], 0
        for number, answers in enumerate(resolvers, 1):
            transport, stub = await loop.create_datagram_endpoint(lambda answers=answers: AddressDns(answers), local_addr=(f"127.0.0.{number}", port))
            port = transport.get_extra_info("sockname")[1]
            stubs.append(stub)
            transports.append(transport)
        try:
            found = await addresses(gate or Gate(Rules(scope=["*.example.com"])), WWW, [f"127.0.0.{n}" for n in range(1, len(resolvers) + 1)], timeout, port=port)
        except OSError as error:
            found = str(error)
        finally:
            for transport in transports:
                transport.close()
        return found, [sorted(stub.asked) for stub in stubs]
    return asyncio.run(go())


BOTH = {(WWW, "A"): ["192.0.2.1", "192.0.2.2"], (WWW, "AAAA"): ["2001:db8::1"]}


def test_every_address_of_a_name_ipv4_first_from_the_first_resolver():
    found, asked = ask_addresses(BOTH, {})
    assert sorted(found[:2]) == ["192.0.2.1", "192.0.2.2"] and found[2:] == ["2001:db8::1"] and asked == [["A", "AAAA"], []]


@pytest.mark.parametrize("answers", [{(WWW, "A"): ["192.0.2.1"], (WWW, "AAAA"): []}, {(WWW, "A"): ["192.0.2.1"], (WWW, "AAAA"): "servfail"}])
def test_one_kind_of_address_is_enough(answers):
    assert ask_addresses(answers, {})[0] == ["192.0.2.1"]


@pytest.mark.parametrize("nothing", ["silent", "servfail"])
def test_the_next_resolver_is_asked_when_one_gives_no_answer(nothing):
    found, asked = ask_addresses({(WWW, "A"): nothing, (WWW, "AAAA"): nothing}, BOTH)
    assert "192.0.2.1" in found and asked[1] == ["A", "AAAA"]


def test_half_an_answer_without_an_address_isnt_one():
    # no IPv6 address, and no word about IPv4: the next one may know
    assert ask_addresses({(WWW, "A"): "servfail", (WWW, "AAAA"): []}, BOTH)[0][-1] == "2001:db8::1"


def test_a_name_without_an_address_is_an_answer_so_nobody_else_is_asked():
    assert ask_addresses({}, BOTH) == ("www.example.com has no address, says 127.0.0.1", [["A", "AAAA"], []])


def test_when_no_resolver_answers_the_error_says_who_were_asked():
    silent = {(WWW, "A"): "servfail", (WWW, "AAAA"): "servfail"}
    assert ask_addresses(silent, silent)[0] == "no resolver could say what the address of www.example.com is (127.0.0.1, 127.0.0.2)"


def test_both_questions_wait_for_the_limit_and_are_counted():
    gate = Gate(Rules(scope=["*.example.com"]))
    gate.limits = {DNS: CountingLimit()}
    ask_addresses(BOTH, gate=gate)
    assert gate.limits[DNS].waits == 2 and gate.record.counts == {("example.com", "in scope"): 2}
