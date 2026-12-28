# What a page in a browser may load (Eidolon's decisions SH7, SH8, SH9). The browser has no network: for every file it wants it asks
# here, and gets the file or nothing. This is where is decided what kind of request a page may make; whose names may be asked is
# Heimdall's decision, and the sending is the client's (BifrostHTTP).
#
#   at the target (a name in scope)    every file, asked with GET, and the question a browser asks before some calls (OPTIONS). Also outside
#                                      the path scope, as in any visit; never at an excluded path (decision PA4 in commonPathScope)
#   at another company                 only styles, scripts, fonts and images: what is needed to draw the page
#   anywhere                           nothing that sends data: a POST can change something, and nobody is watching
from Bifrost.BifrostChrome import CALL, DOCUMENT, FONT, IMAGE, MEDIA, OTHER, PAGE, PING, SCRIPT, STYLE, about_a_file
from Bifrost.BifrostGate import HTTP, PagePart, Reason
from Bifrost.BifrostHTTP import HttpClient, path_of
from Bifrost.BifrostPage import Page
from Bifrost.BifrostServers import Servers, retry_after
from common.scope import in_scope
from dataclasses import dataclass, field
from urllib.parse import urlsplit
import asyncio
import time

DRAWING = (STYLE, SCRIPT, FONT, IMAGE)      # the only kinds another company is asked for
ASKING = ("GET", "OPTIONS")                 # what sends no data

# why a page didn't get a file
SENDS_DATA = "sends data"                   # a POST or the like
NOT_ALLOWED = "not allowed"                 # it is at a name, or for something, that isn't asked for
TOO_MANY_FILES = "too many files"           # the page wanted more than a page gets
TOO_LARGE = "too large"
BUSY = "too many requests"                  # its server said so, and is left alone for a while
FAILED = "failed"                           # it was asked for, and didn't come

# another company gets these of the browser's headers and no others: no cookies, no keys, nothing a script made up
FOR_OTHERS = ("accept", "accept-language", "origin", "referer", "sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site", "priority")
# and these are ours to say, whoever is asked
OURS = ("host", "user-agent", "accept-encoding", "connection", "content-length")
MOST_KEPT = 128 * 1024 * 1024               # bytes of other companies' files that are remembered in one run, so memory has an end


@dataclass(frozen=True)
class Wanted:
    """A file a page asks for."""
    url: str
    what: str                               # DOCUMENT, STYLE, ...
    method: str = "GET"
    headers: dict[str, str] = field(default_factory=dict)       # the browser's own, its cookies for that site included
    main: bool = False                      # the page itself, or where it sends us: not a frame in it


@dataclass(frozen=True)
class Missing:
    """A file a page asked for and didn't get."""
    url: str
    what: str
    method: str
    why: str                                # SENDS_DATA, NOT_ALLOWED, ...
    detail: str = ""


class Parts:
    """The files of every page in one run. most_files: per page; most_bytes: per file; outside: whether other companies are asked at all."""

    def __init__(self, client: HttpClient, servers: Servers, most_files: int, most_bytes: int, outside: bool = True, clock=time.monotonic):
        self.client, self.servers, self.most_files, self.most_bytes, self.outside, self.clock = client, servers, most_files, most_bytes, outside, clock
        self._shared: dict[tuple, asyncio.Task] = {}        # other companies' files: many pages use the same ones, so each is asked for once
        self._kept = 0

    def page(self, url: str) -> "PageParts":
        """For one visit to the page at this address, which is in scope."""
        return PageParts(self, url)

    async def shared(self, wanted: Wanted, reason: PagePart, purpose: dict[str, str]) -> Page | None:
        # which site asks is part of it: some answers are only for the one that asked
        key = (wanted.url, wanted.headers.get("Origin") or wanted.headers.get("origin"))
        if key not in self._shared:
            asked = asyncio.create_task(self._ask(wanted, reason, purpose | only(wanted.headers, FOR_OTHERS)))
            if self._kept > MOST_KEPT:
                return await asked
            self._shared[key] = asked
            asked.add_done_callback(lambda done: self._finished(key, done))
        return await asyncio.shield(self._shared[key])      # a page that is given up doesn't take it away from the others

    def _finished(self, key: tuple, asked: asyncio.Task) -> None:
        if asked.cancelled() or asked.exception() is not None or asked.result() is None:
            self._shared.pop(key, None)     # it wasn't asked, so the next page may
        else:
            self._kept += len(asked.result().body)

    async def own(self, wanted: Wanted, reason: Reason, purpose: dict[str, str]) -> Page | None:
        return await self._ask(wanted, reason, purpose | {name: value for name, value in wanted.headers.items() if name.lower() not in OURS})

    async def _ask(self, wanted: Wanted, reason, headers: dict[str, str]) -> Page | None:
        # None: its server said "too many requests" and is left alone
        server = self.servers.of(host(wanted.url))
        async with server.slots:
            if server.paused:
                return None
            asked_at = self.clock()
            page = await self.client.part(wanted.url, wanted.method, reason, headers, self.most_bytes)
        if page.status == 429:
            server.pushed_back(asked_at, retry_after(page))
        return page

    async def close(self) -> None:
        for asked in self._shared.values():
            asked.cancel()
        await asyncio.gather(*self._shared.values(), return_exceptions=True)
        self._shared = {}


