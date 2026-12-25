import asyncio
import httpx
import pytest
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostHTTP import REGISTRIES_URL
from Heimdall.HeimdallDecision import Rules
from Charon.CharonRDAP import RdapChecker, rdap_base
from Charon.CharonResults import Candidate, DnsCheck, Finding, Kind

# Every test hands the checker an httpx.MockTransport: nothing is sent to IANA or a registry.

BOOTSTRAP = {"services": [[["com", "net"], ["http://rdap.verisign.example/", "https://rdap.verisign.example/"]],
                          [["uk"], ["https://rdap.nominet.example/uk/"]],
                          [["example"], ["https://rdap.shorter.example/"]],
                          [["co.example"], ["https://rdap.longer.example/"]]]}


@pytest.mark.parametrize("domain, expected", [
    ("oldcdn-company.net", "https://rdap.verisign.example/"),     # https preferred
    ("example.co.uk", "https://rdap.nominet.example/uk/"),
    ("shop.co.example", "https://rdap.longer.example/"),          # the longest suffix wins
    ("example.zz", None),
])
def test_the_rdap_service_comes_from_the_bootstrap_file(domain, expected):
    assert rdap_base(BOOTSTRAP, domain) == expected


def finding(domain, status="unregistered"):
    candidate = Candidate(name="cdn.example.com", source="input", kind=Kind.DANGLING, records=[], target=f"x.{domain}")
    return Finding(candidate=candidate, dns=DnsCheck(target="nxdomain", domain=domain, domain_status=status, own_zone=False))


def run(findings, registry, bootstrap=BOOTSTRAP):
    asked = []

    def handler(request):
        url = str(request.url)
        asked.append(url)
        if url == REGISTRIES_URL:
            return bootstrap(request) if callable(bootstrap) else httpx.Response(200, json=bootstrap)
        return registry(request)
    checker = RdapChecker(Gate(Rules(scope=["*.example.com"])), timeout=1, stand_in=httpx.MockTransport(handler))
    checker.run(findings)
    return asked, checker


@pytest.mark.parametrize("status, expected", [(404, "not_found"), (200, "found"), (500, "failed"), (429, "failed")])
def test_the_registrys_answer(status, expected):
    found = finding("oldcdn-company.net")
    run([found], lambda request: httpx.Response(status))
    assert found.dns.rdap == expected


def test_only_domains_dns_calls_unregistered_are_asked():
    findings = [finding("a.net"), finding("b.net", status="registered"), finding("c.net", status="failed"), Finding(candidate=finding("d.net").candidate)]
    asked, _ = run(findings, lambda request: httpx.Response(404))
    assert asked == [REGISTRIES_URL, "https://rdap.verisign.example/domain/a.net"]
    assert [f.dns.rdap if f.dns else None for f in findings] == ["not_found", None, None, None]


def test_nothing_is_asked_when_nothing_seems_unregistered():
    asked, checker = run([finding("a.net", status="registered")], lambda request: httpx.Response(404))
    assert asked == [] and checker.requests == 0


def test_a_domain_without_an_rdap_service():
    found = finding("example.zz")
    asked, _ = run([found], lambda request: httpx.Response(404))
    assert found.dns.rdap == "no_server" and asked == [REGISTRIES_URL]


@pytest.mark.parametrize("bootstrap", [lambda request: httpx.Response(500), lambda request: httpx.Response(200, text="not json")])
def test_without_the_bootstrap_file_every_answer_failed(bootstrap):
    found = finding("a.net")
    run([found], lambda request: httpx.Response(404), bootstrap=bootstrap)
    assert found.dns.rdap == "failed"


def test_a_registry_that_cant_be_reached_failed():
    def unreachable(request):
        raise httpx.ConnectError("refused")
    found = finding("a.net")
    run([found], unreachable)
    assert found.dns.rdap == "failed"


@pytest.mark.parametrize("onward, answer", [
    ("https://rdap2.registry.net/domain/a.net", "not_found"),           # still that registry
    ("https://rdap.nominet.example/domain/a.net", "not_found"),         # another one IANA lists
    ("https://rdap.elsewhere.org/domain/a.net", "failed"),              # not a registry: never asked
])
def test_a_registry_redirect_is_followed_to_a_registry_only(onward, answer):
    bootstrap = BOOTSTRAP | {"services": BOOTSTRAP["services"] + [[["net"], ["https://rdap.registry.net/"]]]}
    bootstrap["services"][0] = [["com"], bootstrap["services"][0][1]]

    def registry(request):
        if request.url.host == "rdap.registry.net":
            return httpx.Response(302, headers={"Location": onward})
        return httpx.Response(404)
    found = finding("a.net")
    asked, _ = run([found], registry, bootstrap)
    assert found.dns.rdap == answer and (asked[-1] == onward) is (answer == "not_found")


def test_the_request_asks_for_rdap_json():
    seen = []

    def registry(request):
        seen.append(request.headers["accept"])
        return httpx.Response(404)
    run([finding("a.net")], registry)
    assert seen == ["application/rdap+json"]


def test_a_run_stopped_between_two_answers_keeps_the_first():
    # two findings under the same domain, and one under a second domain whose registry never answers
    findings = [finding("a.net"), finding("a.net"), finding("b.net")]

    async def registry(request):
        if REGISTRIES_URL == str(request.url):
            return httpx.Response(200, json=BOOTSTRAP)
        if str(request.url).endswith("b.net"):
            await asyncio.sleep(30)
        return httpx.Response(404)

    async def cut_off():
        checker = RdapChecker(Gate(Rules(scope=["*.example.com"])), timeout=60, stand_in=httpx.MockTransport(registry))
        answered = asyncio.Event()
        task = asyncio.create_task(checker.check_all(findings, on_done=lambda domain, answer: answered.set()))
        await asyncio.wait_for(answered.wait(), 5)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(cut_off())
    assert [f.dns.rdap for f in findings] == ["not_found", "not_found", None]
