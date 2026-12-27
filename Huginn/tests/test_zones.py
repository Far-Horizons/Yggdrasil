# Which zone a name is in, and whether its nameservers are asked directly (HuginnZones). The answers come from a table; nothing is sent.
import asyncio
import ipaddress
import dns.message
import dns.rdatatype
import dns.rrset
import pytest
from Huginn.HuginnConfig import HuginnConfig
from Huginn.HuginnEngine import EngineResult, Outcome
from Huginn.HuginnZones import Once, Zone, Zones, at_a_company

COMPANIES = ["cloudflare.com", "awsdns-*"]
OWN = {("example.com", "NS"): ["NS1.example.com", "ns2.example.com"], ("ns1.example.com", "A"): ["93.184.215.14"], ("ns2.example.com", "A"): ["93.184.215.15"],
       ("example.com", "SOA", "93.184.215.14"): "yes", ("example.com", "SOA", "93.184.215.15"): "yes"}


def answer(name, kind, values):
    message = dns.message.make_response(dns.message.make_query(name, kind))
    if values:
        message.answer.append(dns.rrset.from_text(name + ".", 60, "IN", kind, *[value + "." if kind == "NS" else value for value in values]))
    return EngineResult(Outcome.NOERROR, message, "192.0.2.1")


class Asked:
    def __init__(self, table):
        self.table, self.questions, self.reasons = table, [], set()

    async def __call__(self, name, rtype, because_of, server=None):
        kind = dns.rdatatype.to_text(rtype)
        key = (name, kind) if server is None else (name, kind, server)
        self.questions.append(key)
        self.reasons.add(because_of)
        found = self.table.get(key, "nothing")
        if isinstance(found, Outcome):
            return EngineResult(found, None, "192.0.2.1")
        return answer(name, "A", []) if found in ("yes", "nothing") and server is None else EngineResult(Outcome.NOERROR if found == "yes" else Outcome.TIMEOUT, None, server) if server is not None else answer(name, kind, found)


def find(table, domain="example.com"):
    asked = Asked(table)
    zones = Zones(asked, COMPANIES, public=lambda address: ipaddress.ip_address(address).is_global)
    return asyncio.run(zones.find(domain, "www.example.com")), zones, asked


def test_nameservers_of_its_own_are_asked_directly():
    zone, zones, asked = find(OWN)
    assert zone == Zone("example.com", ("ns1.example.com", "ns2.example.com"), ("93.184.215.14", "93.184.215.15")) and asked.reasons == {"www.example.com"}
    assert zones.zone_of("a.b.example.com") is zone is zones.zone_of("example.com") and zones.zone_of("example.org") is None and zones.zone_of("notexample.com") is None


@pytest.mark.parametrize("nameservers, company", [(["rose.ns.cloudflare.com", "will.ns.cloudflare.com"], "cloudflare.com"), (["ns-1.awsdns-01.org", "ns-2.awsdns-02.co.uk"], "awsdns"), (["ns1.example.com", "rose.ns.cloudflare.com"], "cloudflare.com")])
def test_at_a_large_company_it_stays_with_the_resolvers(nameservers, company):
    zone, _, asked = find(OWN | {("example.com", "NS"): nameservers})
    assert zone.addresses == () and zone.why == f"at {company}" and len(asked.questions) == 1       # and nothing more is asked


@pytest.mark.parametrize("nameserver, company", [("rose.ns.cloudflare.com", "cloudflare.com"), ("cloudflare.com", "cloudflare.com"), ("NS-1.AWSDNS-01.org.", "awsdns-*"), ("ns1.notcloudflare.com", None), ("cloudflare.com.example.net", None), ("ns1.example.com", None)])
def test_which_company_a_nameserver_is_at(nameserver, company):
    assert at_a_company(nameserver, COMPANIES) == company


def test_the_companies_of_the_default_list():
    companies = HuginnConfig(scope=["*.example.com"]).dns_companies
    for nameserver in ("derek.ns.cloudflare.com", "ns-512.awsdns-00.net", "ns1-01.azure-dns.com", "ns-cloud-a1.googledomains.com", "a1-64.akam.net", "dns1.p01.nsone.net", "ns1.digitalocean.com", "pdns1.ultradns.net", "ns51.domaincontrol.com"):
        assert at_a_company(nameserver, companies), nameserver
    assert at_a_company("sage.shop.example", companies) is None


def test_a_name_in_the_middle_of_a_zone_leads_to_the_zone():
    # a scope can start anywhere: "*.dev.example.com"
    zone, zones, asked = find(OWN | {("dev.example.com", "NS"): Outcome.NXDOMAIN}, "a.dev.example.com")
    assert zone.name == "example.com" and [question for question in asked.questions if question[1] == "NS"] == [("a.dev.example.com", "NS"), ("dev.example.com", "NS"), ("example.com", "NS")]
    before = len(asked.questions)
    assert asyncio.run(zones.find("b.example.com", "x")) is zone and asked.questions[before:] == [("b.example.com", "NS")]       # known from here on


