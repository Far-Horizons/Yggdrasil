# What a page does with what Chrome says, with a made-up Chrome: what the real one doesn't do on request.
import asyncio
import pytest
from Bifrost.BifrostPage import Page
from Viracocha import ViracochaPage
from Viracocha.ViracochaPage import BrowserPage, PageHangs, data_of, not_needed
from Viracocha.ViracochaPipe import BrowserGone, Refused
from Viracocha.tests.helpers import Files, html

WWW = "https://www.example.com/"


class Chrome:
    """answers: method -> a result, an exception, or a function of the parameters. asked: everything it was told."""

    def __init__(self, **answers):
        self.answers = {name.replace("_", "."): answer for name, answer in answers.items()}
        self.asked, self.listeners, self.gone = [], {}, asyncio.Event()

    def listen(self, session, listener):
        self.listeners[session] = listener

    def forget(self, session):
        self.listeners.pop(session, None)

    async def ask(self, method, session=None, **about):
        self.asked.append((method, session, about))
        answer = self.answers.get(method, {"frameTree": {"frame": {"id": "F"}}} if method == "Page.getFrameTree" else {})
        answer = answer(about) if callable(answer) else answer
        if asyncio.iscoroutine(answer):
            answer = await answer
        if isinstance(answer, Exception):
            raise answer
        return answer

    def wants(self, url=WWW, kind="Document", number="1", session="S", frame="F", method="GET", **headers):
        self.listeners[session]("Fetch.requestPaused", {"requestId": number, "request": {"url": url, "method": method, "headers": headers}, "frameId": frame, "resourceType": kind})

    def told(self, method):
        return [(session, about) for name, session, about in self.asked if name == method]


def play(script, files=None, **answers):
    async def go():
        chrome, wanted = Chrome(**answers), files if files is not None else Files({WWW: html("x")})
        page = BrowserPage(chrome, wanted, "C", "T", "S")
        await page.prepare(640, 400, {"userAgent": "me"}, None)
        try:
            return await asyncio.wait_for(script(page, chrome), 5)
        finally:
            await page.close()
            play.chrome = chrome
    return asyncio.run(go())


async def a_moment():
    await asyncio.sleep(0.02)


def test_an_answer_is_passed_on_without_what_was_undone_already():
    files = Files({WWW: Page(WWW, status=200, body=b"<p>", cookies=["a=1", "b=2"], headers={"content-type": "text/html", "content-encoding": "gzip", "content-length": "9", "transfer-encoding": "chunked"})})

    async def script(page, chrome):
        chrome.wants()
        await a_moment()
        return chrome.told("Fetch.fulfillRequest")
    ((session, given),) = play(script, files)
    assert (session, given["requestId"], given["responseCode"], given["body"]) == ("S", "1", 200, "PHA+")
    assert given["responseHeaders"] == [{"name": "content-type", "value": "text/html"}, {"name": "Set-Cookie", "value": "a=1"}, {"name": "Set-Cookie", "value": "b=2"}]


def test_what_chrome_doesnt_take_is_a_file_that_failed():
    async def script(page, chrome):
        chrome.wants()
        await a_moment()
        return page.visit.status, chrome.told("Fetch.failRequest")
    assert play(script, Fetch_fulfillRequest=Refused("Invalid http status code")) == (None, [("S", {"requestId": "1", "errorReason": "Failed"})])


def test_a_refused_file_is_blocked():
    async def script(page, chrome):
        chrome.wants(WWW + "no", "Image")
        await a_moment()
        return chrome.told("Fetch.failRequest")
    assert play(script) == [("S", {"requestId": "1", "errorReason": "BlockedByClient"})]


def test_only_the_top_of_the_page_is_the_page():
    async def script(page, chrome):
        chrome.wants(WWW)
        chrome.wants(WWW + "frame", frame="other", number="2")
        chrome.listeners["S"]("Target.attachedToTarget", {"sessionId": "S2"})
        await a_moment()
        chrome.wants(WWW + "inner", session="S2", frame="F", number="3")
        await a_moment()
        return page.visit.url, [wanted.main for wanted in page.files.asked]
    assert play(script) == (WWW, [True, False, False])


def test_a_new_part_of_a_page_only_goes_on_after_its_requests_are_watched():
    async def script(page, chrome):
        chrome.asked.clear()
        chrome.listeners["S"]("Target.attachedToTarget", {"sessionId": "S2"})
        await a_moment()
        return [method for method, session, _ in chrome.asked if session == "S2"]
    assert play(script) == ["Fetch.enable", "Target.setAutoAttach", "Runtime.runIfWaitingForDebugger"]


def test_a_part_whose_requests_chrome_cant_pause_goes_on_too():
    # they fail then: it has no network either way
    async def script(page, chrome):
        chrome.answers["Fetch.enable"] = Refused("'Fetch.enable' wasn't found")
        chrome.asked.clear()
        chrome.listeners["S"]("Target.attachedToTarget", {"sessionId": "S2"})
        await a_moment()
        return [method for method, session, _ in chrome.asked if session == "S2"]
    assert play(script) == ["Fetch.enable", "Runtime.runIfWaitingForDebugger"]


