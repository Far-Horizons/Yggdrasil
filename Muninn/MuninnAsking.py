# Asking the names: every name on every port, through Gna (who asks Bifrost and has the answers kept), following redirects within the scope. One name or server that fails
# never ends the run; a target that stops answering altogether does (decision HP8).
from Bifrost.BifrostCookies import Chain
from Bifrost.BifrostGate import IN_SCOPE, Reason
from Bifrost.BifrostPage import Page
from Bifrost.BifrostServers import Server, Servers
from Fulla.FullaList import as_time
from Gna.Gna import Answer, Asking, Gna
from Gna.GnaRequest import Request
from Muninn.MuninnConfig import MuninnConfig
from Muninn.MuninnResults import Hop, Host, Site
from common.headers import header_name
from common.path_scope import start_paths
from urllib.parse import urlsplit
import asyncio
import dataclasses
import time

HTTP_PORT, HTTPS_PORT = 80, 443


class Stalled(Exception):
    """The target stopped answering."""


class GivenUp(Exception):
    """This server keeps saying "too many requests", so it isn't asked any more."""


def addresses(name: str, port: int, path: str = "/") -> list[str]:
    """What to ask for a name on a port, in order: the next one only when the one before gives no answer (decision HP3)."""
    if port == HTTP_PORT:
        return [f"http://{name}{path}"]
    if port == HTTPS_PORT:
        return [f"https://{name}{path}"]
    return [f"https://{name}:{port}{path}", f"http://{name}:{port}{path}"]