@pytest.mark.parametrize("outcome", [Outcome.TIMEOUT, Outcome.FAILED, Outcome.REFUSED])
def test_when_nobody_can_say_it_stays_with_the_resolvers(outcome):
    zone, zones, _ = find({("example.com", "NS"): outcome})
    assert zone is None and zones.zone_of("www.example.com") is None


def test_a_part_nobody_answers_for_starts_at_the_zone_above_it():
    zone, _, _ = find(OWN | {("idp.example.com", "NS"): Outcome.TIMEOUT}, "idp.example.com")
    assert zone.name == "example.com" and zone.addresses


def test_a_top_level_domain_is_never_asked_about():
    zone, _, asked = find({})
    assert zone is None and asked.questions == [("example.com", "NS")]


def test_the_nameservers_of_a_registry_are_never_used():
    # co.uk has nameservers of its own, and they answer for it: every guess would go to the .uk registry
    table = {("co.uk", "NS"): ["nsa.nic.uk"], ("nsa.nic.uk", "A"): ["93.184.215.14"], ("co.uk", "SOA", "93.184.215.14"): "yes"}
    zone, zones, asked = find(table, "dev.example.co.uk")
    assert zone is None and zones.zones == {} and asked.questions == [("dev.example.co.uk", "NS"), ("example.co.uk", "NS")]


def test_parts_are_looked_into_side_by_side():
    # one after another, ten parts with silent nameservers took 80 seconds, while the names below all of them waited
    async def slow(name, rtype, because_of, server=None):
        await asyncio.sleep(0.1)
        return EngineResult(Outcome.TIMEOUT, None, "192.0.2.1")

    async def scenario():
        zones = Zones(slow, [], public=lambda address: True)
        await asyncio.wait_for(asyncio.gather(*[zones.add(f"p{at}.example.com", ["ns1.test", "ns2.test"], "x") for at in range(10)]), 0.4)
        return len(zones.zones)
    assert asyncio.run(scenario()) == 10


def test_who_comes_later_waits_for_the_same_and_a_mistake_isnt_kept():
    async def scenario():
        once, done = Once(), []

        async def work(result):
            done.append(result)
            await asyncio.sleep(0.01)
            if isinstance(result, Exception):
                raise result
            return result
        first = await asyncio.gather(once.do("a", lambda: work(1)), once.do("a", lambda: work(2)), once.do("b", lambda: work(3)))
        again = await once.do("a", lambda: work(4))
        waiting = [asyncio.create_task(once.do("c", lambda: work(5))) for _ in range(2)]
        await asyncio.sleep(0)
        waiting[0].cancel()             # one that is stopped doesn't take the other along
        other = (await asyncio.gather(*waiting, return_exceptions=True))[1]
        for wrong in (ValueError("x"), 6):
            await asyncio.gather(once.do("d", lambda: work(wrong), keep=lambda result: False), return_exceptions=True)
        last = asyncio.create_task(once.do("e", lambda: asyncio.sleep(60)))
        await asyncio.sleep(0)
        await once.stop()
        return first, again, other, done, sorted(once.tasks), last.done() or (await asyncio.gather(last, return_exceptions=True))
    first, again, other, done, kept, last = asyncio.run(scenario())
    assert first == [1, 1, 3] and again == 1 and other == 5 and len(done) == 5 and kept == ["a", "b", "c"] and last


def test_only_the_nameservers_that_answer_for_it_take_part():
    zone, _, _ = find({key: value for key, value in OWN.items() if key[-1] != "93.184.215.15"})
    assert zone.addresses == ("93.184.215.14",) and zone.why == ""
    zone, _, _ = find({key: value for key, value in OWN.items() if key[1] != "SOA"})
    assert zone.addresses == () and zone.why == "its nameservers don't answer when they are asked directly"
    zone, _, _ = find({key: value for key, value in OWN.items() if key[1] != "A"})
    assert zone.addresses == () and zone.why == "the addresses of its nameservers weren't found"


@pytest.mark.parametrize("address", ["10.0.0.1", "127.0.0.1", "192.168.1.1", "169.254.1.1"])
def test_an_address_in_this_computers_own_network_is_never_asked(address):
    zone, _, asked = find(OWN | {("ns1.example.com", "A"): [address], ("ns2.example.com", "A"): [address], ("example.com", "SOA", address): "yes"})
    assert zone.addresses == () and address in zone.why and not any(len(question) == 3 for question in asked.questions)


def test_two_names_for_one_nameserver_are_one():
    zone, _, _ = find(OWN | {("ns2.example.com", "A"): ["93.184.215.14"]})
    assert zone.addresses == ("93.184.215.14",)


def test_a_part_that_was_handed_to_others_is_a_zone_of_its_own():
    zone, zones, asked = find(OWN | {("idp.example.com", "SOA", "93.184.215.14"): "yes"})
    part = asyncio.run(zones.add("idp.example.com", ["ns1.example.com"], "x.idp.example.com"))
    assert part.addresses == ("93.184.215.14",) and zones.zone_of("x.idp.example.com") is part and zones.zone_of("www.example.com") is zone and "x.idp.example.com" in asked.reasons
