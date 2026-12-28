# A stand-in for ViracochaFiles' VisitFiles: the files a page may have, and what it asked for. Nothing here has a network, and the browser hasn't either.
from Bifrost.BifrostPage import Page
from Bifrost.BifrostParts import SENDS_DATA
from Viracocha.ViracochaFiles import Missing
import asyncio


class Files:
    """pages: url -> (status, headers, body), a Page, or a function of what is wanted. Anything else is refused."""

    def __init__(self, pages, name="www.example.com"):
        self.pages, self.name, self.asked, self.missing = pages, name, [], []

    async def answer(self, wanted):
        self.asked.append(wanted)
        answer = self.pages.get(wanted.url)
        if callable(answer):
            answer = answer(wanted)
        if asyncio.iscoroutine(answer):
            answer = await answer
        if answer is None:
            self.missing.append(Missing(wanted.url, wanted.what, wanted.method, SENDS_DATA if wanted.method == "POST" else "not allowed", "it isn't in the test"))
            return None
        if isinstance(answer, Page):
            return answer
        status, headers, body = answer
        cookies = [value for name, value in headers if name.lower() == "set-cookie"]
        return Page(wanted.url, status=status, body=body if isinstance(body, bytes) else body.encode(), cookies=cookies, headers={name.lower(): value for name, value in headers if name.lower() != "set-cookie"},
                    redirect=next((value for name, value in headers if name.lower() == "location"), None) if 300 <= status < 400 else None)

    @property
    def urls(self):
        return [wanted.url for wanted in self.asked]


def html(body, *headers, status=200):
    return status, [("Content-Type", "text/html; charset=utf-8"), *headers], body
