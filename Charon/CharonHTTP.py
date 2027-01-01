# The HTTP checks (checkpoint D): for each name that points at a known service, ask for its page over https and http and
# look for the service's "nothing here" fingerprint in it. The service picks the site by the Host header, so the request
# goes to the name itself, never to the service's own hostname (decision H1). Gna has it sent by Bifrost (checked, paced, with the
# target's headers) and kept by Fulla, so that Muninn can use the answer a few minutes later.
from Charon.CharonConfig import CharonConfig
from Charon.CharonResults import COMMUNITY, OUTSIDE_PATHS, TOO_MANY, Finding, HttpResult, Kind, Provider, ProviderMatch
from Bifrost.BifrostPage import Page
from Bifrost.BifrostServers import Server, Servers
from Gna.Gna import Asking, Gna
from Gna.GnaRequest import Request
from common.path_scope import in_path_scope
import asyncio
import dataclasses
import time

TOO_MANY_REQUESTS = 429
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


class GivenUp(Exception):
    """This server keeps saying "too many requests", so it isn't asked any more."""


class HttpChecker:
    """Runs the HTTP checks for a list of findings. gna: her client is Bifrost's, which this opens and closes. community: that list's services.
    on_event(text) hears what there is to say about a server. A server that says "too many requests" is waited for while the others go on
    (Gna's decision RQ17)."""

    def __init__(self, gna: Gna, config: CharonConfig, community: list[Provider], on_event=lambda text: None, clock=time.monotonic, sleep=asyncio.sleep):
        self.gna, self.client, self.config, self.on_event, self.clock, self.sleep = gna, gna.client, config, on_event, clock, sleep
        self.sources = config.sources()
        # community entries without CNAME patterns can only be recognised by their page (decision H2), except the ones whose
        # fingerprint an ordinary error page has too (decision CH2)
        self.by_page = [p for p in community if not p.cname_patterns and p.body_patterns and not is_generic(p)]
        self._slots = asyncio.Semaphore(config.http_concurrency)
        self._servers = self._servers_of([])
        self._said: dict[Server, float] = {}        # until when a server wants rest, as far as I was told

    def _servers_of(self, findings: list[Finding]) -> Servers:
        # names that share an address are on one server: most of a target's names on GitHub, say
        addresses = {f.candidate.name: tuple(sorted({r.value for r in f.candidate.records if r.rtype in ("A", "AAAA")})) for f in findings}
        config = self.config
        return Servers(addresses, lambda: Server(config.per_address, config.pause, config.max_pauses, config.longest_wait, self.clock, self.sleep), self.client.gate.knowledge)

    @property
    def requests(self) -> int:
        return self.client.requests     # sent so far, for the summary

    async def request(self, name: str, url: str) -> HttpResult:
        # a redirect is recorded, not followed: it says something about the name, the page behind it doesn't. A certificate
        # that doesn't fit the name is common on an unclaimed name (the service's own certificate answers): it is recorded,
        # and the page is read anyway. Always asked anew: whether a name can be claimed is about now (Gna's decision RQ4)
        server, page = self._servers.of(name), None
        request = Request(url, most=self.config.max_body, any_certificate=True)
        while page is None or page.status == TOO_MANY_REQUESTS and not server.given_up:
            try:
                page = (await self.gna.get(request, sending=lambda ask: self._when_it_may(server, name, ask))).page
            except GivenUp:
                break
        if page is None:
            return HttpResult(url=url, error=TOO_MANY, refused=True, too_many=True)
        # more of the page is kept than is looked at: Muninn can use the whole of it, and the verdicts don't depend on that
        start = dataclasses.replace(page, body=page.body[:self.config.fingerprint_body])
        return HttpResult(url=url, status=page.status, redirect=page.redirect, tls_error=page.tls_error, error=page.error, body=start.text,
                          refused=page.refused, too_many=page.status == TOO_MANY_REQUESTS)

    async def _when_it_may(self, server: Server, name: str, ask: Asking) -> Page:
        # what goes around one request: its server has room and isn't being left alone, and so has the run
        while True:
            async with server.slots:
                self._say_rest(server, name)
                await server.wait()
                if server.given_up:
                    raise GivenUp
                async with self._slots:
                    if server.paused:       # another request was told "too many" while this one waited for a place
                        continue
                    asked_at = self.clock()
                    page = await ask()
                server.heard(page, asked_at)
            if page.status == TOO_MANY_REQUESTS:
                self.on_event(f"{page.url}: too many requests" + ("; giving up on its server" if server.given_up else ""))
            if not page.rest:
                return page
            # the server asked for rest while this one waited for its turn, so it never left: once more, after that

    def _say_rest(self, server: Server, name: str) -> None:
        # once for every rest, and not for every name that waits for it
        until = self.clock() + server.left
        if server.left and not server.given_up and until > self._said.get(server, 0.0) + 1:
            self._said[server] = until
            self.on_event(f"{name}: its server wants to be left alone for {server.left:,.0f} seconds; the others go on")

    def _match(self, finding: Finding, result: HttpResult) -> None:
        # per list: the fingerprint found in this page, of the service the name points at; the community list can also
        # recognise a service by its page alone (decision H2), which then becomes its match, marked "fingerprint".
        # "Too many requests" isn't the service's page, whatever it says
        if result.too_many:
            result.matched = dict.fromkeys(self.sources)
            return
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
            result = HttpResult(url=url, error=OUTSIDE_PATHS, refused=True) if closed else await self.request(finding.candidate.name, url)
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
        asked = [f for f in findings if f.candidate.kind == Kind.RESOLVES]
        self._servers = self._servers_of(asked)
        async with self.client:
            try:
                await asyncio.gather(*(one(f) for f in asked))
            finally:
                await self.gna.stop()

    def run(self, findings: list[Finding], on_done=None) -> None:
        asyncio.run(self.check_all(findings, on_done))
