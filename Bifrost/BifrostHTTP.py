# The HTTP client: every HTTP request Yggdrasil sends is sent here. For each one, redirects included:
#   1. may it leave? (the gate: scope, rules, reason)
#   2. wait: for the module's own rate, then for the program's limit, shared with every other process
#   3. look the name up, and connect only to an address on the public internet (decision BF3)
#   4. send it, with the program's required headers when it goes to the target
# What comes back is a Page, also when nothing was sent or nothing answered: a page that fails never ends a run.
from Bifrost.BifrostAddresses import is_address, is_public
from Bifrost.BifrostDNS import addresses
from Bifrost.BifrostGate import IN_SCOPE, OWN_CHECK, SERVICE, Gate, Reason, described
from Bifrost.BifrostRecord import timestamp
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallTarget import DNS, HTTP
from common.headers import header_dict
from common.rate import FixedRate
from dataclasses import dataclass, field
import asyncio
import json
import socket
import ssl
import httpx

USER_AGENT = "Mozilla/5.0 (compatible; Yggdrasil)"      # honest about what's asking (Charon's decision T9); a program's or --header's User-Agent replaces it
MAX_BODY = 64 * 1024        # the most of a page that is read, unless a caller asks for more
MAX_ERROR = 200             # the most of an error's text that is kept
HEAD_START = 0.25           # seconds one address gets before the next one is tried next to it (RFC 8305)
REGISTRIES_URL = "https://data.iana.org/rdap/dns.json"      # IANA's list of which registry answers for which top-level domain
MOST_LIST = 20 * 1024 * 1024    # the most of a list that is read


class NotPublic(Exception):
    """A name that only points at addresses that aren't on the public internet."""


@dataclass
class Page:
    """What came of one request (after redirects: of the last one)."""
    url: str
    status: int | None = None       # None: no answer
    redirect: str | None = None     # where a redirect points, when it wasn't followed
    body: bytes = b""               # at most what was asked for
    encoding: str = "utf-8"
    tls_error: str | None = None    # what is wrong with the certificate; the page was then read without checking it
    error: str | None = None        # why there is no answer
    refused: bool = False           # the gate didn't let it leave: nothing was sent
    address: str | None = None      # the address that answered
    headers: dict[str, str] = field(default_factory=dict)       # the answer's own, names in lower case, without its cookies
    cookies: list[str] = field(default_factory=list)            # each Set-Cookie header by itself: glued together they can't be told apart
    certificate: bytes | None = None                            # the server's, as it sent it (DER), also when something is wrong with it
    tls_version: str | None = None                              # "TLSv1.3"
    cut: bool = False               # there was more than was asked for, so the body isn't all of it

    @property
    def text(self) -> str:
        return self.body.decode(self.encoding, errors="replace")


# --- connecting: the only place where a connection is opened ---

async def addresses_of(host: str, port: int) -> list[str]:
    # every address of a name, from this machine's own DNS server: for a client without resolvers of its own (tests put a stand-in here)
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(address[0] for *_, address in found))


async def first_connection(addresses: list[str], connect):
    # a name often has several addresses, and one that doesn't work shouldn't cost the whole timeout: each next one is
    # tried when the one before fails, or takes longer than HEAD_START. The first connection that's made is used
    waiting, trying, first_error = list(addresses), set(), None
    try:
        while waiting or trying:
            if waiting:
                trying.add(asyncio.create_task(connect(waiting.pop(0))))
            done, trying = await asyncio.wait(trying, timeout=HEAD_START if waiting else None, return_when=asyncio.FIRST_COMPLETED)
            made = [task.result() for task in done if task.exception() is None]
            if made:
                for extra in made[1:]:
                    await extra.aclose()
                return made[0]
            first_error = first_error or next((task.exception() for task in done), None)
        raise first_error
    finally:
        for task in trying:
            task.cancel()
        for late in await asyncio.gather(*trying, return_exceptions=True):
            if not isinstance(late, BaseException):
                await late.aclose()     # made a connection just as another one won


