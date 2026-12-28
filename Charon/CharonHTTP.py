# The HTTP checks (checkpoint D): for each name that points at a known service, ask for its page over https and http and
# look for the service's "nothing here" fingerprint in it. The service picks the site by the Host header, so the request
# goes to the name itself, never to the service's own hostname (decision H1). Bifrost's HTTP client sends it: checked, paced,
# and with the target's headers.
from Charon.CharonResults import COMMUNITY, OUTSIDE_PATHS, Finding, HttpResult, Kind, Provider, ProviderMatch
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostHTTP import HttpClient
from common.path_scope import in_path_scope
import asyncio

MAX_BODY = 64 * 1024     # the most of a page that is read: fingerprints sit near the top of an error page
MAX_TEXT = 200           # the most of a found fingerprint that is kept

# Ordinary error pages, as common web servers send them. A fingerprint found in one of these can't tell a service apart from
# any server answering "not found", so it isn't used to recognise a service by its page alone (decision CH2: on
# canterbury.ac.nz-style names, nginx's 404 was "recognised" as Cargo Collective, whose fingerprint is "404 Not Found")
ORDINARY_PAGES = (
    "<html>\r\n<head><title>404 Not Found</title></head>\r\n<body>\r\n<center><h1>404 Not Found</h1></center>\r\n<hr><center>nginx</center>\r\n</body>\r\n</html>",
    '<!DOCTYPE HTML PUBLIC "-//IETF//DTD HTML 2.0//EN">\n<html><head>\n<title>404 Not Found</title>\n</head><body>\n<h1>Not Found</h1>\n'
    '<p>The requested URL was not found on this server.</p>\n<hr>\n<address>Apache Server at example.com Port 443</address>\n</body></html>',
    "<h2>404 - File or directory not found.</h2>\n<h3>The resource you are looking for might have been removed, had its name changed, "
    "or is temporarily unavailable.</h3>",
    "<html><head><title>404 Page Not Found</title></head><body><h1>Page Not Found</h1><p>Not Found</p></body></html>",
)


def is_generic(provider: Provider) -> bool:
    # does one of the provider's fingerprints show up on an ordinary error page?
    return any(pattern.search(page) for pattern in provider.body_patterns for page in ORDINARY_PAGES)


def fingerprint_hit(provider: Provider, status: int | None, body: str) -> str | None:
    # the fingerprint text found in the page, or None. When the fingerprint has a status code, the response must have it too
    if status is None or (provider.http_status is not None and status != provider.http_status):
        return None
    if not provider.body_patterns:
        return f"HTTP {status}" if provider.http_status is not None else None
    for pattern in provider.body_patterns:
        found = pattern.search(body)
        if found:
            return found.group(0)[:MAX_TEXT]
    return None


class HttpChecker:
    """Runs the HTTP checks for a list of findings, with at most `concurrency` requests waiting at once and at most
    `rate` starting per second (a retry without the certificate check included).
    resolvers and dns_timeout: who looks the names up (Bifrost's HttpClient). stand_in replaces the network in tests (an httpx.MockTransport)."""

    def __init__(self, gate: Gate, timeout: float, concurrency: int, rate: float, sources: list[str], community: list[Provider],
                 resolvers: list[str] | None = None, dns_timeout: float = 2.0, stand_in=None, as_browser: bool = True):
        self.sources = sources
        self.client = HttpClient(gate, timeout, concurrency, rate, resolvers, dns_timeout, stand_in, as_browser)
        # community entries without CNAME patterns can only be recognised by their page (decision H2), except the ones whose
        # fingerprint an ordinary error page has too (decision CH2)
        self.by_page = [p for p in community if not p.cname_patterns and p.body_patterns and not is_generic(p)]

    @property
    def requests(self) -> int:
        return self.client.requests     # sent so far, for the summary

    async def request(self, url: str) -> HttpResult:
        # a redirect is recorded, not followed: it says something about the name, the page behind it doesn't. A certificate
        # that doesn't fit the name is common on an unclaimed name (the service's own certificate answers): it is recorded,
        # and the page is read anyway
        page = await self.client.get(url, any_certificate=True, most=MAX_BODY)
        return HttpResult(url=url, status=page.status, redirect=page.redirect, tls_error=page.tls_error, error=page.error, body=page.text,
                          refused=page.refused)

    def _match(self, finding: Finding, result: HttpResult) -> None:
        # per list: the fingerprint found in this page, of the service the name points at; the community list can also
        # recognise a service by its page alone (decision H2), which then becomes its match, marked "fingerprint"
        for source in self.sources:
            match = finding.matches.get(source)
            if match is not None:
                result.matched[source] = fingerprint_hit(match.provider, result.status, result.body)
                continue
            result.matched[source] = None
            if source == COMMUNITY:
                for provider in self.by_page:
                    hit = fingerprint_hit(provider, result.status, result.body)
                    if hit is not None:
                        result.matched[source] = hit
                        finding.matches[source] = ProviderMatch(provider=provider, host=finding.candidate.name, pattern=None,
                                                                matched_by="fingerprint")
                        break

    async def check(self, finding: Finding) -> None:
        # https first, then http, one after the other: a service recognised by the first page is checked on the second
        results = []
        gone = finding.dns is not None and finding.dns.changed is not None      # the name doesn't lead to the service any more: its page says nothing
        closed = not in_path_scope(self.client.gate.rules.paths, finding.candidate.name, "/")
        for scheme in () if gone else ("https", "http"):
            url = f"{scheme}://{finding.candidate.name}/"
            result = HttpResult(url=url, error=OUTSIDE_PATHS, refused=True) if closed else await self.request(url)
            self._match(finding, result)
            results.append(result)
        finding.http = results      # both or none: a run stopped in between leaves the finding unchecked, not half checked

    async def check_all(self, findings: list[Finding], on_done=None) -> None:
        # resolves candidates only: a dangling name doesn't resolve, so there's no page to ask for.
        # on_done(finding), when given, is called as each one finishes
        async def one(finding):
            await self.check(finding)
            if on_done is not None:
                on_done(finding)
        async with self.client:
            await asyncio.gather(*(one(f) for f in findings if f.candidate.kind == Kind.RESOLVES))

    def run(self, findings: list[Finding], on_done=None) -> None:
        asyncio.run(self.check_all(findings, on_done))
