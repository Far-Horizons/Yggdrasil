# The HTTP client: every HTTP request Yggdrasil sends is sent here. For each one, redirects included:
#   1. may it leave? (the gate: scope, rules, reason)
#   2. look the name up. Before the wait: a slow resolver would otherwise use up turns, and let them all go at once later
#   3. wait: for the module's own rate, then for the program's limit, shared with every other process; then connect, only to an
#      address on the public internet (decision BF3)
#   4. send it, with the program's required headers when it goes to the target
# What comes back is a Page, also when nothing was sent or nothing answered: a page that fails never ends a run.
from Bifrost import BifrostConnection
from Bifrost.BifrostAddresses import is_address
from Bifrost.BifrostConnection import MAX_ERROR, NotPublic, certificate_problem, server_address, transport
from Bifrost.BifrostCookies import Chain, host_header, host_of
from Bifrost.BifrostDNS import addresses
from Bifrost.BifrostGate import IN_SCOPE, OWN_CHECK, SERVICE, Gate, Reason, described
from Bifrost.BifrostPage import Page, Unpacker, pieces
from Bifrost.BifrostRate import FixedRate
from Bifrost.BifrostRecord import timestamp
from Heimdall.HeimdallTarget import DNS, HTTP
from common.headers import header_dict
from http.cookiejar import CookieJar, DefaultCookiePolicy
from urllib.parse import urlsplit
import asyncio
import json
import time
import zlib
import httpx

USER_AGENT = "Mozilla/5.0 (compatible; Yggdrasil)"      # honest about what's asking (Charon's decision T9); a program's or --header's User-Agent replaces it
MAX_BODY = 64 * 1024        # the most of a page that is read, unless a caller asks for more
FOUND_FOR = 60.0            # seconds an address that was looked up is used again
MOST_LIST = 20 * 1024 * 1024    # the most of a list that is read
REGISTRIES_URL = "https://data.iana.org/rdap/dns.json"      # IANA's list of which registry answers for which top-level domain


