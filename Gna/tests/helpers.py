from Bifrost.BifrostGate import Gate
from Bifrost.BifrostHTTP import HttpClient
from Heimdall.HeimdallDecision import Rules
import httpx

URL = "https://www.example.com/"


def gate(warnings=None, **fields) -> Gate:
    return Gate(Rules(**({"scope": ["*.example.com"]} | fields)), warn=(warnings if warnings is not None else []).append)


class Web:
    """url -> a response, or a function that makes one (a coroutine too); anything else is a 404. asked: every request, in order."""

    def __init__(self, pages=None):
        self.pages, self.asked = pages or {}, []

    async def __call__(self, request):
        self.asked.append(request)
        answer = self.pages.get(str(request.url), httpx.Response(404))
        answer = answer(request) if callable(answer) else answer
        return await answer if hasattr(answer, "__await__") else answer

    @property
    def urls(self) -> list[str]:
        return [str(request.url) for request in self.asked]


def client(web=None, one=None, as_browser=True) -> HttpClient:
    return HttpClient(one or gate(), timeout=1, stand_in=httpx.MockTransport(web or Web()), as_browser=as_browser)