class PublicOnly:
    """Goes around httpx's own way of opening connections (its "network backend"). The address is checked here, on the very
    connection that is made, so a name that answers differently a moment later can't get around it.
    look_up(host, port) gives a name's addresses (HttpClient)."""

    def __init__(self, inner, look_up):
        self.inner, self.look_up = inner, look_up

    async def connect_tcp(self, host: str, port: int, timeout: float | None = None, local_address: str | None = None, socket_options=None):
        if port > 65535:        # a server can redirect to any number; further down that would be a crash
            raise httpx.ConnectError(f"{port} isn't a port")
        try:
            # not held to the connection's timeout: it may first have to wait for a program's DNS limit, and has a limit of its own
            found = await self.look_up(host, port)
            public = [address for address in found if is_public(address)]
            if not public:
                raise NotPublic(f"{host} points at an address that isn't on the internet ({', '.join(found)})")
            return await first_connection(public, lambda address: self.inner.connect_tcp(
                address, port, timeout=timeout, local_address=local_address, socket_options=socket_options))
        except TimeoutError as error:
            raise httpx.ConnectTimeout(f"no connection to {host}") from error
        except OSError as error:        # the name has no address, for one
            raise httpx.ConnectError(str(error)) from error

    async def sleep(self, seconds: float) -> None:
        await self.inner.sleep(seconds)


def transport(verify: bool, look_up) -> httpx.AsyncHTTPTransport:
    # httpx has no setting for its network backend. If a new version keeps it elsewhere this stops with an
    # AttributeError, instead of sending unchecked
    made = httpx.AsyncHTTPTransport(verify=verify, trust_env=False)
    made._pool._network_backend = PublicOnly(made._pool._network_backend, look_up)
    return made


def certificate_problem(error: BaseException) -> str | None:
    # why the certificate was refused, if that's what went wrong; None for any other connection problem.
    # httpx wraps the ssl error, so the chain of causes is followed
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLCertVerificationError):
            return (getattr(current, "verify_message", None) or str(current))[:MAX_ERROR]
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return None


def server_address(response: httpx.Response) -> str | None:
    # None when there was no connection (a stand-in in the tests)
    stream = response.extensions.get("network_stream")
    address = stream.get_extra_info("server_addr") if stream is not None else None
    return address[0] if address else None


def tls_of(response: httpx.Response) -> dict:
    # the certificate and the TLS version of the connection an answer came over; nothing for http, or a stand-in in the tests
    stream = response.extensions.get("network_stream")
    connection = stream.get_extra_info("ssl_object") if stream is not None else None
    return {"certificate": connection.getpeercert(binary_form=True), "tls_version": connection.version()} if connection is not None else {}


# --- the client ---

