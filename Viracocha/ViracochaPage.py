# One page in the browser, from opening it until it is thrown away. Every file it wants is paused by Chrome and asked for here
# (files.answer, ViracochaFiles); what comes back is given to the page, and what doesn't is a file that failed. Nothing gets out in another
# way, since the browser has no network: a request Chrome doesn't tell us about simply fails.
from Bifrost.BifrostParts import CALL, DOCUMENT, FONT, IMAGE, MEDIA, OTHER, PING, SCRIPT, STYLE, Wanted
from Viracocha.ViracochaFiles import VisitFiles
from Viracocha.ViracochaPipe import BrowserGone, Pipe, Refused
from dataclasses import dataclass, field
import asyncio
import base64
import time

PATIENCE = 10.0         # seconds for something Chrome does by itself. A page whose script never ends keeps it from answering
NUDGE = 3.0             # seconds until such a script is stopped

# what Chrome calls the kinds of files, and what they are to us. A stream of events never ends, like a film
KINDS = {"Document": DOCUMENT, "Stylesheet": STYLE, "Script": SCRIPT, "Font": FONT, "Image": IMAGE, "XHR": CALL, "Fetch": CALL, "Preflight": CALL,
         "Ping": PING, "CSPViolationReport": PING, "Media": MEDIA, "TextTrack": MEDIA, "EventSource": MEDIA}
NOT_TO_PASS_ON = ("content-encoding", "content-length", "transfer-encoding")     # it was unpacked already


class PageHangs(Exception):
    """The page keeps the browser from doing anything else with it."""


class PageCrashed(Exception):
    """The page's own part of the browser ended; the browser itself goes on."""


@dataclass(frozen=True)
class Session:
    """What makes a site see a logged-in visitor. Nothing makes these yet: accounts are for a module of their own (Eidolon's decision SH19).
    cookies: as Chrome takes them (name, value, domain, path, secure, httpOnly)."""
    cookies: tuple[dict, ...] = field(default=(), repr=False)       # never in a message or a log


@dataclass
class Visit:
    """How opening a page went."""
    url: str                        # where it ended up
    status: int | None = None       # of the page itself; None: there is no page
    error: str | None = None        # why there is none
    finished: bool = False          # it was done, and not just out of time


