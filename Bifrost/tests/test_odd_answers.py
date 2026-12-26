# What servers send that no sensible server would, and what looks normal until it isn't. Every one of these ended a run, hung it, or
# went out of scope before the logic review of 2026-12-25. Real connections, to servers on 127.0.0.1.
import asyncio
import gzip
import time
import tracemalloc
import zlib
import httpx
import pytest
from Bifrost import BifrostConnection, BifrostHTTP
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostCookies import Chain
from Bifrost.BifrostDownload import DownloadFailed, download
from Bifrost.BifrostHTTP import SERVICE, HttpClient
from Bifrost.BifrostPage import Page
from Heimdall.HeimdallDecision import Rules

WWW = "www.example.com"


AS_BROWSER = {0: True}      # which of the two ways to connect a test uses; set by the fixture


@pytest.fixture(autouse=True, params=[True, False], ids=["as Chrome", "as ourselves"])
def names(request, monkeypatch):
    # every name is this machine
    monkeypatch.setitem(AS_BROWSER, 0, request.param)
    asked = []

    async def addresses_of(host, port):
        asked.append(host)
        return ["127.0.0.1"]
    monkeypatch.setattr(BifrostConnection, "addresses_of", addresses_of)
    monkeypatch.setattr(BifrostConnection, "is_public", lambda address: True)
    return asked


def gate(**fields):
    return Gate(Rules(**({"scope": ["*.example.com"]} | fields)), warn=[].append)


def ask(*answer, names=(WWW,), one=None, timeout=5, seen=None, drip=None, concurrency=10, **how):
    # answer: the pieces of the raw answer; drip: a byte sent again and again after them, without an end
    async def handle(reader, writer):
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            if seen is not None:
                seen.append(request.decode())
            for piece in answer:
                writer.write(piece)
                await writer.drain()
            while drip:
                writer.write(drip)
                await writer.drain()
                await asyncio.sleep(0.05)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    async def go():
        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            async with HttpClient(one or gate(), timeout, concurrency, as_browser=AS_BROWSER[0]) as client:
                return [await client.get(f"http://{name}:{port}/", **how) for name in names]
        finally:
            server.close()
    pages = asyncio.run(go())
    return pages if len(names) > 1 else pages[0]


def head(*lines, status="200 OK"):
    return "\r\n".join([f"HTTP/1.1 {status}", *lines, "", ""]).encode("latin-1")


# --- pages without an end ---

@pytest.mark.parametrize("before", [[head("Content-Type: text/html"), b"<title>Live</title>"], [head("Transfer-Encoding: chunked"), b"13\r\n<title>Live</title>\r\n"]])
def test_a_page_that_never_ends_is_what_came_until_then(before):
    started = time.monotonic()
    page = ask(*before, drip=b"1\r\n.\r\n", timeout=0.5)
    assert time.monotonic() - started < 2 and page.status == 200 and page.body.startswith(b"<title>Live</title>")
    assert (page.cut, page.broken, page.error) == (True, "timeout", None)


def test_headers_that_never_end_are_no_answer():
    page = ask(b"HTTP/1.1 200 OK\r\n", drip=b"X: 1\r\n", timeout=0.3)
    assert (page.status, page.error) == (None, "timeout")


# --- answers that break off: what did come counts ---

@pytest.mark.parametrize("answer", [
    [head("Content-Length: 999"), b"<title>Hi</title>"], [head("Transfer-Encoding: chunked"), b"11\r\n<title>Hi</title>\r\n"],
    [head("Transfer-Encoding: chunked"), b"11\r\n<title>Hi</title>\r\nnonsense\r\n"]])
def test_a_body_that_breaks_off_keeps_the_answer_and_what_came(answer):
    page = ask(*answer)
    assert (page.status, page.body, page.cut) == (200, b"<title>Hi</title>", True) and page.broken and page.error is None


def test_a_body_that_isnt_packed_as_it_says_keeps_the_answer():
    page = ask(head("Content-Encoding: gzip", "Content-Length: 5"), b"hello")
    assert (page.status, page.body, page.cut) == (200, b"", True) and "error" in page.broken.lower()


def test_a_whole_page_isnt_broken():
    page = ask(head("Content-Length: 5"), b"hello")
    assert (page.body, page.cut, page.broken) == (b"hello", False, None)


# --- packed pages ---

RAW = zlib.compressobj(wbits=-15)
PACKED = {"gzip": gzip.compress(b"hello" * 100), "x-gzip": gzip.compress(b"hello" * 100), "deflate": zlib.compress(b"hello" * 100), "Deflate": RAW.compress(b"hello" * 100) + RAW.flush()}


