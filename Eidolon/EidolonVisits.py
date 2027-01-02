# Visiting the places: opening each one in the browser (Viracocha), whose files Gna gets, and writing down how that went. A place
# that goes wrong costs itself, never the run; a target that stops answering altogether does (decision SH9).
from Bifrost.BifrostChrome import CALL, DOCUMENT, SCRIPT, STYLE
from Bifrost.BifrostParts import NOT_ALLOWED, SENDS_DATA, host
from Bifrost.BifrostServers import Server, Servers
from Eidolon.EidolonConfig import EidolonConfig
from Eidolon.EidolonResults import ELSEWHERE, SENDS, UNSTYLED, Look, NotGot, Place
from Modgud.ModgudKnowledge import Knowledge
from Viracocha.ViracochaBrowser import Browser
from Viracocha.ViracochaFiles import BUSY, FAILED, Files, VisitFiles
from Viracocha.ViracochaPage import PageCrashed, PageHangs
from Viracocha.ViracochaPipe import BrowserGone
from common.headers import header_dict
from collections import deque
from dataclasses import replace
from datetime import datetime, timezone
import asyncio
import time

TOO_MANY = 429


def own_agent(config: EidolonConfig) -> str | None:
    # a User-Agent the program requires, or I do; the page's scripts have to see the same one as the servers
    return next((value for name, value in header_dict(config.headers).items() if name.lower() == "user-agent"), None)


def servers_of(places: list[Place], config: EidolonConfig, clock=time.monotonic, sleep=asyncio.sleep, knowledge: Knowledge | None = None) -> Servers:
    """Which places are on the same server, going by the addresses that answered Muninn. knowledge: what a server said to other modules, Muninn for one (Modgud)."""
    addresses: dict[str, tuple[str, ...]] = {}
    for place in places:
        addresses[place.name] = tuple(dict.fromkeys([*addresses.get(place.name, ()), *([place.address] if place.address is not None else [])]))
    return Servers(addresses, lambda: Server(config.per_address, config.pause, config.max_pauses, config.longest_wait, clock, sleep), knowledge)