class HttpClient:
    """The HTTP requests of one part of a run, at most `concurrency` waiting at once and `rate` starting per second (None:
    no rate of its own). Used as `async with HttpClient(...) as client: page = await client.get(url)`.
    resolvers: who looks the names up, tried in order, each for at most dns_timeout seconds. A module gives the ones the
    network check looked at; without any it is this machine's own DNS server, which a provider or a hotel can make say anything.
    stand_in replaces the network in tests (an httpx.MockTransport)."""

    def __init__(self, gate: Gate, timeout: float, concurrency: int = 10, rate: float | None = None, resolvers: list[str] | None = None,
                 dns_timeout: float = 2.0, stand_in: httpx.AsyncBaseTransport | None = None):
        self.gate, self.timeout, self.stand_in = gate, timeout, stand_in
        self.resolvers, self.dns_timeout = resolvers, dns_timeout
        self._slots = asyncio.Semaphore(concurrency)
        self._pace = FixedRate(rate) if rate is not None else None
        self.target_headers = with_user_agent(header_dict(gate.rules.headers))
        self.requests = 0       # requests sent, retries and redirects included

    def _client(self, verify: bool) -> httpx.AsyncClient:
        # with a transport of its own, httpx doesn't look for a proxy in the environment, which would open its own
        # connections, around the check above (a test watches this)
        return httpx.AsyncClient(timeout=self.timeout, follow_redirects=False,
                                 transport=self.stand_in if self.stand_in is not None else transport(verify, self._look_up))

    async def __aenter__(self) -> "HttpClient":
        self._checking, self._trusting = self._client(verify=True), self._client(verify=False)
        return self

    async def __aexit__(self, *exc) -> None:
        await self._checking.aclose()
        await self._trusting.aclose()

    async def get(self, url: str, reason: Reason = IN_SCOPE, redirects: int = 0, any_certificate: bool = False,
                  headers: dict[str, str] | None = None, most: int = MAX_BODY, testing: bool = False) -> Page:
        """One page. redirects: how many to follow at most; each is a request of its own, and one that may not leave isn't
        sent: the page is then the redirect itself. any_certificate: read the page also when its certificate is wrong (never for a
        listed service). testing: part of testing for bugs, which counts and has to be allowed separately."""
        any_certificate = any_certificate and reason != SERVICE
        async with self._slots:
            page = await self._request(url, reason, any_certificate, headers or {}, most, testing)
            for _ in range(redirects):
                onward = self.onward(page.url, page.redirect, reason, testing) if page.redirect is not None else None
                if onward is None:
                    break
                page = await self._request(onward, reason, any_certificate, headers or {}, most, testing)
            return page

    async def post(self, url: str, asked: dict, headers: dict[str, str] | None = None, most: int = MAX_BODY) -> Page:
        """A question to a listed service that only takes them as JSON in a POST (Vor's decision CO6). Never to a target, so there
        is no reason to give, and a redirect isn't followed."""
        async with self._slots:
            return await self._request(url, SERVICE, False, headers or {}, most, False, asked)

    def onward(self, url: str, link: str, reason: Reason = IN_SCOPE, testing: bool = False) -> str | None:
        """Where a redirect or a link on the page at url goes, or None when we don't go there. Where a server sends us is its
        choice, not a mistake of the module: no warning, just no request. For a module that follows them itself (Muninn)."""
        try:
            here = httpx.URL(url)
            there = here.join(link).copy_with(fragment=None)
        except httpx.InvalidURL:
            return None
        if there.scheme not in ("http", "https"):
            return None
        if reason == SERVICE and self.gate.services.moved_registry(here.host, there.host):
            self.gate.services.registries.add(there.host)
        return str(there) if self.gate.why_not(there.host, HTTP, reason, testing, https=there.scheme == "https") is None else None

    async def _look_up(self, host: str, port: int) -> list[str]:
        # the request itself was allowed; looking its name up is part of it, but counts as the DNS traffic it is (decision BF11)
        if is_address(host):
            return [host]
        reason = SERVICE if self.gate.services.why_not(host) is None else OWN_CHECK if self.gate.why_not(host, HTTP, OWN_CHECK) is None else IN_SCOPE
        if self.resolvers is not None:
            return await addresses(self.gate, host, self.resolvers, self.dns_timeout, reason)
        await self.gate.turn(DNS, reason)
        self.gate.record.lookup(host, reason, reason == OWN_CHECK)
        async with asyncio.timeout(self.timeout):
            return await addresses_of(host, port)

    async def _request(self, url: str, reason: Reason, any_certificate: bool, headers: dict[str, str], most: int, testing: bool,
                       question: dict | None = None) -> Page:
        # question: sent along as JSON, which makes it a POST
        asked = httpx.URL(url)
        if asked.scheme not in ("http", "https"):
            raise ValueError(f"{url!r} isn't an http:// or https:// address")
        # the target's own headers only go to the target
        headers = with_user_agent({} if reason in (SERVICE, OWN_CHECK) else self.target_headers, headers)
        # a server picks the site by the Host header, so one that names another site is a request to that site
        host_header = next((value for name, value in headers.items() if name.lower() == "host"), None)
        for name in [asked.host] + ([httpx.URL(f"http://{host_header}").host] if host_header is not None else []):
            why = self.gate.stops(name, HTTP, reason, testing, https=asked.scheme == "https")
            if why is not None:
                return Page(url, error=f"not sent: {why}", refused=True)
        page = await self._send(self._checking, url, reason, headers, most, testing, question)
        if page.tls_error is None or not any_certificate:
            return page
        # the wrong certificate is recorded, and the page read anyway
        again = await self._send(self._trusting, url, reason, headers, most, testing)
        again.tls_error = page.tls_error
        return again

    async def _send(self, client: httpx.AsyncClient, url: str, reason: Reason, headers: dict[str, str], most: int, testing: bool,
                    question: dict | None = None) -> Page:
        if self._pace is not None:
            await self._pace.wait()
        await self.gate.turn(HTTP, reason, testing)
        self.requests += 1
        at, page = timestamp(), Page(url, error="cut off")      # what it stays when the run is stopped while this waits
        try:
            page = await self._answer(client, url, headers, most, question)
        except NotPublic as error:
            self.requests -= 1      # it never left
            self.gate.refuse(str(error), "worth a look by hand: a request would have gone into the network this computer is on", httpx.URL(url).host, HTTP, reason)
            page = Page(url, error=f"not sent: {error}", refused=True)
        finally:
            if not page.refused:
                outcome = {"status": page.status, "address": page.address} if page.status is not None else {"error": page.error}
                # what a POST asks isn't in its address, so the record says it separately
                about = {"asked": question} if question is not None else {}
                # who we said we were, when that isn't what we always say (Muninn's decision HP7)
                if agent_in(headers) not in (USER_AGENT, agent_in(self.target_headers)):
                    about["user_agent"] = agent_in(headers)
                self.gate.record.request("GET" if question is None else "POST", url, at=at, own_check=reason == OWN_CHECK, **described(reason), **about, **outcome)
        return page

    async def _answer(self, client: httpx.AsyncClient, url: str, headers: dict[str, str], most: int, question: dict | None) -> Page:
        # sends it, and makes a Page of what comes back
        try:
            async with client.stream("GET" if question is None else "POST", url, headers=headers, json=question) as response:
                address, tls, body = server_address(response), tls_of(response), bytearray()       # now: the connection can be closed after the page
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > most:
                        break
                # httpx falls back to utf-8 itself for a charset Python doesn't know
                return Page(url, status=response.status_code, redirect=response.headers.get("location") if response.is_redirect else None,
                            body=bytes(body[:most]), encoding=response.encoding or "utf-8", address=address,
                            headers={name: value for name, value in response.headers.items() if name != "set-cookie"},
                            cookies=response.headers.get_list("set-cookie"), cut=len(body) > most, **tls)
        except httpx.TimeoutException:
            return Page(url, error="timeout")
        except httpx.HTTPError as error:
            return Page(url, error=f"{type(error).__name__}: {error}"[:MAX_ERROR], tls_error=certificate_problem(error))

    async def registries(self) -> dict | None:
        """IANA's list of the domain registries (RDAP), whose servers count as listed services from then on. None when it
        can't be had."""
        page = await self.get(REGISTRIES_URL, reason=SERVICE, redirects=5, most=MOST_LIST)
        if page.status != 200:
            return None
        try:
            listed = json.loads(page.body)
            self.gate.services.registries |= {httpx.URL(url).host for _, urls in listed.get("services", []) for url in urls}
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


# --- downloads: a list from one of the listed services, outside any run ---

class DownloadFailed(OSError):
    """The list couldn't be fetched; the text says why."""


def download(url: str, timeout: float = 30.0, stand_in: httpx.AsyncBaseTransport | None = None) -> bytes:
    """A whole file from a listed service (BifrostServices), or DownloadFailed."""
    async def fetch() -> Page:
        gate = Gate(Rules(scope=[]))        # no target, so nothing but the listed services
        async with HttpClient(gate, timeout, stand_in=stand_in) as client:
            return await client.get(url, reason=SERVICE, redirects=5, most=MOST_LIST)
    page = asyncio.run(fetch())
    if page.status != 200:
        where = f", which sends us on to {page.redirect}" if page.redirect else ""
        raise DownloadFailed(page.error or f"{page.url} answered {page.status}{where}")
    return page.body