@pytest.mark.parametrize("name", PACKED)
def test_packed_pages_are_read_also_in_pieces(name):
    body = PACKED[name]
    pieces = [body[at:at + 7] for at in range(0, len(body), 7)]
    page = ask(head(f"Content-Encoding: {name}", f"Content-Length: {len(body)}"), *pieces)
    assert (page.body, page.cut, page.broken) == (b"hello" * 100, False, None)


def test_a_small_page_that_unpacks_to_a_huge_one_stays_small():
    bomb = gzip.compress(b"\0" * 200_000_000, 9)
    tracemalloc.start()
    page = ask(head("Content-Encoding: gzip", f"Content-Length: {len(bomb)}"), bomb, timeout=20, most=1000)
    highest = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert (len(page.body), page.cut) == (1000, True) and highest < 20_000_000


def test_a_page_packed_twice_is_read_as_chrome_only_and_stays_small_too():
    body = gzip.compress(gzip.compress(b"hello"))
    page = ask(head("Content-Encoding: gzip, gzip", f"Content-Length: {len(body)}"), body)
    if AS_BROWSER[0]:
        assert (page.status, page.body) == (200, b"hello")
    else:
        assert (page.status, page.body) == (200, b"") and "gzip, gzip" in page.broken
    bomb = gzip.compress(gzip.compress(b"\0" * 100_000_000, 9), 9)
    page = ask(head("Content-Encoding: gzip, gzip", f"Content-Length: {len(bomb)}"), bomb, most=1000)
    assert page.status == 200 and len(page.body) <= 1000 and page.cut


def test_only_what_can_be_read_is_asked_for():
    seen = []
    ask(head("Content-Length: 0"), seen=seen)
    assert "accept-encoding: gzip, deflate\r\n" in seen[0].lower()


# --- text encodings that aren't ---

@pytest.mark.parametrize("name", ["hex", "base64", "rot13", "idna", "undefined", "zlib", "nonsense"])
def test_any_charset_gives_a_text(name):
    page = ask(head(f"Content-Type: text/html; charset={name}", "Content-Length: 5"), b"h\xc3\xa9y!")
    assert page.text == "héy!"


# --- cookies (decision RV9) ---

def test_a_cookie_isnt_sent_to_the_next_name():
    seen = []
    ask(head("Set-Cookie: a=1; Domain=.example.com", "Content-Length: 0"), names=(WWW, "api.example.com", WWW), seen=seen)
    assert len(seen) == 3 and not any("cookie:" in request.lower() for request in seen)


def test_a_chain_keeps_cookies_for_the_name_that_set_them():
    chain = Chain()
    chain.keep("https://www.example.com/", ["a=1; Domain=.example.com", "b=2; Path=/admin", "c=3"])
    assert chain.has("https://www.example.com/x") and not chain.has("https://sso.example.com/") and not Chain().has("https://www.example.com/")
    request = httpx.Request("GET", "https://www.example.com/")
    chain.send(request)
    assert sorted(request.headers["cookie"].split("; ")) == ["a=1", "c=3"]


def test_redirects_that_are_followed_here_take_their_cookies_along():
    seen = []

    def web(request):
        seen.append(request.headers.get("cookie"))
        return httpx.Response(302, headers={"Location": "/", "Set-Cookie": "a=1"}) if len(seen) == 1 else httpx.Response(200, text="in")

    async def go():
        async with HttpClient(gate(), 1, stand_in=httpx.MockTransport(web)) as client:
            return await client.get("https://www.example.com/", redirects=3), await client.get("https://www.example.com/")
    assert asyncio.run(go())[0].text == "in" and seen == [None, "a=1", None]


def test_a_cookie_that_no_header_can_hold_is_left_out():
    # "city=Orléans", set by a perfectly ordinary site, ended a run with its next request
    chain = Chain()
    chain.keep("https://www.example.com/", ["city=Orl\u00e9ans"])
    request = httpx.Request("GET", "https://www.example.com/")
    chain.send(request)
    assert "cookie" not in request.headers


# --- names with xn-- : a scope holds them as they go over the wire ---

@pytest.mark.parametrize("name", ["xn--bcher-kva.example.com", "xn--ls8h.example.com", "xn--a.example.com"])
def test_an_international_name_is_asked_or_refused_like_any_other(name):
    page = ask(head("Content-Length: 2"), b"hi", names=(name,))
    assert (page.status, page.refused) == (200, False)
    seen = []
    page = ask(head("Content-Length: 2"), b"hi", names=(name,), one=gate(scope_exclude=[name]), seen=seen)
    assert page.refused and seen == [] and f"{name} isn't in scope" in page.error


