# Downloads: a whole file from one of the listed services (BifrostServices), outside any run. For the lists that modules work with.
from Bifrost import BifrostHTTP
from Bifrost.BifrostGate import SERVICE, Gate
from Bifrost.BifrostPage import Page
from Heimdall.HeimdallDecision import Rules
import asyncio


class DownloadFailed(OSError):
    """The list couldn't be fetched; the text says why."""


def download(url: str, timeout: float = 120.0, stand_in=None, most: int | None = None) -> bytes:
    """A whole file from a listed service (BifrostServices), or DownloadFailed. most: for a file that is larger than a list."""
    async def fetch() -> Page:
        gate = Gate(Rules(scope=[]))        # no target, so nothing but the listed services
        async with BifrostHTTP.HttpClient(gate, timeout, stand_in=stand_in) as client:
            return await client.get(url, reason=SERVICE, redirects=5, most=most or BifrostHTTP.MOST_LIST)
    page = asyncio.run(fetch())
    if page.status == 200 and page.cut:
        raise DownloadFailed(f"{page.url} didn't come whole: {page.broken or 'it is larger than what is read of a list'}")
    if page.status != 200:
        where = f", which sends us on to {page.redirect}" if page.redirect else ""
        raise DownloadFailed(page.error or f"{page.url} answered {page.status}{where}")
    return page.body
