# The browser that other modules use: `async with Browser(config) as browser: async with browser.page(files) as page: ...`. Every page
# gets an empty profile of its own, that is thrown away afterwards. When the browser ends (it crashed, say) the next page starts a new one.
from Bifrost.BifrostChrome import BRANDS, USER_AGENT, VERSION
from Bifrost.BifrostHTTP import USER_AGENT as OURSELVES
from Viracocha import ViracochaBox
from Viracocha.ViracochaBox import NoBrowser
from Viracocha.ViracochaConfig import ViracochaConfig
from Viracocha.ViracochaFiles import VisitFiles
from Viracocha.ViracochaPage import BrowserPage, Session
from Viracocha.ViracochaPipe import BrowserGone, Pipe
from contextlib import asynccontextmanager
import asyncio
import re

START_TIME = 30.0           # seconds a browser gets to start


def identity(as_browser: bool, own_agent: str | None) -> dict:
    """Who the page's scripts see, the same as what Bifrost says in the headers. own_agent: a User-Agent the program requires."""
    if own_agent is not None or not as_browser:
        return {"userAgent": own_agent or OURSELVES}
    brands = [{"brand": brand, "version": version} for brand, version in re.findall(r'"([^"]+)";v="(\d+)"', BRANDS)]
    return {"userAgent": USER_AGENT, "acceptLanguage": "en-US,en", "platform": "Linux x86_64",
            "userAgentMetadata": {"brands": brands, "fullVersionList": [one | {"version": f"{one['version']}.0.0.0"} for one in brands], "fullVersion": f"{VERSION}.0.0.0",
                                  "platform": "Linux", "platformVersion": "", "architecture": "x86", "model": "", "mobile": False, "bitness": "64"}}


class Browser:
    """as_browser, own_agent: as the module sends its requests (Bifrost). started: how many browsers it took."""

    def __init__(self, config: ViracochaConfig, as_browser: bool = True, own_agent: str | None = None):
        self.config, self.as_browser, self.own_agent = config, as_browser, own_agent
        self.started = 0
        self._boxed, self._pipe = None, None
        self._starting = asyncio.Lock()

    async def __aenter__(self) -> "Browser":
        await self._running()       # one that can't start is known before anything is asked
        return self

    async def __aexit__(self, *exc) -> None:
        await self._end()

    async def _running(self) -> Pipe:
        async with self._starting:
            if self._pipe is not None and not self._pipe.gone.is_set():
                return self._pipe
            await self._end()
            self._boxed = await ViracochaBox.start(self.config, self.as_browser and self.own_agent is None)
            self._pipe = Pipe(self._boxed.to_it, self._boxed.from_it)
            await self._pipe.open()
            self.started += 1
            try:
                async with asyncio.timeout(START_TIME):
                    await self._pipe.ask("Browser.getVersion")
            except (BrowserGone, TimeoutError):
                said = self._boxed.said()
                await self._end()
                raise NoBrowser(f"the browser didn't start: {said}") from None
            return self._pipe

    async def _end(self) -> None:
        boxed, pipe, self._boxed, self._pipe = self._boxed, self._pipe, None, None
        if pipe is not None:
            await pipe.close()
        if boxed is not None:
            await boxed.end()

    @asynccontextmanager
    async def page(self, files: VisitFiles, width: int, height: int, account: Session | None = None):
        """An empty page, as large as asked. files: what it may load (ViracochaFiles, Files.visit). account: to be logged in with, later."""
        pipe = await self._running()
        page = None
        async with asyncio.timeout(START_TIME):
            context = (await pipe.ask("Target.createBrowserContext"))["browserContextId"]
            await pipe.ask("Browser.setDownloadBehavior", behavior="deny", browserContextId=context)
            target = (await pipe.ask("Target.createTarget", url="about:blank", browserContextId=context, width=width, height=height))["targetId"]
            session = (await pipe.ask("Target.attachToTarget", targetId=target, flatten=True))["sessionId"]
        page = BrowserPage(pipe, files, context, target, session)
        try:
            await page.prepare(width, height, identity(self.as_browser, self.own_agent), account)
            yield page
        finally:
            await page.close()