class BrowserPage:
    """Made by Browser.page(). files: what decides about every file the page wants, and fetches it."""

    def __init__(self, pipe: Pipe, files: VisitFiles, context: str, target: str, session: str, clock=time.monotonic):
        self.pipe, self.files, self.context, self.target, self.session, self.clock = pipe, files, context, target, session, clock
        self.frame: str | None = None
        self.visit = Visit("")
        self.crashed = False
        self._sessions = {session}              # of the page, its frames and its workers
        self._tasks: set[asyncio.Task] = set()
        self._open_requests = 0
        self._loaded = False
        self._changed = asyncio.Event()
        self._last = clock()                    # when something last happened

    # --- opening ---

    async def prepare(self, width: int, height: int, identity: dict, account: Session | None) -> None:
        self.pipe.listen(self.session, lambda method, about: self._happened(self.session, method, about))
        ask = self._ask
        self.frame = (await ask("Page.getFrameTree"))["frameTree"]["frame"]["id"]
        await ask("Page.enable")
        await self._watch(self.session)
        await ask("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
        await ask("Emulation.setUserAgentOverride", **identity)
        if account is not None and account.cookies:
            await self._in_time(self.pipe.ask("Storage.setCookies", cookies=list(account.cookies), browserContextId=self.context))

    async def _watch(self, session: str) -> None:
        # from here on every file this part of the page wants is asked for, and every part it makes comes to us first
        await self._ask("Fetch.enable", session, patterns=[{"urlPattern": "*"}])
        await self._ask("Target.setAutoAttach", session, autoAttach=True, waitForDebuggerOnStart=True, flatten=True)

    async def go(self, url: str, most: float, settle: float) -> Visit:
        """Opens the address, and waits until the page is finished: it is loaded and hasn't asked for anything for `settle` seconds.
        most: how long all of it may take, from when the page itself came; what is there by then is the page. Before that it can be in line for a
        server that gets few requests, behind the files of another page, and a page that was never asked for isn't one that failed."""
        self.visit, until = Visit(url), self.clock() + most
        self._last = self.clock()
        opening = asyncio.create_task(self.pipe.ask("Page.navigate", self.session, url=url))
        try:
            while not self._finished(settle):
                self._stop_when_over()
                if opening.done() and self._no_page(opening):
                    return self.visit
                if self.visit.status is None and self._open_requests:       # Bifrost's own timeout ends this, once it has left
                    until = self.clock() + most
                left = until - self.clock()
                if left <= 0:
                    break
                self._changed.clear()
                quiet = self._last + settle - self.clock() if self._loaded and not self._open_requests else left
                try:
                    async with asyncio.timeout(max(0.01, min(left, quiet, 0.5))):
                        await self._changed.wait()
                except TimeoutError:
                    pass
            else:
                self.visit.finished = True
        finally:
            opening.cancel()
            await asyncio.gather(opening, return_exceptions=True)
        if self.visit.status is None:
            self.visit.error = self._why_no_page() or "timeout"
        return self.visit

    def _no_page(self, opening: asyncio.Task) -> bool:
        # whether opening the address came to nothing. A page that sends on by itself isn't that: another one comes
        if isinstance(opening.exception(), Refused):
            self.visit.error = str(opening.exception())
            return True
        opened = opening.result()
        if opened.get("isDownload"):
            self.visit.status, self.visit.error = None, "it is a download, not a page"
            return True
        if opened.get("errorText") and self.visit.status is None and not self._open_requests:
            self.visit.error = self._why_no_page() or opened["errorText"]
            return True
        return False

    def _finished(self, settle: float) -> bool:
        return self._loaded and self._open_requests == 0 and self.clock() - self._last >= settle and self.visit.status is not None

    def _why_no_page(self) -> str | None:
        # the page itself is the last document that was asked for; what became of it is in what is missing
        missing = next((one for one in reversed(self.files.missing) if one.what == DOCUMENT and one.url == self.visit.url), None)
        return f"{missing.why}: {missing.detail}" if missing is not None and missing.detail else missing.why if missing is not None else None

    def _stop_when_over(self) -> None:
        if self.pipe.gone.is_set():
            raise BrowserGone("the browser ended")
        if self.crashed:
            raise PageCrashed(f"{self.visit.url} made its part of the browser crash")

    # --- using it ---

    async def picture(self) -> bytes:
        """What a visitor sees, as a PNG: the top of the page, as large as the window."""
        try:
            async with asyncio.timeout(NUDGE):
                taken = await self.pipe.ask("Page.captureScreenshot", self.session, format="png")
        except TimeoutError:
            # a script that never ends holds everything up. It is stopped, and what was drawn is the picture
            await self._ask("Runtime.terminateExecution")
            taken = await self._ask("Page.captureScreenshot", format="png")
        self._stop_when_over()
        return base64.b64decode(taken["data"])

    async def html(self) -> tuple[str, str] | None:
        """The page as its scripts made it: the address it has now, and its HTML. Best asked for after the picture, which stops a script that never ends. None: it
        doesn't say, and that is no reason to lose the visit."""
        try:
            async with asyncio.timeout(NUDGE):
                # asked of the browser, not of the page: a page can change what its own scripts are told
                root = (await self.pipe.ask("DOM.getDocument", self.session, depth=0))["root"]
                made = await self.pipe.ask("DOM.getOuterHTML", self.session, nodeId=root["nodeId"], includeShadowDOM=True)
        except (TimeoutError, Refused, BrowserGone):
            return None
        # a script can give the page another address without loading anything
        now = root.get("documentURL", "").partition("#")[0]
        return now if now.startswith(("http://", "https://")) else self.visit.url, made["outerHTML"]

    # --- what happens in it ---

    def _happened(self, session: str, method: str, about: dict) -> None:
        if method == "Fetch.requestPaused":
            self._start(self._bring(session, about))
        elif method == "Target.attachedToTarget":
            self._start(self._new_part(session, about["sessionId"]))
        elif method == "Page.loadEventFired" and session == self.session:
            self._loaded = True
        elif method == "Page.javascriptDialogOpening":
            self._start(self._ask("Page.handleJavaScriptDialog", session, accept=False))
        elif method == "Inspector.targetCrashed" and session == self.session:
            self.crashed = True
        else:
            return
        self._touch()

    def _touch(self) -> None:
        self._last = self.clock()
        self._changed.set()

    def _start(self, work) -> None:
        async def quietly():
            try:
                await work
            except (Refused, PageHangs, BrowserGone):
                pass        # that part of the page is gone already, or all of it: go() sees that
        task = asyncio.create_task(quietly())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _new_part(self, parent: str, session: str) -> None:
        # a frame of another site, or a worker. It waits until we let it go on, also when Chrome can't pause its requests for us:
        # then they fail, since there is no network
        self._sessions.add(session)
        self.pipe.listen(session, lambda method, about: self._happened(session, method, about))
        try:
            await self._watch(session)
        except Refused:
            pass
        await self._ask("Runtime.runIfWaitingForDebugger", session)

    async def _bring(self, session: str, about: dict) -> None:
        asked, what = about["request"], KINDS.get(about["resourceType"], OTHER)
        main = what == DOCUMENT and about.get("frameId") == self.frame and session == self.session
        if main:
            self._loaded, self.visit.url, self.visit.status = False, asked["url"], None
        if not_needed(asked, about["resourceType"]):
            await self._ask("Fetch.failRequest", session, requestId=about["requestId"], errorReason="Aborted")
            return
        self._open_requests += 1
        try:
            page = await self.files.answer(Wanted(asked["url"], what, asked["method"], asked.get("headers", {}), main, *data_of(asked)))
            if page is None:
                await self._ask("Fetch.failRequest", session, requestId=about["requestId"], errorReason="BlockedByClient")
                return
            if main and page.redirect is None:
                self.visit.status = page.status
            headers = [{"name": name, "value": value} for name, value in page.headers.items() if name.lower() not in NOT_TO_PASS_ON]
            headers += [{"name": "Set-Cookie", "value": cookie} for cookie in page.cookies]
            try:
                await self._ask("Fetch.fulfillRequest", session, requestId=about["requestId"], responseCode=page.status, responseHeaders=headers, body=base64.b64encode(page.body).decode())
            except Refused:         # a status or a header Chrome doesn't take
                if main:
                    self.visit.status = None
                await self._ask("Fetch.failRequest", session, requestId=about["requestId"], errorReason="Failed")
        finally:
            self._open_requests -= 1
            self._touch()

    # --- asking Chrome ---

    async def _ask(self, method: str, session: str | None = None, **parameters) -> dict:
        return await self._in_time(self.pipe.ask(method, session or self.session, **parameters))

    async def _in_time(self, asking) -> dict:
        try:
            async with asyncio.timeout(PATIENCE):
                return await asking
        except TimeoutError:
            raise PageHangs(f"{self.visit.url or 'the page'} keeps the browser busy") from None

    async def close(self) -> None:
        """Throws it away, with its cookies and everything it kept."""
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for session in self._sessions:
            self.pipe.forget(session)
        for method, about in (("Target.closeTarget", {"targetId": self.target}), ("Target.disposeBrowserContext", {"browserContextId": self.context})):
            try:
                await self._in_time(self.pipe.ask(method, **about))
            except (Refused, PageHangs, BrowserGone):
                pass


def data_of(asked: dict) -> tuple[bytes, bool]:
    """What a request wants to send, and whether that isn't all of it: Chrome leaves out what is very long, and files."""
    entries = asked.get("postDataEntries") or []
    data = b"".join(base64.b64decode(one["bytes"]) for one in entries if "bytes" in one) or asked.get("postData", "").encode("utf-8", "replace")
    return data, bool(asked.get("hasPostData")) and (not data or any("bytes" not in one for one in entries))


def not_needed(asked: dict, kind: str) -> bool:
    # what a browser asks for that isn't on the page: its own icon, and what it may want next. No visitor would see it in a picture
    headers = {name.lower(): value for name, value in asked.get("headers", {}).items()}
    accepts, for_later = headers.get("accept", ""), "prefetch" in headers.get("sec-purpose", "") + headers.get("purpose", "")
    return for_later or kind in ("Prefetch", "Manifest") or kind == "Other" and (accepts.startswith("image/") or asked["url"].endswith("/favicon.ico"))