class PageParts:
    """What one visit loads, and what it didn't get."""

    def __init__(self, parts: Parts, url: str):
        self.parts, self.url, self.name = parts, url, host(url)
        self.began = url                    # where the visit began: this stays, also after a redirect
        self.asked = 0                      # files it asked for that could be sent
        self.pings = 0                      # statistics a page tried to send: nothing is missing without them
        self.missing: list[Missing] = []

    async def answer(self, wanted: Wanted) -> Page | None:
        """The file, or None. What wasn't got is in missing."""
        why, detail, reason = self._why_not(wanted)
        if why is not None:
            return self._without(wanted, why, detail)
        self.asked += 1
        if wanted.main:
            self.url = wanted.url           # where a redirect took it: what it loads from now on belongs to that page
        purpose = {} if not self.parts.client.as_browser else PAGE if wanted.main else about_a_file(wanted.what, wanted.url, self.url, asks_across="origin" in {name.lower() for name in wanted.headers})
        page = await (self.parts.shared(wanted, reason, purpose) if isinstance(reason, PagePart) else self.parts.own(wanted, reason, purpose))
        if page is None:
            return self._without(wanted, BUSY)
        if page.status is None:
            return self._without(wanted, NOT_ALLOWED if page.refused else FAILED, page.error or "")
        if page.cut and not wanted.main:        # half a script is worse than none. Of the page itself, what came is what there is
            return self._without(wanted, FAILED if page.broken else TOO_LARGE, page.broken or "")
        if page.status == 429:
            self._without(wanted, BUSY)
        return page

    def _why_not(self, wanted: Wanted) -> tuple[str | None, str, object]:
        if not wanted.url.lower().startswith(("http://", "https://")):
            return NOT_ALLOWED, "only http and https are asked for", None
        if wanted.method not in ASKING or wanted.what == PING:
            return SENDS_DATA, "", None
        client = self.parts.client
        gate, name = client.gate, host(wanted.url)
        if in_scope(name, gate.rules.scope, gate.rules.scope_exclude):
            try:
                path = path_of(wanted.url)
            except ValueError as error:     # a page can ask for anything
                return NOT_ALLOWED, f"not an address: {error}", None
            reason = client.on_visit(wanted.url, self.began)
            refused = gate.why_not(name, HTTP, reason, path=path)
            if refused is not None:
                return NOT_ALLOWED, refused, None
            if wanted.what == MEDIA:            # a film never ends, and one picture is made of the page
                return NOT_ALLOWED, "films and sound aren't loaded", None
        else:
            reason = PagePart(self.name)
            if not self.parts.outside:
                return NOT_ALLOWED, f"{name} isn't in scope", None
            if wanted.what not in DRAWING or wanted.method != "GET":
                return NOT_ALLOWED, f"{name} isn't in scope, and only what draws the page comes from elsewhere", None
            # where a page wants its files from is the page's choice, not a mistake of a module: no warning, just no request
            refused = gate.why_not(name, HTTP, reason)
            if refused is not None:
                return NOT_ALLOWED, refused, None
        if self.asked >= self.parts.most_files:
            return TOO_MANY_FILES, "", None
        return None, "", reason

    def _without(self, wanted: Wanted, why: str, detail: str = "") -> None:
        if wanted.what == PING:
            self.pings += 1
        else:
            self.missing.append(Missing(wanted.url, wanted.what, wanted.method, why, detail))


def host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").rstrip(".")
    except ValueError:          # "https://[/": nobody's name, so nobody is asked
        return ""


def only(headers: dict[str, str], names: tuple[str, ...]) -> dict[str, str]:
    return {name: value for name, value in headers.items() if name.lower() in names}