def test_a_redirect_to_an_excluded_international_name_isnt_followed():
    one = gate(scope_exclude=["xn--bcher-kva.example.com"])
    client = HttpClient(one, 1)
    assert client.onward("https://www.example.com/", "https://xn--bcher-kva.example.com/") is None
    assert client.onward("https://www.example.com/", "https://b\u00fccher.example.com/") is None
    assert HttpClient(gate(scope=["www.example.com", "xn--bcher-kva.example.com"]), 1).onward("https://www.example.com/", "https://b\u00fccher.example.com/") is not None


@pytest.mark.parametrize("url", ["https://www.example.com/" + "x" * 70_000, "https://www.example.com/\ud800"])
def test_an_address_that_isnt_one_is_a_page_that_failed(url):
    async def go():
        async with HttpClient(gate(), 1) as client:
            return await client.get(url)
    page = asyncio.run(go())
    assert page.status is None and page.error and not page.refused


# --- many at once ---

def test_more_than_a_hundred_connections_when_that_is_the_setting():
    # httpx's own maximum is 100; the rest waited for a free one, and counted as sent and silent
    async def go():
        arrived, all_there = [], asyncio.Event()

        async def handle(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            arrived.append(1)
            if len(arrived) == 130:
                all_there.set()
            await all_there.wait()
            writer.write(head("Content-Length: 0", "Connection: close"))
            await writer.drain()
            writer.close()
        server = await asyncio.start_server(handle, "127.0.0.1", 0, backlog=200)
        async with HttpClient(gate(), 5, 130, as_browser=AS_BROWSER[0]) as client:
            pages = await asyncio.gather(*(client.get(f"http://n{n}.example.com:{server.sockets[0].getsockname()[1]}/") for n in range(130)))
        server.close()
        return pages
    assert {page.status for page in asyncio.run(go())} == {200}


# --- looking names up ---

def test_a_name_is_looked_up_once_for_several_requests(names):
    ask(head("Content-Length: 0"), names=(WWW, WWW, "api.example.com"))
    assert names == [WWW, "api.example.com"]


def test_an_address_is_looked_up_again_after_a_while(names, monkeypatch):
    monkeypatch.setattr(BifrostHTTP, "FOUND_FOR", -1)
    ask(head("Content-Length: 0"), names=(WWW, WWW))
    assert len(names) > 2


def test_a_name_without_an_address_is_no_request(monkeypatch):
    async def nothing(host, port):
        raise OSError("it has no address")
    monkeypatch.setattr(BifrostConnection, "addresses_of", nothing)
    one = gate()
    page = ask(names=(WWW,), one=one)
    assert page.error == "it has no address" and one.record.requests == 0


# --- half a list is no list ---

@pytest.mark.parametrize("cut", [True, False])
def test_a_download_that_didnt_come_whole_is_a_failure(monkeypatch, cut):
    monkeypatch.setattr(BifrostHTTP, "MOST_LIST", 10)
    web = httpx.MockTransport(lambda request: httpx.Response(200, content=b"x" * (11 if cut else 10)))
    if not cut:
        assert download("https://public-dns.info/list", stand_in=web) == b"x" * 10
        return
    with pytest.raises(DownloadFailed, match="didn't come whole: it is larger"):
        download("https://public-dns.info/list", stand_in=web)
    assert len(download("https://public-dns.info/list", stand_in=web, most=11)) == 11         # a file that is known to be larger


def test_half_a_list_of_registries_is_none(monkeypatch):
    monkeypatch.setattr(BifrostHTTP, "MOST_LIST", 15)

    async def go():
        async with HttpClient(gate(), 1, stand_in=httpx.MockTransport(lambda request: httpx.Response(200, content=b'{"services":[]}' + b" "))) as client:
            return await client.registries()
    assert asyncio.run(go()) is None


def test_the_host_header_is_the_name_unless_one_was_asked_for():
    seen = []
    ask(head("Content-Length: 0"), seen=seen)
    ask(head("Content-Length: 0"), seen=seen, headers={"host": "shop.example.com"})
    hosts = [[line for line in request.lower().splitlines() if line.startswith("host:")] for request in seen]
    assert [len(one) for one in hosts] == [1, 1] and hosts[0][0].startswith("host: www.example.com:") and hosts[1] == ["host: shop.example.com"]
