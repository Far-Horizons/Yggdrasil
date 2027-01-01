# The HTTP client: every HTTP request Yggdrasil sends is sent here. For each one, redirects included:
#   1. may it leave? (the gate: scope, rules, reason)
#   2. look the name up. Before the wait: a slow resolver would otherwise use up turns, and let them all go at once later
#   3. wait: for the module's own rate, then for the program's limit, shared with every other process; then connect, only to an
#      address on the public internet (decision BF3), and not to a server that asked to be left alone (Modgud)
#   4. send it, with the program's required headers when it goes to the target
# To a target we are a normal Chrome, in what we say (BifrostChrome) and in how we connect (BifrostCurl): Eidolon's decisions SH20 and
# SH21. To an outside service, and in our own checks, we are ourselves.
# What comes back is a Page, also when nothing was sent or nothing answered: a page that fails never ends a run.
from Bifrost import BifrostConnection
from Bifrost.BifrostAddresses import is_address
from Bifrost.BifrostChrome import PAGE, about_an_icon, as_chrome
from Bifrost.BifrostConnection import MAX_ERROR, NotPublic, certificate_problem, server_address, transport
from Bifrost.BifrostCookies import Chain, host_header, host_of
from Bifrost.BifrostCurl import ChromeConnections
from Bifrost.BifrostDNS import addresses
from Bifrost.BifrostGate import IN_SCOPE, OWN_CHECK, SERVICE, Gate, PagePart, Reason, ThirdParty, Visit, described
from Bifrost.BifrostPage import Page, Unpacker, pieces
from Bifrost.BifrostRate import FixedRate
from Bifrost.BifrostRecord import timestamp
from Bifrost.BifrostServers import retry_after
from Heimdall.HeimdallTarget import DNS, HTTP
from common.headers import header_dict
from http.cookiejar import CookieJar, DefaultCookiePolicy
from urllib.parse import urlsplit
import asyncio
import json
import time
import zlib
import httpx

