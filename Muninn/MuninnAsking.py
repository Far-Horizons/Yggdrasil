# Asking the names: every name on every port, through Bifrost, following redirects within the scope. One name or server that fails
# never ends the run; a target that stops answering altogether does (decision HP8).
from Bifrost.BifrostCookies import Chain
from Bifrost.BifrostHTTP import HttpClient
from Bifrost.BifrostPage import Page
from Muninn.MuninnConfig import MuninnConfig
from Muninn.MuninnResults import Hop, Host, Site
from Muninn.MuninnServers import Server, Servers
from common.headers import header_name
from urllib.parse import urlsplit
import asyncio
import time

HTTP_PORT, HTTPS_PORT = 80, 443
# what a normal browser sends along; a site that only looks at the User-Agent is rare
BROWSER_HEADERS = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8", "Accept-Language": "en-US,en;q=0.9"}


class Stalled(Exception):
    """The target stopped answering."""


def addresses(name: str, port: int) -> list[str]:
    """What to ask for a name on a port, in order: the next one only when the one before gives no answer (decision HP3)."""
    if port == HTTP_PORT:
        return [f"http://{name}/"]
    if port == HTTPS_PORT:
        return [f"https://{name}/"]
    return [f"https://{name}:{port}/", f"http://{name}:{port}/"]


class Asker:
    """client: Bifrost's, opened by the caller, with room for one request more than http_concurrency. on_site(site, first, last): a finished site with the first and the last page it gave;
    a coroutine, so it can ask for more (the favicon) with fetch(). on_event(text, level) hears what happens."""

    def __init__(self, client: HttpClient, config: MuninnConfig, hosts: list[Host], on_site, on_event=lambda text, level=1: None, clock=time.monotonic, sleep=asyncio.sleep):
        self.client, self.config, self.hosts, self.on_site, self.on_event, self.clock = client, config, hosts, on_site, on_event, clock
        self.servers = Servers(hosts, lambda: Server(config.per_address, config.pause, config.max_pauses, clock, sleep))
        self.jobs = len(hosts) * len(config.ports)
        self.skipped = 0                                        # jobs left out, because their server keeps saying no
        self.stalled = False
        self.silent = 0                                         # requests in a row without an answer
        self.answered: str | None = None                        # the last address that did answer
        # the requests waiting for an answer. Kept here and not left to the client, so that the check whether the target still
        # answers isn't last in line behind every request it is about
        self._slots = asyncio.Semaphore(config.http_concurrency)
        self._go = asyncio.Event()                              # not set: that check is going on, nothing else is sent
        self._go.set()
        self._pages: dict[tuple[str, bool], asyncio.Task] = {}  # address -> its page: http often sends on to what https asks for anyway
        own = {header_name(header) for header in config.headers}
        self.browser = {name: value for name, value in ({"User-Agent": config.browser_agent} | BROWSER_HEADERS).items() if name.lower() not in own}

    async def ask_all(self) -> None:
        tasks = [asyncio.create_task(self._ask(host, port)) for port in reversed(self.config.ports) for host in self.hosts]
        try:
            await asyncio.gather(*tasks)
            if self.silent and self.answered is not None:
                await self._still_there()       # the last ones were silent: were they, or did the target stop answering near the end?
        except Stalled:
            self.stalled = True
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _ask(self, host: Host, port: int) -> None:
        # one name on one port, to the end
        for url in addresses(host.name, port):
            site, first, last = await self._follow(host.name, url)
            if last is None:        # never asked, or only told "too many requests"
                self.skipped += 1
                self.on_event(f"{url}: skipped, its server keeps answering \"too many requests\"")
                return
            if first.status is not None:
                break
        await self.on_site(site, first, last)

    async def _follow(self, name: str, url: str) -> tuple[Site, Page | None, Page | None]:
        # answered: the last page that came. A redirect to a name that doesn't answer is still an answer of the site itself
        site, first, answered, as_browser, chain = Site(name, url), None, None, False, Chain()
        for followed in range(self.config.redirects + 1):
            page = await self.fetch(url, as_browser, chain)
            first = first or page
            if page is not None and page.status == 403 and self.config.tries_as_browser and not as_browser:
                # decision HP7: once more as a normal browser. Only when that helps is it what counts, for the rest of this site too
                chain = Chain()         # without what it got for the request that was refused
                other = await self.fetch(url, True, chain)
                if other is not None and other.status is not None and other.status not in (403, 429):
                    page, as_browser = other, True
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
            onward = self.client.onward(page.url, page.redirect) if page.redirect is not None and followed < self.config.redirects else None
            if onward is None:
                break
            site.hops.append(Hop(url, page.status, onward))
            url = onward
        site.status, site.error, site.address, site.headers, site.cookies = page.status, site.error or page.error, page.address, page.headers, page.cookies
        site.final_url = page.url if page.status is not None else None
        site.redirect, site.as_browser = page.redirect, as_browser
        site.tls_version, site.tls_error = first.tls_version, first.tls_error
        return site, first, page

    async def fetch(self, url: str, as_browser: bool = False, chain: Chain | None = None) -> Page | None:
        """One page, asked for once per run; None when its server keeps saying "too many requests". chain: the cookies of the site whose
        redirects are being followed. A page that is asked with one is another page than without: often the one a site sends us back to."""
        if chain is not None and chain.has(url):
            return await self._send(url, as_browser, chain)
        key = (url, as_browser)
        if key not in self._pages:
            self._pages[key] = asyncio.create_task(self._send(url, as_browser))
        page = await self._pages[key]
        if chain is not None and page is not None:
            chain.keep(url, page.cookies)
        return page

    async def _send(self, url: str, as_browser: bool, chain: Chain | None = None) -> Page | None:
        server = self.servers.of(urlsplit(url).hostname or "")
        page = None
        while True:
            async with server.slots:
                await server.wait()
                if server.given_up:
                    return page         # its own 429, or None when it was never asked
                async with self._slots:
                    await self._go.wait()
                    if server.paused:       # another request was told "too many" while this one waited for a place
                        continue
                    asked_at = self.clock()
                    page = await self.client.get(url, any_certificate=True, headers=self.browser if as_browser else None, most=self.config.max_body, chain=chain)
            await self._watch(page)
            if page.status != 429:
                return page
            after = page.headers.get("retry-after", "")
            server.pushed_back(asked_at, float(after) if after.isdecimal() else None)
            self.on_event(f"{url}: too many requests" + ("; giving up on its server" if server.given_up else "; its server is left alone for a while"))
            if server.given_up:
                return page

    async def _still_there(self) -> None:
        again = await self.client.get(self.answered, any_certificate=True, most=1)
        if again.status is None:
            raise Stalled

    async def _watch(self, page: Page) -> None:
        # many requests in a row without an answer: does the target still answer at all, or do these names just have no website?
        # A site that answered before is asked again to find out
        if page.refused:
            return
        if page.status is not None:
            self.silent, self.answered = 0, page.url
            return
        self.silent += 1
        if self.silent < self.config.stall_after or self.answered is None or not self._go.is_set():
            return
        self._go.clear()
        await self._still_there()       # when it isn't, everything else keeps holding still until it is cancelled
        self._go.set()
        self.on_event(f"{self.silent} requests in a row without an answer, but {self.answered} still answers", 2)
        self.silent = 0