def test_a_page_that_keeps_chrome_busy_is_given_up(monkeypatch):
    monkeypatch.setattr(ViracochaPage, "PATIENCE", 0.05)
    monkeypatch.setattr(ViracochaPage, "NUDGE", 0.05)

    async def never(about):
        await asyncio.sleep(60)

    async def script(page, chrome):
        with pytest.raises(PageHangs):
            await page.picture()
        return chrome.told("Runtime.terminateExecution")
    assert len(play(script, Page_captureScreenshot=never)) == 1


def test_a_browser_that_ends_while_a_page_opens():
    async def script(page, chrome):
        opening = asyncio.create_task(page.go(WWW, 5, 0.1))
        await a_moment()
        chrome.gone.set()
        with pytest.raises(BrowserGone):
            await opening
    play(script)


async def never(about=None):
    await asyncio.sleep(60)


def test_a_browser_that_never_asks_for_the_page_is_a_timeout():
    visit = play(lambda page, chrome: page.go(WWW, 0.2, 0.1), Page_navigate=never)
    assert (visit.status, visit.error, visit.finished) == (None, "timeout", False)


@pytest.mark.parametrize("comes, status", [(True, 200), (False, None)])
def test_a_page_that_is_in_line_for_its_server_isnt_late(comes, status):
    async def later(wanted):
        await asyncio.sleep(0.5)
        return html("x") if comes else None

    async def script(page, chrome):
        opening = asyncio.create_task(page.go(WWW, 0.2, 0.1))
        await a_moment()
        chrome.wants()
        return await opening
    visit = play(script, Files({WWW: later}), Page_navigate=never)
    assert visit.status == status and not visit.finished        # Chrome never says that it is loaded: 0.2 seconds after it came it was over


def test_closing_throws_everything_away_also_when_something_is_still_on_its_way():
    async def never():
        await asyncio.sleep(60)

    async def script(page, chrome):
        chrome.wants()
        await a_moment()
    play(script, Files({WWW: lambda wanted: never()}))
    assert play.chrome.listeners == {} and play.chrome.told("Target.closeTarget") == [(None, {"targetId": "T"})] and play.chrome.told("Target.disposeBrowserContext") == [(None, {"browserContextId": "C"})]


@pytest.mark.parametrize("kind, url, headers, needed", [
    ("Other", WWW + "favicon.ico", {}, False), ("Other", WWW + "icon.png", {"Accept": "image/avif,*/*"}, False), ("Manifest", WWW + "m", {}, False), ("Prefetch", WWW + "p", {}, False),
    ("Fetch", WWW + "p", {"Sec-Purpose": "prefetch"}, False), ("Fetch", WWW + "p", {"Purpose": "prefetch"}, False),
    ("Other", WWW + "sw.js", {"accept": "*/*"}, True), ("Image", WWW + "favicon.ico", {"Accept": "image/avif"}, True), ("Document", WWW, {"Accept": "text/html"}, True)])
def test_what_no_visitor_would_see_isnt_asked_for(kind, url, headers, needed):
    assert not_needed({"url": url, "headers": headers}, kind) is not needed

    async def script(page, chrome):
        chrome.wants(url, kind, **headers)
        await a_moment()
        return page.files.urls, chrome.told("Fetch.failRequest")
    urls, failed = play(script)
    assert (urls, len(failed)) == (([url], 0 if url == WWW else 1) if needed else ([], 1))


# --- what the page is after its scripts ran, and what it wanted to send ---

@pytest.mark.parametrize("document, address", [(WWW + "orders#top", WWW + "orders"), ("about:blank", WWW), ("", WWW)])
def test_the_page_as_its_scripts_made_it(document, address):
    async def script(page, chrome):
        page.visit.url = WWW
        return await page.html(), chrome.asked[-1]
    made, asked = play(script, DOM_getDocument={"root": {"nodeId": 7, "documentURL": document}}, DOM_getOuterHTML={"outerHTML": "<p>made"})
    assert made == (address, "<p>made") and asked == ("DOM.getOuterHTML", "S", {"nodeId": 7, "includeShadowDOM": True})


@pytest.mark.parametrize("answer", [Refused("no"), BrowserGone("gone"), lambda about: never()])
def test_a_page_that_doesnt_say_costs_nothing(monkeypatch, answer):
    monkeypatch.setattr(ViracochaPage, "NUDGE", 0.05)

    async def script(page, chrome):
        return await page.html()
    assert play(script, DOM_getDocument=answer) is None


@pytest.mark.parametrize("asked, data", [
    ({}, (b"", False)), ({"hasPostData": True, "postDataEntries": [{"bytes": "YT0x"}, {"bytes": "JmI9Mg=="}], "postData": "a=1&b=2"}, (b"a=1&b=2", False)), ({"hasPostData": True, "postData": "a=\u00e9"}, ("a=\u00e9".encode(), False)),
    ({"hasPostData": True}, (b"", True)), ({"hasPostData": True, "postDataEntries": [{"bytes": "YQ=="}, {}]}, (b"a", True)),
])
def test_what_a_request_wants_to_send(asked, data):
    assert data_of(asked) == data
