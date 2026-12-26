import asyncio
import urllib.request
import curl_cffi
import httpx
import pytest
from Bifrost import BifrostConnection, BifrostHTTP
from Bifrost.BifrostGate import Gate
from Heimdall.HeimdallDecision import Rules

# The guard in conftest.py: no test may send an HTTP request that could leave this machine. Requests to 127.0.0.1 (a
# stub server) and httpx.MockTransport (sends nothing) are allowed. The names here are under .invalid and the addresses
# are documentation addresses, so even with a broken guard nothing real would be asked.

REFUSED = "a test tried to send a real HTTP request"


@pytest.mark.parametrize("url", ["https://guard-check.invalid/", "http://192.0.2.80/", "http://[2001:db8::80]/"])
def test_async_requests_off_this_machine_are_refused(url):
    async def go():
        async with httpx.AsyncClient() as client:
            await client.get(url)
    with pytest.raises(AssertionError, match=REFUSED):
        asyncio.run(go())


def ask_bifrost(url, as_browser=True):
    async def go():
        async with BifrostHTTP.HttpClient(Gate(Rules(scope=["*.guard-check.invalid"])), timeout=1, as_browser=as_browser) as client:
            return await client.get(url)
    return asyncio.run(go())


def test_bifrosts_client_cant_look_a_name_up():
    with pytest.raises(AssertionError, match="a test tried to look up a real name"):
        ask_bifrost("https://www.guard-check.invalid/")


@pytest.mark.parametrize("as_browser", [True, False])
def test_bifrosts_client_cant_connect_off_this_machine(monkeypatch, as_browser):
    # also when a test gives a name an address and calls that one public
    async def addresses_of(host, port):
        return ["192.0.2.80"]
    monkeypatch.setattr(BifrostConnection, "addresses_of", addresses_of)
    monkeypatch.setattr(BifrostConnection, "is_public", lambda address: True)
    with pytest.raises(AssertionError, match=REFUSED):
        ask_bifrost("https://www.guard-check.invalid/", as_browser)


def test_sync_requests_off_this_machine_are_refused():
    with pytest.raises(AssertionError, match=REFUSED):
        httpx.get("https://guard-check.invalid/")


def test_urllib_is_refused():
    with pytest.raises(AssertionError, match=REFUSED):
        urllib.request.urlopen("https://guard-check.invalid/")


def test_a_mock_transport_is_allowed():
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text="ok")))
    assert client.get("https://guard-check.invalid/").text == "ok"


def test_curl_by_any_other_way_is_refused():
    # it has connections of its own, which nothing in Python sees
    curl = curl_cffi.Curl()
    curl.setopt(curl_cffi.CurlOpt.URL, "http://192.0.2.80/")
    with pytest.raises(AssertionError, match=REFUSED):
        curl.perform()

    async def go():
        many = curl_cffi.AsyncCurl()
        try:
            many.add_handle(curl)
        finally:
            await many.close()
    with pytest.raises(AssertionError, match=REFUSED):
        asyncio.run(go())