class HttpClient:
    """The HTTP requests of one part of a run, at most `concurrency` waiting at once and `rate` starting per second (None:
    no rate of its own). Used as `async with HttpClient(...) as client: page = await client.get(url)`.
    resolvers: who looks the names up, tried in order, each for at most dns_timeout seconds. A module gives the ones the
    network check looked at; without any it is this machine's own DNS server, which a provider or a hotel can make say anything.
    timeout: how long one request may take in all, from connecting to the last byte (not counting the waits for a limit). A page that
    never ends is what came until then.
    stand_in replaces the network in tests (an httpx.MockTransport)."""

    def __init__(self, gate: Gate, timeout: float, concurrency: int = 10, rate: float | None = None, resolvers: list[str] | None = None,
                 dns_timeout: float = 2.0, stand_in: httpx.AsyncBaseTransport | None = None):
        self.gate, self.timeout, self.stand_in = gate, timeout, stand_in
        self.resolvers, self.dns_timeout = resolvers, dns_timeout
        self.concurrency, self._slots = concurrency, asyncio.Semaphore(concurrency)
        self._found: dict[str, tuple[float, list[str]]] = {}        # name -> when it was looked up, and its addresses
        self._pace = FixedRate(rate) if rate is not None else None
        self.target_headers = with_user_agent(header_dict(gate.rules.headers))
        self.requests = 0       # requests sent, retries and redirects included

    def _client(self, verify: bool) -> httpx.AsyncClient:
        # with a transport of its own, httpx doesn't look for a proxy in the environment, which would open its own
        # connections, around the check above (a test watches this)
        # it keeps no cookies: it would send one site's to the next (Chain does that per site). The packings: the ones Unpacker reads
        return httpx.AsyncClient(timeout=self.timeout, follow_redirects=False, cookies=CookieJar(DefaultCookiePolicy(allowed_domains=())),
                                 headers={"Accept-Encoding": "gzip, deflate"},
                                 transport=self.stand_in if self.stand_in is not None else transport(verify, self._addresses, self.concurrency))

    async def __aenter__(self) -> "HttpClient":
        self._checking, self._trusting = self._client(verify=True), self._client(verify=False)
        return self

    async def __aexit__(self, *exc) -> None:
        await self._checking.aclose()
        await self._trusting.aclose()

    async def get(self, url: str, reason: Reason = IN_SCOPE, redirects: int = 0, any_certificate: bool = False,
                  headers: dict[str, str] | None = None, most: int = MAX_BODY, testing: bool = False, chain: Chain | None = None) -> Page:
        """One page. redirects: how many to follow at most; each is a request of its own, and one that may not leave isn't
        sent: the page is then the redirect itself. any_certificate: read the page also when its certificate is wrong (never for a
        listed service). testing: part of testing for bugs, which counts and has to be allowed separately. chain: the cookies so far, for a
        module that follows redirects itself."""
        any_certificate, chain = any_certificate and reason != SERVICE, chain if chain is not None else Chain()
        async with self._slots:
            page = await self._request(url, reason, any_certificate, headers or {}, most, testing, chain)
            for _ in range(redirects):
                onward = self.onward(page.url, page.redirect, reason, testing) if page.redirect is not None else None
                if onward is None:
                    break
                page = await self._request(onward, reason, any_certificate, headers or {}, most, testing, chain)
            return page

    async def post(self, url: str, asked: dict, headers: dict[str, str] | None = None, most: int = MAX_BODY) -> Page:
        """A question to a listed service that only takes them as JSON in a POST (Vor's decision CO6). Never to a target, so there
        is no reason to give, and a redirect isn't followed."""
        async with self._slots:
            return await self._request(url, SERVICE, False, headers or {}, most, False, Chain(), asked)

    def onward(self, url: str, link: str, reason: Reason = IN_SCOPE, testing: bool = False) -> str | None:
        """Where a redirect or a link on the page at url goes, or None when we don't go there. Where a server sends us is its
        choice, not a mistake of the module: no warning, just no request. For a module that follows them itself (Muninn)."""
        try:
            here = httpx.URL(url)
            there = here.join(link).copy_with(fragment=None)
            if not urlsplit(str(there)).path:
                there = there.copy_with(path="/")       # "https://www.example.com" is the same page as with the slash
            name = host_of(there)
        except (httpx.InvalidURL, ValueError):      # ValueError: characters no address can have
            return None
        if there.scheme not in ("http", "https"):
            return None
        if reason == SERVICE and self.gate.services.moved_registry(host_of(here), name):
            self.gate.services.registries.add(name)
        return str(there) if self.gate.why_not(name, HTTP, reason, testing, https=there.scheme == "https") is None else None

    async def _addresses(self, host: str, port: int) -> list[str]:
        # looked up before the request waits for its turn; the connection then finds them here
        if host not in self._found or time.monotonic() - self._found[host][0] > FOUND_FOR:
            self._found[host] = time.monotonic(), await self._look_up(host, port)
        return self._found[host][1]

    async def _look_up(self, host: str, port: int) -> list[str]:
        # the request itself was allowed; looking its name up is part of it, but counts as the DNS traffic it is (decision BF11)
        if is_address(host):
            return [host]
        reason = SERVICE if self.gate.services.why_not(host) is None else OWN_CHECK if self.gate.why_not(host, HTTP, OWN_CHECK) is None else IN_SCOPE
        if self.resolvers is not None:
            return await addresses(self.gate, host, self.resolvers, self.dns_timeout, reason)
        await self.gate.turn(DNS, reason)
        self.gate.sending(host, reason)
        async with asyncio.timeout(self.timeout):
            return await BifrostConnection.addresses_of(host, port)

    async def _request(self, url: str, reason: Reason, any_certificate: bool, headers: dict[str, str], most: int, testing: bool,
                       chain: Chain, question: dict | None = None) -> Page:
        # question: sent along as JSON, which makes it a POST
        try:
            asked = httpx.URL(url)
        except (httpx.InvalidURL, ValueError) as error:     # longer than any address, or with characters none can have
            return Page(url, error=f"not an address: {error}"[:MAX_ERROR])
        if asked.scheme not in ("http", "https"):
            raise ValueError(f"{url!r} isn't an http:// or https:// address")
        # the target's own headers only go to the target
        headers = with_user_agent({} if reason in (SERVICE, OWN_CHECK) else self.target_headers, headers)
        # a server picks the site by the Host header, so one that names another site is a request to that site
        host_header = next((value for name, value in headers.items() if name.lower() == "host"), None)
        for name in [host_of(asked)] + ([host_of(httpx.URL(f"http://{host_header}"))] if host_header is not None else []):
            why = self.gate.stops(name, HTTP, reason, testing, https=asked.scheme == "https")
            if why is not None:
                return Page(url, error=f"not sent: {why}", refused=True)
        if self.stand_in is None:
            try:
                await self._addresses(host_of(asked), asked.port or (443 if asked.scheme == "https" else 80))
            except OSError as error:        # no address, so there is no request to send (a TimeoutError is one too, without a text)
                return Page(url, error=str(error)[:MAX_ERROR] or "timeout")
        page = await self._send(self._checking, url, reason, headers, most, testing, chain, question)
        if page.tls_error is None or not any_certificate:
            return page
        # the wrong certificate is recorded, and the page read anyway
        again = await self._send(self._trusting, url, reason, headers, most, testing, chain)
        again.tls_error = page.tls_error
        return again

    async def _send(self, client: httpx.AsyncClient, url: str, reason: Reason, headers: dict[str, str], most: int, testing: bool,
                    chain: Chain, question: dict | None = None) -> Page:
        if self._pace is not None:
            await self._pace.wait()
        await self.gate.turn(HTTP, reason, testing)
        self.requests += 1
        at, page = timestamp(), Page(url, error="cut off")      # what it stays when the run is stopped while this waits
        try:
            page = await self._answer(client, url, headers, most, chain, question)
        except NotPublic as error:
            self.requests -= 1      # it never left
            self.gate.refuse(str(error), "worth a look by hand: a request would have gone into the network this computer is on", host_of(httpx.URL(url)), HTTP, reason)
            page = Page(url, error=f"not sent: {error}", refused=True)
        finally:
            if not page.refused:
                outcome = {"status": page.status, "address": page.address} if page.status is not None else {"error": page.error}
                outcome |= {"broken": page.broken} if page.broken else {}
                # what a POST asks isn't in its address, so the record says it separately
                about = {"asked": question} if question is not None else {}
                # who we said we were, when that isn't what we always say (Muninn's decision HP7)
                if agent_in(headers) not in (USER_AGENT, agent_in(self.target_headers)):
                    about["user_agent"] = agent_in(headers)
                self.gate.record.request("GET" if question is None else "POST", url, at=at, own_check=reason == OWN_CHECK, **described(reason), **about, **outcome)
        return page

    async def _answer(self, client: httpx.AsyncClient, url: str, headers: dict[str, str], most: int, chain: Chain, question: dict | None) -> Page:
        # sends it, and makes a Page of what comes back. Whatever a server sends is a page that failed at worst, never the end of a run
        page, body, why, wrong = None, bytearray(), None, None
        try:
            async with asyncio.timeout(self.timeout):       # httpx's own timeout starts again with every byte
                named = {} if any(name.lower() == "host" for name in headers) else host_header(httpx.URL(url))
                request = client.build_request("GET" if question is None else "POST", url, headers=named | headers, json=question)
                chain.send(request)
                response = await client.send(request, stream=True)
                try:
                    # httpx falls back to utf-8 itself for a charset Python doesn't know
                    page = Page(url, status=response.status_code, redirect=response.headers.get("location") if response.is_redirect else None,
                                encoding=response.encoding or "utf-8", address=server_address(response),    # now: the connection can be closed after the page
                                headers={name: value for name, value in response.headers.items() if name != "set-cookie"},
                                cookies=response.headers.get_list("set-cookie"), **BifrostConnection.tls_of(response))
                    chain.keep(url, page.cookies)
                    packed = pieces(response)
                    unpacker = None
                    async for piece in packed:
                        unpacker = unpacker or Unpacker(response)
                        body += unpacker.unpack(piece, most + 1 - len(body))
                        if len(body) > most:
                            break
                finally:
                    await response.aclose()
        except (httpx.TimeoutException, TimeoutError):
            why = "timeout"
        except (httpx.HTTPError, httpx.InvalidURL, zlib.error, ValueError, LookupError) as error:
            why, wrong = f"{type(error).__name__}: {error}"[:MAX_ERROR], certificate_problem(error)
        if page is None:
            return Page(url, error=why, tls_error=wrong)
        page.body, page.cut, page.broken = bytes(body[:most]), len(body) > most or why is not None, why
        return page

    async def registries(self) -> dict | None:
        """IANA's list of the domain registries (RDAP), whose servers count as listed services from then on. None when it
        can't be had."""
        page = await self.get(REGISTRIES_URL, reason=SERVICE, redirects=5, most=MOST_LIST)
        if page.status != 200 or page.cut:
            return None
        try:
            listed = json.loads(page.body)
            self.gate.services.registries |= {host_of(httpx.URL(url)) for _, urls in listed.get("services", []) for url in urls}
        except (ValueError, TypeError, AttributeError, httpx.InvalidURL):
            return None
        return listed


def agent_in(headers: dict[str, str]) -> str | None:
    return next((value for name, value in headers.items() if name.lower() == "user-agent"), None)


def with_user_agent(*headers: dict[str, str]) -> dict[str, str]:
    # one set of headers, the later ones first in line. Names are compared without upper and lower case, so that
    # "user-agent: ..." from a target file replaces ours instead of going next to it
    merged = {"user-agent": ("User-Agent", USER_AGENT)}
    for some in headers:
        merged |= {name.lower(): (name, value) for name, value in some.items()}
    return dict(merged.values())