class Asker:
    """gna: her client is Bifrost's, opened by the caller, with room for one request more than http_concurrency. on_site(site, first, last): a finished site with the first and the last page it gave;
    a coroutine, so it can ask for more (the favicon) with fetch(). on_event(text, level, kind) hears what happens: "site" for every site, "server" for a remark about one."""

    def __init__(self, gna: Gna, config: MuninnConfig, hosts: list[Host], on_site, on_event=lambda text, level=1: None, clock=time.monotonic, sleep=asyncio.sleep):
        self.gna, self.client, self.config, self.hosts, self.on_site, self.on_event, self.clock = gna, gna.client, config, hosts, on_site, on_event, clock
        self.servers = Servers({host.name: host.addresses for host in hosts}, lambda: Server(config.per_address, config.pause, config.max_pauses, config.longest_wait, clock, sleep), self.client.gate.knowledge)
        # where to begin on every site: its front page, or the parts of it that are in the path scope (decision PA3 in commonPathScope)
        self.starts = {host.name: start_paths(self.client.gate.rules.paths, host.name) for host in hosts}
        self.jobs = sum(len(self.starts[host.name]) for host in hosts) * len(config.ports)
        self.skipped = 0                                        # jobs left out, because their server keeps saying no
        self.stalled = False
        self.silent = 0                                         # requests in a row without an answer
        self.answered: str | None = None                        # the last address that did answer
        self._answered_for: Reason = IN_SCOPE                   # and with which reason it was asked
        self.unheard: set[str] = set()                          # the addresses that gave none since the last one that did. A copy says nothing about now, so it isn't an answer here
        # the requests waiting for an answer. Kept here and not left to the client, so that the check whether the target still
        # answers isn't last in line behind every request it is about
        self._slots = asyncio.Semaphore(config.http_concurrency)
        self._said: dict[Server, float] = {}                    # until when a server wants rest, as far as I was told
        self._go = asyncio.Event()                              # not set: that check is going on, nothing else is sent
        self._go.set()
        self._pages: dict[str, asyncio.Task] = {}               # address -> its answer: http often sends on to what https asks for anyway
        # whether a site met a normal browser; a User-Agent that was asked for, by the program or by me, is never replaced
        self.as_browser = config.as_browser and not any(header_name(header) == "user-agent" for header in config.headers)

    async def ask_all(self) -> None:
        tasks = [asyncio.create_task(self._ask(host, port, path)) for port in reversed(self.config.ports) for host in self.hosts for path in self.starts[host.name]]
        try:
            await asyncio.gather(*tasks)
            if self.silent and self.answered is not None:
                await self._still_there()       # the last ones were silent: were they, or did the target stop answering near the end?
        except Stalled:
            self.stalled = True
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _ask(self, host: Host, port: int, path: str) -> None:
        # one part of one name on one port, to the end
        for url in addresses(host.name, port, path):
            site, first, last = await self._follow(host.name, url)
            if last is None:        # never asked, or only told "too many requests"
                self.skipped += 1
                self.on_event(f"{url}: skipped, its server keeps answering \"too many requests\"", kind="server")
                return
            if first.status is not None:
                break
        await self.on_site(site, first, last)

    async def _follow(self, name: str, url: str) -> tuple[Site, Page | None, Page | None]:
        # answered: the last page that came. A redirect to a name that doesn't answer is still an answer of the site itself
        site, first, answered, chain = Site(name, url), None, None, Chain()
        for followed in range(self.config.redirects + 1):
            answer = await self.fetch(url, chain, reason=self.client.on_visit(url, site.url), began=site.url)
            page = answer.page if answer is not None else None
            first = first or page
            if page is None or page.status is None:
                if answered is None:
                    if page is None:
                        return site, first, None
                    break
                site.hops.pop()
                site.error = f"it sends on to {url}: {'too many requests' if page is None else page.error}"
                page = answered
                break
            answered = page
            site.fetched_at = as_time(answer.fetched_at)
            onward = self.client.onward(page.url, page.redirect, began=site.url) if page.redirect is not None and followed < self.config.redirects else None
            if onward is None:
                break
            site.hops.append(Hop(url, page.status, onward))
            url = onward
        site.status, site.error, site.address, site.headers, site.cookies = page.status, site.error or page.error, page.address, page.headers, page.cookies
        site.final_url = page.url if page.status is not None else None
        site.redirect, site.as_browser = page.redirect, self.as_browser
        site.tls_version, site.tls_error = first.tls_version, first.tls_error
        return site, first, page

    async def fetch(self, url: str, chain: Chain | None = None, icon_of: str | None = None, reason: Reason = IN_SCOPE, began: str | None = None) -> Answer | None:
        """One page, asked for once per run, and not at all when there is a copy that is recent enough; None when its server keeps saying "too many requests". chain: the cookies of the site whose
        redirects are being followed. A page that is asked with one is another page than without: often the one a site sends us back to. icon_of: the page whose icon this is.
        reason: why it is asked, which on_visit knows for what a site sends us on to. began: the address where that visit began."""
        request = Request(url, reason, began if began != url else None, most=self.config.max_body, any_certificate=True, icon_of=icon_of)
        if chain is not None and chain.has(url):
            return await self._send(dataclasses.replace(request, chain=chain))
        if url not in self._pages:
            self._pages[url] = asyncio.create_task(self._send(request))
        answer = await self._pages[url]
        if chain is not None and answer is not None:
            chain.keep(url, answer.page.cookies)
        return answer

    async def _send(self, request: Request) -> Answer | None:
        name = urlsplit(request.url).hostname or ""
        server, answer = self.servers.of(name), None
        while True:
            try:
                answer = await self.gna.get(request, self.config.copy_minutes * 60, keep=lambda page: self.config.keep_pages, sending=lambda ask: self._when_it_may(server, name, request.reason, ask))
            except GivenUp:
                return answer               # its own 429, or None when it was never asked
            if answer.reused and self.answered is None:
                # it answered a few minutes ago, so it can tell whether the target still does. Without it, a target that went silent after
                # Charon would look like one without websites. The first one is always where a visit begins, so it is in scope by itself
                self.answered = answer.page.url
            if answer.page.status != 429:
                return answer
            self.on_event(f"{request.url}: too many requests" + ("; giving up on its server" if server.given_up else ""), kind="server")
            if server.given_up:
                return answer

    async def _when_it_may(self, server: Server, name: str, reason: Reason, ask: Asking) -> Page:
        # what goes around one request: its server has room and isn't being left alone, and so has the run. What came is looked at before anything
        # else can leave: "too many requests", or a target that stopped answering
        while True:
            async with server.slots:
                self._say_rest(server, name)
                await server.wait()
                if server.given_up:
                    raise GivenUp
                async with self._slots:
                    await self._go.wait()
                    if server.paused:       # another request was told "too many" while this one waited for a place
                        continue
                    asked_at = self.clock()
                    page = await ask()
            await self._watch(page, reason)
            server.heard(page, asked_at)
            if not page.rest:
                return page
            # the server asked for rest while this one waited for its turn, so it never left: once more, after that

    def _say_rest(self, server: Server, name: str) -> None:
        # once for every rest, and not for every site that waits for it
        until = self.clock() + server.left
        if server.left and not server.given_up and until > self._said.get(server, 0.0) + 1:
            self._said[server] = until
            self.on_event(f"{name}: its server wants to be left alone for {server.left:,.0f} seconds; the others go on", kind="server")

    async def _still_there(self) -> None:
        again = await self.client.get(self.answered, self._answered_for, any_certificate=True, most=1)
        if again.status is None and not again.refused:         # refused: that one wants rest, which says nothing about the others
            raise Stalled

    async def _watch(self, page: Page, reason: Reason) -> None:
        # many requests in a row without an answer: does the target still answer at all, or do these names just have no website?
        # A site that answered before is asked again to find out
        if page.refused:
            return
        if page.status is not None:
            self.silent, self.answered, self._answered_for = 0, page.url, reason
            self.unheard.clear()
            return
        self.silent += 1
        self.unheard.add(page.url)
        if self.silent < self.config.stall_after or self.answered is None or not self._go.is_set():
            return
        self._go.clear()
        await self._still_there()       # when it isn't, everything else keeps holding still until it is cancelled
        self._go.set()
        self.on_event(f"{self.silent} requests in a row without an answer, but {self.answered} still answers", 2, "server")
        self.silent = 0