class Visits:
    """browser, and the client behind files: open, by the caller. on_look(look, picture): a coroutine that gets every visited place, with its picture as a PNG or
    None. on_event(text, level, kind) hears what happens: "site" for every site, "server" for a remark about one."""

    def __init__(self, browser: Browser, files: Files, servers: Servers, config: EidolonConfig, on_look, on_event=lambda text, level=1: None):
        self.browser, self.files, self.servers, self.config, self.on_look, self.on_event = browser, files, servers, config, on_look, on_event
        self.as_browser = config.as_browser and own_agent(config) is None
        self.skipped: list[Place] = []          # their server keeps saying "too many requests"
        self.ends_at: dict[str, Server] = {}    # a place's address -> the server it was sent on to, when that one wanted rest
        self._resting = 0                       # how many of the pages that could be open wait for a server
        self.silent = 0                         # pages in a row without an answer
        self.stalled = False

    async def go(self, places: list[Place]) -> None:
        waiting, lost = deque(places), []

        async def one_after_the_other():
            while waiting and not self.stalled:
                place = self._next(waiting)
                if place is None:           # only servers that want rest are left
                    await self._wait_for(min(waiting, key=self._rest_left))
                else:
                    await self._visit(place, lost, waiting)
        side_by_side = [asyncio.create_task(one_after_the_other()) for _ in range(self.config.pages_at_once)]
        try:
            await asyncio.gather(*side_by_side)
        finally:
            for one in side_by_side:        # one that can't go on ends the others too
                one.cancel()
            await asyncio.gather(*side_by_side, return_exceptions=True)
        # when the browser ends, every page that was open is lost, and one of them did it. By themselves it shows which
        for place in lost:
            if self.stalled:
                break
            await self._visit(place, None, None)

    def _next(self, waiting: deque[Place]) -> Place | None:
        # the first place whose server isn't being left alone: the others stay in line, so that they don't keep a page from being open
        for place in waiting:
            servers = self._servers_of(place)
            if any(server.given_up for server in servers) or not any(server.paused for server in servers):
                waiting.remove(place)
                return place
        return None

    def _servers_of(self, place: Place) -> list[Server]:
        # its own, and the one it is sent on to when that one wanted rest before
        own, other = self.servers.of(place.name), self.ends_at.get(place.url)
        return [own] if other is None or other is own else [own, other]

    def _rest_left(self, place: Place) -> float:
        return max(server.left for server in self._servers_of(place))

    async def _wait_for(self, place: Place) -> None:
        if not self._resting:               # said once, and not for every page that could have been open
            self.on_event(f"{place.url}: waiting {self._rest_left(place):,.0f} seconds for its server; everything else is done or open", kind="server")
        self._resting += 1
        try:
            for server in self._servers_of(place):
                await server.wait()
        finally:
            self._resting -= 1

    async def _visit(self, place: Place, lost: list[Place] | None, waiting: deque[Place] | None) -> None:
        # lost: where a place goes that was open when the browser ended; None: it was the only one, so it was this one. waiting: where it goes when
        # its server wants rest; None: it is waited for
        while True:
            for server in self._servers_of(place):
                await server.wait()
            if any(server.given_up for server in self._servers_of(place)):
                self.skipped.append(place)
                self.on_event(f"{place.url}: skipped, its server keeps answering \"too many requests\"", kind="server")
                return
            files = self.files.visit(place.opened_at or place.url)
            try:
                look, picture = await self._open(place, files)
            except BrowserGone:
                if lost is not None:
                    lost.append(place)
                    self.on_event(f"{place.url}: the browser ended while this was open; once more, by itself", kind="server")
                    return
                look, picture = self._written_down(place, files, error="it made the browser end: it took all its memory, or crashed it"), None
            server = self.servers.of(host(files.url))           # where the page came from, after its redirects
            # it wanted rest before the page could be asked for
            not_asked = look.status is None and any(one.what == DOCUMENT and one.why == BUSY for one in files.missing)
            if not not_asked and (look.status != TOO_MANY or not server.paused):
                break
            self.ends_at[place.url] = server
            self.on_event(f"{place.url}: " + ("not asked yet" if not_asked else "too many requests") + ("" if server.given_up else f"; its server is left alone for {server.left:,.0f} seconds, and the others go on"), kind="server")
            if waiting is not None and not server.given_up:
                waiting.append(place)
                return
        self._watch(look, files)
        self.on_event(f"{place.url}: {look.status if look.status is not None else look.error}" + (f" ({', '.join(look.marks)})" if look.marks else ""), 1 if look.status is not None else 2)
        await self.on_look(look, picture)

    async def _open(self, place: Place, files: VisitFiles) -> tuple[Look, bytes | None]:
        visit, picture, error = None, None, None
        try:
            async with self.browser.page(files, self.config.width, self.config.height) as page:
                visit = page.visit
                # as it was when it was done: page.visit goes on changing when the page moves to another address by itself, also during the picture
                visit = replace(await page.go(place.opened_at or place.url, self.config.page_time, self.config.settle))
                if visit.status is not None and visit.error is None:
                    picture = await page.picture()
                    made = await page.html()
                    if made is not None:
                        address, html = made
                        # of the page it moved on to, when that one is there already
                        status = page.visit.status if address == page.visit.url and page.visit.status is not None else visit.status
                        if status != TOO_MANY and status < 500:      # those say nothing about the page
                            files.keep_finished(address, status, html)
        except (PageCrashed, PageHangs) as problem:
            error = str(problem)
        look = self._written_down(place, files, error)
        look.final_url, look.finished = visit.url or None, visit.finished
        look.status, look.error = visit.status, error or visit.error
        look.taken_at = now() if picture is not None else None
        return look, picture

    def _written_down(self, place: Place, files: VisitFiles, error: str | None = None) -> Look:
        missing = [NotGot(one.url, one.what, one.method, one.why, one.detail) for one in files.missing]
        return Look(place.name, place.url, list(place.reached_from), error=error, requests=files.asked, pings=files.pings, missing=missing, marks=marks_of(missing), as_browser=self.as_browser,
                    seen={"status": place.status, "title": place.title, "firewall": place.firewall})

    def _watch(self, look: Look, files: VisitFiles) -> None:
        # many pages in a row that didn't answer, while every one of them answered Muninn not long ago: the target stopped, or we are kept out
        if look.status is not None:
            self.silent = 0
        elif any(one.what == DOCUMENT and one.why == FAILED and one.url == look.final_url for one in files.missing):
            self.silent += 1
            self.stalled = self.stalled or self.silent >= self.config.stall_after


def marks_of(missing: list[NotGot]) -> list[str]:
    marks = []
    if any(one.why == SENDS_DATA for one in missing):
        marks.append(SENDS)
    if any(one.what == CALL and one.why == NOT_ALLOWED for one in missing):
        marks.append(ELSEWHERE)
    if any(one.what in (STYLE, SCRIPT) for one in missing):
        marks.append(UNSTYLED)
    return marks


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