USER_AGENT = "Mozilla/5.0 (compatible; Yggdrasil)"      # to whoever isn't a target, and to a target when as_browser is off. A program's or --header's User-Agent replaces it
RESTING = "asked to be left alone"      # in the reason a page gives that wasn't asked for because its server wants rest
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
    as_browser: to the target, and to who has a file for a page of it, we are Chrome. Off: we say who we are there as well.
    outside_rate: how many of them per second may go to other companies, for the files of a page: the target's limits don't count those.
    stand_in replaces the network in tests (an httpx.MockTransport)."""

    def __init__(self, gate: Gate, timeout: float, concurrency: int = 10, rate: float | None = None, resolvers: list[str] | None = None,
                 dns_timeout: float = 2.0, stand_in: httpx.AsyncBaseTransport | None = None, as_browser: bool = True, outside_rate: float | None = None):
        self.gate, self.timeout, self.stand_in, self.as_browser = gate, timeout, stand_in, as_browser
        self.resolvers, self.dns_timeout = resolvers, dns_timeout
        self.concurrency, self._slots = concurrency, asyncio.Semaphore(concurrency)
        self._found: dict[str, tuple[float, list[str]]] = {}        # name -> when it was looked up, and its addresses
        self._needed_by: dict[str, str] = {}        # another company's name -> the in-scope page that needs a file from it
        self._pace = FixedRate(rate) if rate is not None else None
        self._outside = FixedRate(outside_rate) if outside_rate is not None else None
        # the most that can go to the target in a second, for showing it: the lowest of the target's rate and the module's own
        self.at_most = min((one for one in (rate, gate.rules.rate_limits.get(HTTP)) if one is not None), default=None)
        self.target_headers = header_dict(gate.rules.headers)
        self._chrome = ChromeConnections()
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
        self._chrome.open()
        return self

    async def __aexit__(self, *exc) -> None:
        await self._checking.aclose()
        await self._trusting.aclose()
        await self._chrome.close()

    async def get(self, url: str, reason: Reason = IN_SCOPE, redirects: int = 0, any_certificate: bool = False,
                  headers: dict[str, str] | None = None, most: int = MAX_BODY, testing: bool = False, chain: Chain | None = None,
                  icon_of: str | None = None) -> Page:
        """One page. redirects: how many to follow at most; each is a request of its own, and one that may not leave isn't
        sent: the page is then the redirect itself. any_certificate: read the page also when its certificate is wrong (never for a
        listed service). testing: part of testing for bugs, which counts and has to be allowed separately. chain: the cookies so far, for a
        module that follows redirects itself. icon_of: it is the icon of the page at this address, which a browser asks for differently."""
        any_certificate, chain = any_certificate and reason != SERVICE, chain if chain is not None else Chain()
        headers = self._of_a_page(url, reason, headers or {}, icon_of)
        async with self._slots:
            page = await self._request(url, reason, any_certificate, headers, most, testing, chain)
            for _ in range(redirects):
                onward = self.onward(page.url, page.redirect, reason, testing, url) if page.redirect is not None else None
                if onward is None:
                    break
                page = await self._request(onward, self.on_visit(onward, url, reason), any_certificate, headers, most, testing, chain)
            return page

    async def post(self, url: str, asked: dict, headers: dict[str, str] | None = None, most: int = MAX_BODY) -> Page:
        """A question to a listed service that only takes them as JSON in a POST (Vor's decision CO6). Never to a target, so there
        is no reason to give, and a redirect isn't followed."""
        async with self._slots:
            return await self._request(url, SERVICE, False, headers or {}, most, False, Chain(), asked, "POST")

    async def part(self, url: str, method: str, reason: Reason, headers: dict[str, str], most: int) -> Page:
        """One file for a page in a browser (Viracocha's, when BifrostParts says that the page may load it): one request, with the browser's own
        headers and cookies. A redirect isn't followed: the browser asks again for where it leads."""
        async with self._slots:
            return await self._request(url, reason, not isinstance(reason, PagePart), headers, most, False, Chain(), method=method)

    def would_send(self, url: str, reason: Reason = IN_SCOPE, headers: dict[str, str] | None = None, icon_of: str | None = None, part: bool = False) -> dict[str, str]:
        """The headers that get() would send with this, or part(), all but the cookies. For who has to know beforehand whether an earlier
        answer is one to the same request (Gna). It sends nothing."""
        return self._whole(url, reason, headers or {} if part else self._of_a_page(url, reason, headers or {}, icon_of))

    def _of_a_page(self, url: str, reason: Reason, headers: dict[str, str], icon_of: str | None) -> dict[str, str]:
        # what a browser adds when somebody types this address, or for a page's icon
        return merged(PAGE if icon_of is None else about_an_icon(url, icon_of), headers) if self._is_chrome(reason) else headers

    def _whole(self, url: str, reason: Reason, headers: dict[str, str]) -> dict[str, str]:
        # with the target's own headers, which only go to the target, and who we say we are
        headers = merged({} if reason in (SERVICE, OWN_CHECK) or isinstance(reason, PagePart) else self.target_headers, headers)
        return as_chrome(headers, httpx.URL(url).scheme == "https") if self._is_chrome(reason) else merged({"User-Agent": USER_AGENT}, headers)

    def _is_chrome(self, reason: Reason) -> bool:
        return self.as_browser and reason not in (SERVICE, OWN_CHECK)

    def on_visit(self, url: str, began: str, reason: Reason = IN_SCOPE) -> Reason:
        """The reason to ask for what a visit that began at this address leads to: itself, or that visit when it isn't in the path scope."""
        if reason != IN_SCOPE or self.gate.why_not(host_of(httpx.URL(url)), HTTP, path=path_of(url)) is None:
            return reason
        return Visit(host_of(httpx.URL(began)), path_of(began))

    def onward(self, url: str, link: str, reason: Reason = IN_SCOPE, testing: bool = False, began: str | None = None) -> str | None:
        """Where a redirect or a link on the page at url goes, or None when we don't go there. Where a server sends us is its
        choice, not a mistake of the module: no warning, just no request. For a module that follows them itself (Muninn),
        which asks for it with on_visit's reason. began: where the visit began, when that isn't the page at url."""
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
        reason = self.on_visit(str(there), began or url, reason)
        return str(there) if self.gate.why_not(name, HTTP, reason, testing, https=there.scheme == "https", path=path_of(str(there))) is None else None

    async def _addresses(self, host: str, port: int) -> list[str]:
        # looked up before the request waits for its turn; the connection then finds them here
        if host not in self._found or time.monotonic() - self._found[host][0] > FOUND_FOR:
            self._found[host] = time.monotonic(), await self._look_up(host, port)
        return self._found[host][1]

    async def _look_up(self, host: str, port: int) -> list[str]:
        # the request itself was allowed; looking its name up is part of it, but counts as the DNS traffic it is (decision BF11)
        if is_address(host):
            return [host]
        reason = ThirdParty(self._needed_by[host]) if host in self._needed_by else SERVICE if self.gate.services.why_not(host) is None else OWN_CHECK if self.gate.why_not(host, HTTP, OWN_CHECK) is None else IN_SCOPE
        if self.resolvers is not None:
            return await addresses(self.gate, host, self.resolvers, self.dns_timeout, reason)
        await self.gate.turn(DNS, reason)
        self.gate.sending(host, reason)
        async with asyncio.timeout(self.timeout):
            return await BifrostConnection.addresses_of(host, port)

    async def _request(self, url: str, reason: Reason, any_certificate: bool, headers: dict[str, str], most: int, testing: bool,
                       chain: Chain, question: dict | None = None, method: str = "GET") -> Page:
        # question: sent along as JSON, for a POST
        try:
            asked = httpx.URL(url)
        except (httpx.InvalidURL, ValueError) as error:     # longer than any address, or with characters none can have
            return Page(url, error=f"not an address: {error}"[:MAX_ERROR])
        if asked.scheme not in ("http", "https"):
            raise ValueError(f"{url!r} isn't an http:// or https:// address")
        headers = self._whole(url, reason, headers)
        # a server picks the site by the Host header, so one that names another site is a request to that site
        host_header = next((value for name, value in headers.items() if name.lower() == "host"), None)
        for name in [host_of(asked)] + ([host_of(httpx.URL(f"http://{host_header}"))] if host_header is not None else []):
            why = self.gate.stops(name, HTTP, reason, testing, https=asked.scheme == "https", path=path_of(url))
            if why is not None:
                return Page(url, error=f"not sent: {why}", refused=True)
        if isinstance(reason, PagePart):
            self._needed_by[host_of(asked)] = reason.because_of
        if self.stand_in is None:
            try:
                await self._addresses(host_of(asked), asked.port or (443 if asked.scheme == "https" else 80))
            except OSError as error:        # no address, so there is no request to send (a TimeoutError is one too, without a text)
                return Page(url, error=str(error)[:MAX_ERROR] or "timeout")
        page = await self._send(True, url, reason, headers, most, testing, chain, question, method)
        if page.tls_error is None or not any_certificate:
            return page
        # the wrong certificate is recorded, and the page read anyway
        again = await self._send(False, url, reason, headers, most, testing, chain, method=method)
        again.tls_error = page.tls_error
        return again

    async def _send(self, verify: bool, url: str, reason: Reason, headers: dict[str, str], most: int, testing: bool,
                    chain: Chain, question: dict | None = None, method: str = "GET") -> Page:
        own = [one for one in (self._outside if isinstance(reason, PagePart) else None, self._pace) if one is not None]
        await self.gate.web_turn(host_of(httpx.URL(url)), path_of(url), reason, testing, own, self._addresses_of(url))
        shared = reason not in (SERVICE, OWN_CHECK)         # a pause counts for every module. Those two have limits of their own, and other modules don't ask them for this target
        rest = self.gate.knowledge.rest_left({host_of(httpx.URL(url)), *self._addresses_of(url)}) if shared else 0
        if rest:
            return Page(url, error=f"not sent: its server {RESTING}, for {rest:,.0f} more seconds", refused=True, rest=rest)
        self.requests += 1
        left_at = time.time()
        if shared:
            self.gate.knowledge.sent(self._addresses_of(url))
        at, page = timestamp(), Page(url, error="cut off")      # what it stays when the run is stopped while this waits
        try:
            if self._is_chrome(reason) and self.stand_in is None:
                page = await self._answer_to_chrome(verify, url, headers, most, chain, method)
            else:
                page = await self._answer(self._checking if verify else self._trusting, url, headers, most, chain, question, method)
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
                # who we said we were, when that isn't ourselves
                if agent_in(headers) != USER_AGENT:
                    about["user_agent"] = agent_in(headers)
                self.gate.record.request(method, url, at=at, own_check=reason == OWN_CHECK, **described(reason), **about, **outcome)
        if shared and page.status == 429:
            self.gate.told(self._addresses_of(url) | ({page.address} if page.address is not None else set()), left_at, retry_after(page), host_of(httpx.URL(url)))
        return page

    def _addresses_of(self, url: str) -> set[str]:
        # who its server is, for Modgud: the addresses behind this name, or the name itself when there are none
        host = host_of(httpx.URL(url))
        return set(self._found[host][1]) if host in self._found and self._found[host][1] else {host}

    async def _answer_to_chrome(self, verify: bool, url: str, headers: dict[str, str], most: int, chain: Chain, method: str) -> Page:
        asked, cookie = httpx.URL(url), chain.header(url)
        if cookie is not None:
            headers = as_chrome(merged(headers, {"Cookie": cookie}), asked.scheme == "https")
        found = await self._addresses(host_of(asked), 0)        # looked up before the wait, so this only remembers
        page = await self._chrome.answer(url, method, headers, most, verify, found, self.timeout)
        chain.keep(url, page.cookies)
        return page

    async def _answer(self, client: httpx.AsyncClient, url: str, headers: dict[str, str], most: int, chain: Chain, question: dict | None, method: str) -> Page:
        # sends it, and makes a Page of what comes back. Whatever a server sends is a page that failed at worst, never the end of a run
        page, body, why, wrong = None, bytearray(), None, None
        try:
            async with asyncio.timeout(self.timeout):       # httpx's own timeout starts again with every byte
                named = {} if any(name.lower() == "host" for name in headers) else host_header(httpx.URL(url))
                request = client.build_request(method, url, headers=named | headers, json=question)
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


def path_of(url: str) -> str:
    # the path (and what is behind a "?") exactly as it is sent, which is what the gate has to judge. ValueError: it isn't an address
    try:
        return httpx.URL(url).raw_path.decode("ascii")
    except httpx.InvalidURL as error:
        raise ValueError(str(error)) from None


def as_sent(url: str) -> str:
    """The address the way it goes out: "https://WWW.example.com:443#top" is "https://www.example.com/". What stands in the path stays as it is,
    since /%63ontact and /contact can be two pages. ValueError: it isn't an address."""
    try:
        asked = httpx.URL(url)
        return f"{asked.scheme}://{asked.netloc.decode('ascii')}{asked.raw_path.decode('ascii')}"
    except httpx.InvalidURL as error:
        raise ValueError(str(error)) from None


def agent_in(headers: dict[str, str]) -> str | None:
    return next((value for name, value in headers.items() if name.lower() == "user-agent"), None)


def merged(*headers: dict[str, str]) -> dict[str, str]:
    # one set of headers, the later ones first in line. Names are compared without upper and lower case, so that
    # "user-agent: ..." from a target file replaces ours instead of going next to it
    all_of_them = {}
    for some in headers:
        all_of_them |= {name.lower(): (name, value) for name, value in some.items()}
    return dict(all_of_them.values())
