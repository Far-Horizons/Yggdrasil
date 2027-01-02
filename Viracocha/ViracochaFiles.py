# The files of the pages in one run. For every file a page wants: may it have it (Bifrost's may_load), and then Gna gets it, from a kept copy or
# from its server. What a visit asked for and what it didn't get is written down here, since that says what may be missing from the page.
from Bifrost.BifrostParts import DRAWING, NOT_ALLOWED, PING, Refusal, Wanted, host, may_load
from Bifrost.BifrostHTTP import RESTING
from Bifrost.BifrostPage import Page
from Bifrost.BifrostServers import Server, Servers
from Gna.Gna import Asking, Gna
from Gna.GnaRequest import Request
from dataclasses import dataclass
import time

# why a page didn't get a file, next to the reasons Bifrost has (SENDS_DATA, NOT_ALLOWED)
TOO_MANY_FILES = "too many files"           # the page wanted more than a page gets
TOO_LARGE = "too large"
BUSY = "too many requests"                  # its server said so, and is left alone for a while
FAILED = "failed"                           # it was asked for, and didn't come


class Busy(Exception):
    """Its server said "too many requests", and is left alone."""


@dataclass(frozen=True)
class Missing:
    """A file a page asked for and didn't get."""
    url: str
    what: str
    method: str
    why: str                                # SENDS_DATA, NOT_ALLOWED, ...
    detail: str = ""


class Files:
    """The files of every page in one run. most_files: per page; most_bytes: per file; outside: whether other companies are asked at all; max_age:
    how many seconds old a style, script, font or image may be. A page itself and what its scripts ask for are always new."""

    def __init__(self, gna: Gna, servers: Servers, most_files: int, most_bytes: int, outside: bool = True, max_age: float = 0.0, clock=time.monotonic):
        self.gna, self.servers, self.most_files, self.most_bytes, self.outside, self.max_age, self.clock = gna, servers, most_files, most_bytes, outside, max_age, clock

    def visit(self, url: str) -> "VisitFiles":
        """For one visit to the page at this address, which is in scope."""
        return VisitFiles(self, url)

    async def when_it_may(self, server: Server, ask: Asking) -> Page:
        # around one request that really leaves; a copy doesn't come here
        async with server.slots:
            if server.paused:
                raise Busy
            asked_at = self.clock()
            page = await ask()
        server.heard(page, asked_at)
        return page


class VisitFiles:
    """What one visit loads, and what it didn't get."""

    def __init__(self, files: Files, url: str):
        self.files, self.url = files, url
        self.began = url                    # where the visit began: this stays, also after a redirect
        self.asked = 0                      # files it asked for that it may have
        self.pings = 0                      # statistics a page tried to send: nothing is missing without them
        self.missing: list[Missing] = []
        self._unsent: set[tuple] = set()        # what it wanted to send, each thing once

    async def answer(self, wanted: Wanted) -> Page | None:
        """The file, or None. What wasn't got is in missing."""
        files = self.files
        may = may_load(wanted, files.gna.client, wanted.url if wanted.main else self.url, self.began, files.outside)
        if isinstance(may, Refusal):
            if may.at_target:
                self._keep_unsent(wanted)
            return self._without(wanted, may.why, may.detail)
        if self.asked >= files.most_files:
            return self._without(wanted, TOO_MANY_FILES)
        self.asked += 1
        if wanted.main:
            self.url = wanted.url           # where a redirect took it: what it loads from now on belongs to that page
        request = Request(wanted.url, may.reason, self.began if self.began != wanted.url else None, wanted.method, wanted.what, may.headers, files.most_bytes, may.any_certificate, part=True, page=None if wanted.main else self.url)
        server = files.servers.of(host(wanted.url))
        try:
            page = (await files.gna.get(request, files.max_age if wanted.what in DRAWING else 0.0, sending=lambda ask: files.when_it_may(server, ask))).page
        except Busy:
            return self._without(wanted, BUSY)
        if page.status is None:
            why = FAILED if not page.refused else BUSY if RESTING in (page.error or "") else NOT_ALLOWED
            return self._without(wanted, why, page.error or "")
        if page.cut and not wanted.main:        # half a script is worse than none. Of the page itself, what came is what there is
            return self._without(wanted, FAILED if page.broken else TOO_LARGE, page.broken or "")
        if page.status == 429:
            self._without(wanted, BUSY)
        return page

    def _keep_unsent(self, wanted: Wanted) -> None:
        # a page can try the same thing every second, and make up something new every time: no more of it than it gets files
        one = (wanted.method, wanted.url, wanted.data)
        if one in self._unsent or len(self._unsent) >= self.files.most_files:
            return
        self._unsent.add(one)
        most = self.files.most_bytes
        self.files.gna.keep_unsent(wanted.url, wanted.method, wanted.headers, self.began, wanted.data[:most], wanted.part or len(wanted.data) > most)

    def keep_finished(self, url: str, status: int, html: str) -> None:
        """The page as its scripts made it (BrowserPage.html), for who wants it kept."""
        made, most = html.encode("utf-8", "replace"), self.files.most_bytes
        self.files.gna.keep_finished(url, self.began if self.began != url else None, status, made[:most], len(made) > most)

    def _without(self, wanted: Wanted, why: str, detail: str = "") -> None:
        if wanted.what == PING:
            self.pings += 1
        else:
            self.missing.append(Missing(wanted.url, wanted.what, wanted.method, why, detail))
