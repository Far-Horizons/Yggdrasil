import asyncio
import gzip
import json
import re
import shutil
import socket
import ssl
import subprocess
import time
import httpx
import pytest
from Bifrost import BifrostConnection, BifrostCurl, BifrostHTTP
from Bifrost.BifrostGate import IN_SCOPE, OWN_CHECK, SERVICE, Gate, PagePart, ThirdParty, Visit
from Bifrost.BifrostChrome import USER_AGENT as CHROME
from Bifrost.BifrostConnection import certificate_problem, first_connection
from Bifrost.BifrostDownload import DownloadFailed, download
from Bifrost.BifrostHTTP import as_sent, MAX_BODY, MOST_LIST, REGISTRIES_URL, USER_AGENT, HttpClient, merged
from Bifrost.BifrostRecord import Record
from Bifrost.BifrostServices import EMPTY_PAGE
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallTarget import DNS, HTTP
from Modgud.ModgudConfig import ModgudConfig
from common.path_scope import PathScope

# Nothing here leaves this machine: most tests hand the client an httpx.MockTransport, the last part uses servers on
# 127.0.0.1 with stand-ins for the name lookup. conftest.py refuses anything else.


def gate(warnings=None, **fields):
    return Gate(Rules(**({"scope": ["*.example.com"]} | fields)), warn=(warnings if warnings is not None else []).append)


class Web:
    # url -> a response, or a function that makes one; anything else is a 404. asked: every request, in order
    def __init__(self, pages=None):
        self.pages, self.asked = pages or {}, []

    def __call__(self, request):
        self.asked.append(request)
        answer = self.pages.get(str(request.url), httpx.Response(404))
        return answer(request) if callable(answer) else answer

    @property
    def urls(self):
        return [str(request.url) for request in self.asked]


def get(url, web, one=None, rate=None, as_browser=True, **how):
    async def go():
        client = HttpClient(one or gate(), timeout=1, rate=rate, stand_in=httpx.MockTransport(web), as_browser=as_browser)
        async with client:
            return await client.get(url, **how), client
    return asyncio.run(go())


def onward(url, status=302):
    return httpx.Response(status, headers={"Location": url})


# --- may it leave? ---

def test_a_page_in_scope():
    web = Web({"https://www.example.com/": httpx.Response(200, text="hello")})
    page, client = get("https://www.example.com/", web)
    assert (page.url, page.status, page.text, page.error, page.refused, client.requests) == ("https://www.example.com/", 200, "hello", None, False, 1)


@pytest.mark.parametrize("url", ["https://www.example.org/", "https://www.example.com@www.example.org/", "http://192.0.2.1/", "https://www.example.com.example.org/"])
def test_a_page_out_of_scope_is_never_asked_for(url):
    warnings, web = [], Web()
    page, client = get(url, web, gate(warnings))
    assert page.refused and page.error.startswith("not sent: ") and page.status is None
    assert (web.asked, client.requests, len(warnings)) == ([], 0, 1)


def test_a_host_header_is_a_request_to_that_site():
    web = Web()
    assert get("https://www.example.com/", web, headers={"host": "www.example.org"})[0].refused and web.asked == []
    assert not get("https://www.example.com/", web, headers={"Host": "shop.example.com:8080"})[0].refused
    # one from the settings is no different
    assert get("https://www.example.com/", Web(), gate(headers=["Host: www.example.org"]))[0].refused


def test_somebody_elses_name_gets_no_http_whatever_led_there():
    web = Web()
    assert get("https://x.provider.org/", web, reason=ThirdParty("cdn.example.com"))[0].refused and web.asked == []


def test_testing_for_bugs_needs_its_own_permission():
    held = gate(target="acme", allowed=frozenset({HTTP}))
    assert not get("https://www.example.com/", Web(), held)[0].refused
    assert "active_testing" in get("https://www.example.com/", Web(), held, testing=True)[0].error


def test_only_web_addresses():
    with pytest.raises(ValueError, match="isn't an http"):
        get("ftp://www.example.com/", Web())


# --- redirects: every hop is a request of its own ---

def test_a_redirect_is_recorded_and_not_followed_unless_asked():
    web = Web({"https://www.example.com/": onward("https://shop.example.com/")})
    page, _ = get("https://www.example.com/", web)
    assert (page.status, page.redirect, web.urls) == (302, "https://shop.example.com/", ["https://www.example.com/"])


def test_a_redirect_is_followed_when_asked_also_a_relative_one():
    web = Web({"https://www.example.com/a/b": onward("c"), "https://www.example.com/a/c": httpx.Response(200, text="there")})
    page, client = get("https://www.example.com/a/b", web, redirects=1)
    assert (page.url, page.text, page.redirect, client.requests) == ("https://www.example.com/a/c", "there", None, 2)


@pytest.mark.parametrize("elsewhere", ["https://www.example.org/", "//www.example.org/", "http://192.168.1.1/admin", "ftp://www.example.com/", "https://[bad/"])
def test_a_redirect_that_may_not_leave_isnt_followed_and_isnt_a_mistake(elsewhere):
    # in scope, and it sends us somewhere we may not go: its page is what there is, without a warning about the module
    warnings, web = [], Web({"https://www.example.com/": onward(elsewhere)})
    one = gate(warnings)
    page, _ = get("https://www.example.com/", web, one, redirects=5)
    assert (page.status, page.redirect, page.refused) == (302, elsewhere, False)
    assert (len(web.asked), warnings, one.refused) == (1, [], 0)


@pytest.mark.parametrize("elsewhere", ["http://www.example.com:bad/", "http://xn--\u00df.example.com/", "http://www.example.com:99999999/"])
def test_a_redirect_to_an_address_that_isnt_one_is_a_failed_page(names, elsewhere):
    # a server can send anything: it never ends the run
    names["www.example.com"] = ["127.0.0.1"]
    one = HttpClient(gate(), timeout=1, stand_in=httpx.MockTransport(Web({"https://www.example.com/": httpx.Response(302, headers=[(b"Location", elsewhere.encode())])})))
    real = HttpClient(gate(), timeout=1)

    async def go():
        async with one, real:
            page = await one.get("https://www.example.com/")
            return page if page.redirect is None else await real.get(page.redirect)
    page = asyncio.run(go())
    assert page.status is None and page.error and not page.refused


def test_the_way_back_into_scope_is_checked_again_too():
    # www -> shop -> out: the second hop is followed, the third isn't
    web = Web({"https://www.example.com/": onward("https://shop.example.com/"), "https://shop.example.com/": onward("https://www.example.org/")})
    page, _ = get("https://www.example.com/", web, redirects=5)
    assert page.url == "https://shop.example.com/" and web.urls == ["https://www.example.com/", "https://shop.example.com/"]


def test_a_circle_of_redirects_ends():
    web = Web({"https://www.example.com/": onward("https://www.example.com/")})
    page, client = get("https://www.example.com/", web, redirects=3)
    assert page.status == 302 and client.requests == 4


def test_a_service_may_only_send_us_on_to_a_service_over_https():
    for elsewhere in ("https://www.example.com/", "http://public-dns.info/list", "https://evil.example.org/"):
        web = Web({"https://public-dns.info/list": onward(elsewhere)})
        assert get("https://public-dns.info/list", web, redirects=5, reason=SERVICE)[0].status == 302 and len(web.asked) == 1
    web = Web({"https://public-dns.info/list": onward("https://raw.githubusercontent.com/list")})
    assert get("https://public-dns.info/list", web, redirects=5, reason=SERVICE)[0].status == 404 and len(web.asked) == 2


# --- a server that asked to be left alone (Gna's decision RQ15) ---

def test_a_server_that_asked_for_rest_isnt_asked_by_the_next_module(tmp_path):
    warnings, web = [], Web({"https://www.example.com/": httpx.Response(429, headers={"Retry-After": "300"})})
    assert get("https://www.example.com/", web, gate(folder=tmp_path))[0].status == 429
    second = Gate(Rules(["*.example.com"], folder=tmp_path), warnings.append, Record(tmp_path / "2.jsonl"))
    page, client = get("https://www.example.com/other", web, second)
    assert len(web.asked) == 1 and (page.status, page.refused, client.requests) == (None, True, 0) and re.fullmatch(r"not sent: its server asked to be left alone, for (300|299) more seconds", page.error)
    # it is no mistake of the module, and nothing was sent, so there is nothing to record
    assert warnings == [] and second.refused == 0 and not (tmp_path / "2.jsonl").exists()
    assert get("https://api.example.com/", web, second)[0].status == 404
    second.knowledge._rest.clock = lambda: time.time() + 301
    assert get("https://www.example.com/other", web, second)[0].status == 404


@pytest.mark.parametrize("answer", [httpx.Response(429), httpx.Response(429, headers={"Retry-After": "0"}), httpx.Response(503, headers={"Retry-After": "300"})])
def test_only_a_429_that_says_how_long_is_shared(tmp_path, answer):
    web = Web({"https://www.example.com/": answer})
    get("https://www.example.com/", web, gate(folder=tmp_path))
    assert get("https://www.example.com/other", web, gate(folder=tmp_path))[0].status == 404


def test_a_server_gets_no_more_rest_than_modguds_setting(tmp_path):
    web, careful = Web({"https://www.example.com/": httpx.Response(429, headers={"Retry-After": "99999999"})}), ModgudConfig(max_rest_hours=0.5)
    one = Gate(Rules(["*.example.com"], folder=tmp_path), careful=careful)
    get("https://www.example.com/", web, one)
    assert 1790 < one.knowledge.rest_left(["www.example.com"]) <= 1800


def test_what_a_server_refuses_is_learned_and_said_once(tmp_path):
    web, warnings = Web({"https://www.example.com/9": httpx.Response(429, headers={"Retry-After": "300"})}), []
    one = gate(warnings, folder=tmp_path, target="acme")
    for number in range(10):
        get(f"https://www.example.com/{number}", web, one)
    assert one.knowledge.pace(["www.example.com"]) == ("www.example.com", pytest.approx(0.8 * 10 / 60))
    assert warnings == ["www.example.com: its server says we ask too much. From now on it gets at most 8.0 requests per minute from us (modgud show acme)"]
    page, _ = get("https://www.example.com/10", web, gate(folder=tmp_path))
    assert page.refused and 295 < page.rest <= 300 and len(web.asked) == 10


def test_without_a_target_it_is_learned_for_this_run():
    web, warnings = Web({"https://www.example.com/9": httpx.Response(429)}), []
    one = gate(warnings)
    for number in range(10):
        get(f"https://www.example.com/{number}", web, one)
    assert one.knowledge.pace(["www.example.com"])[1] == pytest.approx(0.8 * 10 / 60) and warnings[0].endswith("requests per minute from us")


def test_what_doesnt_leave_isnt_counted(tmp_path):
    one, web = gate(folder=tmp_path), Web()
    get("https://www.example.com/", web, one)
    get("https://www.example.org/", web, one)
    get("https://public-dns.info/list", web, one, reason=SERVICE)
    assert sorted(path.name for path in (tmp_path / "limits" / "asked").iterdir()) == ["www.example.com"]


def test_a_service_and_our_own_checks_keep_to_themselves(tmp_path):
    web, one = Web({"https://public-dns.info/list": httpx.Response(429, headers={"Retry-After": "300"})}), gate(folder=tmp_path)
    for _ in range(2):
        assert get("https://public-dns.info/list", web, one, reason=SERVICE)[0].status == 429
    one.knowledge.refused(["public-dns.info"], 0, 300)
    assert get("https://public-dns.info/list", web, one, reason=SERVICE)[0].status == 429


def test_a_pause_is_about_the_address_whatever_the_name(tmp_path, monkeypatch):
    where = {"www.example.com": ["192.0.2.1", "192.0.2.2"], "api.example.com": ["192.0.2.2"], "shop.example.com": ["192.0.2.3"]}
    one = gate(folder=tmp_path)

    async def go():
        client = HttpClient(one, timeout=1, stand_in=httpx.MockTransport(web))
        client._found = {name: (time.monotonic(), addresses) for name, addresses in where.items()}
        async with client:
            return [(await client.get(f"https://{name}/")).status for name in where]
    web = Web({"https://www.example.com/": httpx.Response(429, headers={"Retry-After": "300"})})
    assert asyncio.run(go()) == [429, None, 404]


# --- headers ---

def test_the_targets_headers_go_to_the_target_and_nowhere_else():
    held, web = gate(headers=["X-Bug-Bounty: me"]), Web({"https://www.example.com/": onward("/next")})
    get("https://www.example.com/", web, held, redirects=1)
    assert [request.headers["x-bug-bounty"] for request in web.asked] == ["me", "me"]
    web = Web()
    get("https://public-dns.info/list", web, held, reason=SERVICE)
    assert "x-bug-bounty" not in web.asked[0].headers and web.asked[0].headers["user-agent"] == USER_AGENT


def test_one_user_agent_goes_out_however_it_is_written():
    assert merged({"user-agent": "theirs", "X-A": "1"}, {"User-Agent": "this one", "x-a": "2"}) == {"User-Agent": "this one", "x-a": "2"}
    for as_browser in (True, False):
        web = Web()
        get("https://www.example.com/", web, gate(headers=["user-agent: research"]), as_browser=as_browser)
        assert web.asked[0].headers.get_list("user-agent") == ["research"]


@pytest.mark.parametrize("as_browser, agent", [(True, CHROME), (False, USER_AGENT)])
def test_to_a_target_we_are_chrome_and_to_a_service_and_in_our_own_checks_ourselves(as_browser, agent):
    web = Web()
    get("https://www.example.com/", web, as_browser=as_browser)
    get("https://public-dns.info/list", web, reason=SERVICE, as_browser=as_browser)
    get(EMPTY_PAGE, web, reason=OWN_CHECK, as_browser=as_browser)
    assert [request.headers["user-agent"] for request in web.asked] == [agent, USER_AGENT, USER_AGENT]
    assert ["sec-ch-ua" in request.headers for request in web.asked] == [as_browser, False, False]
    assert [request.headers.get("sec-fetch-dest") for request in web.asked] == ["document" if as_browser else None, None, None]


def test_an_icon_isnt_asked_for_as_a_page():
    web = Web()
    get("https://www.example.com/i.png", web, icon_of="https://www.example.com/")
    get("https://www.example.com/i.png", web, icon_of="https://www.example.com/", as_browser=False)
    assert [(request.headers.get("sec-fetch-dest"), request.headers.get("referer"), "upgrade-insecure-requests" in request.headers) for request in web.asked] == [("image", "https://www.example.com/", False), (None, None, False)]


@pytest.mark.parametrize("url", ["https://www.example.com/a", "http://www.example.com/a"])
@pytest.mark.parametrize("how", [{}, {"headers": {"X-Own": "1", "accept": "image/png"}}, {"icon_of": "https://www.example.com/"}])
@pytest.mark.parametrize("as_browser", [True, False])
def test_what_would_be_sent_is_what_is_sent(url, how, as_browser):
    # Gna finds an earlier answer back by it
    async def go(web):
        async with HttpClient(gate(headers=["X-Bug-Bounty: me"]), timeout=1, stand_in=httpx.MockTransport(web), as_browser=as_browser) as client:
            told = client.would_send(url, **how)
            assert web.asked == []
            await client.get(url, **how)
            part = client.would_send(url, headers={"Referer": "x"}, part=True)
            await client.part(url, "GET", IN_SCOPE, {"Referer": "x"}, 100)
            return told, part
    web = Web()
    for told, request in zip(asyncio.run(go(web)), web.asked, strict=True):
        added = {"host": "www.example.com", "connection": request.headers.get("connection"), "accept-encoding": request.headers["accept-encoding"], "accept": request.headers["accept"]}      # httpx's own
        assert dict(request.headers) == added | {name.lower(): value for name, value in told.items()}


@pytest.mark.parametrize("url, sent", [
    ("https://WWW.example.com:443#top", "https://www.example.com/"), ("http://www.example.com:443/", "http://www.example.com:443/"), ("https://a.example.com/%63ontact?b=1&a=é#x", "https://a.example.com/%63ontact?b=1&a=%C3%A9"),
    ("https://bücher.example.com/A", "https://xn--bcher-kva.example.com/A"),
])
def test_an_address_as_it_is_sent(url, sent):
    assert as_sent(url) == sent


def test_what_isnt_an_address_cant_be_sent():
    with pytest.raises(ValueError):
        as_sent("https://www.example.com:port/")


def test_what_a_module_says_itself_wins():
    web = Web()
    get("https://www.example.com/", web, headers={"accept": "image/png", "Sec-Fetch-Dest": "image"})
    assert (web.asked[0].headers.get_list("accept"), web.asked[0].headers["sec-fetch-dest"]) == (["image/png"], "image")


# --- waiting ---

class CountingLimit:
    def __init__(self, order, name):
        self.order, self.name = order, name

    def next_free(self, now):
        return now

    def claim(self, start):
        self.order.append(self.name)

    async def wait(self):       # DNS lookups wait for their limit alone
        self.order.append(self.name)


def test_every_request_waits_for_the_programs_limit_and_the_modules_rate():
    # hops and the second try after a wrong certificate too: a program counts them all
    order, tries = [], []

    def first_wrong(request):
        tries.append(request)
        if len(tries) == 1:
            raise httpx.ConnectError("refused") from ssl.SSLCertVerificationError("for another name")
        return onward("/next")
    one = gate()
    one.limits = {HTTP: CountingLimit(order, "limit")}
    web = Web({"https://www.example.com/": first_wrong})

    async def go():
        async with HttpClient(one, timeout=1, rate=1000, stand_in=httpx.MockTransport(web)) as client:
            client._pace = CountingLimit(order, "rate")
            await client.get("https://www.example.com/", redirects=1, any_certificate=True)
            return client.requests
    assert asyncio.run(go()) == 3 and order == ["limit", "rate"] * 3


def test_a_service_doesnt_use_up_the_programs_limit():
    order, one = [], gate()
    one.limits = {HTTP: CountingLimit(order, "limit")}
    get("https://public-dns.info/list", Web(), one, reason=SERVICE)
    assert order == []


def test_no_more_than_concurrency_at_once():
    now, most = [], []

    async def slow(request):
        now.append(request)
        most.append(len(now))
        await asyncio.sleep(0.01)
        now.remove(request)
        return httpx.Response(200)

    async def go():
        async with HttpClient(gate(), timeout=1, concurrency=2, stand_in=httpx.MockTransport(slow)) as client:
            await asyncio.gather(*(client.get(f"https://n{n}.example.com/") for n in range(6)))
    asyncio.run(go())
    assert max(most) == 2


# --- what comes back ---

def test_no_more_than_asked_for_is_read():
    pulled = []

    async def chunks():
        for n in range(1000):
            pulled.append(n)
            yield b"x" * 1024
    page, _ = get("https://www.example.com/", Web({"https://www.example.com/": httpx.Response(200, content=chunks())}), most=5000)
    assert len(page.body) == 5000 and len(pulled) <= 6
    assert len(get("https://www.example.com/", Web({"https://www.example.com/": httpx.Response(200, content=b"x" * (MAX_BODY + 9))}))[0].body) == MAX_BODY


def raises(error):
    def answer(request):
        raise error
    return answer


@pytest.mark.parametrize("error, text", [(httpx.ReadTimeout("slow"), "timeout"), (httpx.ConnectError("refused"), "ConnectError: refused"), (httpx.ConnectError("x" * 500), "ConnectError: " + "x" * 186)])
def test_no_answer_is_a_page_with_an_error(error, text):
    page, client = get("https://www.example.com/", Web({"https://www.example.com/": raises(error)}))
    assert (page.status, page.error, page.tls_error, page.refused, client.requests) == (None, text, None, False, 1)


def wrong_certificate(request):
    raise httpx.ConnectError("refused") from ssl.SSLCertVerificationError("for another name")


def test_a_wrong_certificate_is_only_accepted_when_asked_and_never_from_a_service():
    web = Web({"https://www.example.com/": wrong_certificate, "https://public-dns.info/list": wrong_certificate})
    page, client = get("https://www.example.com/", web)
    assert page.status is None and "for another name" in page.tls_error and client.requests == 1
    assert get("https://www.example.com/", web, any_certificate=True)[1].requests == 2
    assert get("https://public-dns.info/list", web, reason=SERVICE, any_certificate=True)[1].requests == 1


def test_a_certificate_problem_is_found_behind_other_errors_and_nothing_else_is_one():
    assert certificate_problem(httpx.ConnectError("refused")) is None
    wrapped = httpx.ConnectError("tls")
    wrapped.__cause__ = ssl.SSLCertVerificationError("certificate verify failed")
    assert certificate_problem(wrapped)
    circle = httpx.ConnectError("a")
    circle.__cause__ = httpx.ConnectError("b")
    circle.__cause__.__cause__ = circle
    assert certificate_problem(circle) is None


# --- the registries ---

def listed(services):
    return Web({REGISTRIES_URL: httpx.Response(200, text=services if isinstance(services, str) else json.dumps({"services": services}))})


def registries(web):
    async def go():
        one = gate()
        async with HttpClient(one, timeout=1, stand_in=httpx.MockTransport(web)) as client:
            return await client.registries(), one.services.registries
    return asyncio.run(go())


def test_ianas_list_says_which_hosts_are_registries():
    found, hosts = registries(listed([[["com"], ["https://rdap.one.example/v1/", "http://rdap.one.example/"]], [["uk"], ["https://rdap.two.example/"]]]))
    assert hosts == {"rdap.one.example", "rdap.two.example"} and len(found["services"]) == 2


@pytest.mark.parametrize("web", [Web(), listed("<html>"), listed("[]"), listed('{"services": 5}'), listed('{"services": [["com"]]}')])
def test_without_a_usable_list_there_are_no_registries(web):
    assert registries(web) == (None, set())


# --- downloads ---

def test_a_download_is_the_whole_file():
    whole = b"x" * (MAX_BODY * 3)
    web = Web({"https://public-dns.info/a": onward("https://public-dns.info/b"), "https://public-dns.info/b": httpx.Response(200, content=whole)})
    assert download("https://public-dns.info/a", stand_in=httpx.MockTransport(web)) == whole
    assert MOST_LIST > 5_000_000        # the lists are up to a few megabytes


@pytest.mark.parametrize("url, answer, message", [
    ("https://public-dns.info/a", httpx.Response(500), "answered 500"),
    ("https://public-dns.info/a", onward("https://login.hotel.example/"), "answered 302, which sends us on to https://login.hotel.example/"),
    ("https://public-dns.info/a", raises(httpx.ConnectError("no route")), "ConnectError: no route"),
    ("https://www.example.com/list", httpx.Response(200), "isn't one of the listed services"),
    ("http://public-dns.info/a", httpx.Response(200), "only asked over https"),
])
def test_a_download_that_fails_says_why(url, answer, message, capsys):
    with pytest.raises(OSError, match=message) as error:
        download(url, stand_in=httpx.MockTransport(Web({url: answer})))
    assert isinstance(error.value, DownloadFailed)


# --- real connections, to this machine ---

AS_BROWSER = {0: True}         # which of the two ways to connect a test uses; set by the fixture


@pytest.fixture(params=[True, False], ids=["as Chrome", "as ourselves"])
def names(request, monkeypatch):
    monkeypatch.setitem(AS_BROWSER, 0, request.param)
    # names -> addresses, for the client's name lookup. 127.x counts as public here; everything else is judged as always
    known, asked = {}, []

    async def addresses_of(host, port):
        asked.append(host)
        if host not in known:
            raise socket.gaierror(-2, "Name or service not known")
        return known[host]
    real = BifrostConnection.is_public
    monkeypatch.setattr(BifrostConnection, "addresses_of", addresses_of)
    monkeypatch.setattr(BifrostConnection, "is_public", lambda address: address.startswith("127.") or real(address))
    known["asked"] = asked
    return known


async def serve(body="hello", tls=None, seen=None, host="127.0.0.1"):
    async def handle(reader, writer):
        try:
            request = await reader.readuntil(b"\r\n\r\n")
        except asyncio.IncompleteReadError:
            return writer.close()
        if seen is not None:
            seen.append(request.decode())
        writer.write(f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n{body}".encode())
        await writer.drain()
        writer.close()
    server = await asyncio.start_server(handle, host, 0, ssl=tls)
    return server, server.sockets[0].getsockname()[1]


def ask_server(name="www.example.com", scheme="http", one=None, timeout=2, **server):
    async def go():
        running, port = await serve(**server)
        try:
            async with HttpClient(one or gate(), timeout=timeout, as_browser=AS_BROWSER[0]) as client:
                return await client.get(f"{scheme}://{name}:{port}/", any_certificate=True), client.requests
        finally:
            running.close()
            await running.wait_closed()
    return asyncio.run(go())


def test_the_request_goes_to_the_address_with_the_name_as_host(names):
    names["www.example.com"], seen = ["127.0.0.1"], []
    page, requests = ask_server(seen=seen)
    assert (page.status, page.text, page.address, requests) == (200, "hello", "127.0.0.1", 1)
    assert "host: www.example.com:" in seen[0].lower() and f"user-agent: {(CHROME if AS_BROWSER[0] else USER_AGENT).lower()}" in seen[0].lower()


@pytest.mark.parametrize("addresses", [["10.0.0.5"], ["192.168.1.1", "fd00::1"], ["::1"], ["::ffff:10.0.0.5"]])
def test_a_name_that_points_into_a_private_network_is_never_connected_to(names, addresses, monkeypatch):
    async def connect(self, host, *args, **kwargs):
        raise AssertionError(f"connected to {host}")
    import httpcore._backends.auto
    monkeypatch.setattr(httpcore._backends.auto.AutoBackend, "connect_tcp", connect)
    monkeypatch.setattr(BifrostCurl, "open_socket", lambda address, port: pytest.fail(f"connected to {address}"))
    names["www.example.com"], warnings = addresses, []
    one = gate(warnings)
    page, requests = ask_server(one=one)
    assert page.refused and requests == 0 and (one.record.requests, one.record.refusals, one.refused) == (0, 1, 1)
    assert page.error == f"not sent: www.example.com points at an address that isn't on the internet ({', '.join(addresses)})"
    assert len(warnings) == 1 and "worth a look by hand" in warnings[0]


def test_with_public_and_private_addresses_only_the_public_ones_are_used(names):
    names["www.example.com"] = ["10.0.0.5", "127.0.0.1"]
    assert ask_server()[0].text == "hello"


def test_a_name_that_doesnt_exist_is_an_error_not_a_refusal(names):
    page, _ = ask_server()
    assert not page.refused and page.error == "[Errno -2] Name or service not known"


def test_a_lookup_that_takes_forever_is_a_timeout(names, monkeypatch):
    async def forever(host, port):
        await asyncio.sleep(30)
    monkeypatch.setattr(BifrostConnection, "addresses_of", forever)
    started = time.monotonic()
    assert ask_server(timeout=0.2)[0].error == "timeout" and time.monotonic() - started < 2


def test_looking_the_name_up_counts_as_dns(names):
    order, one = [], gate()
    names["www.example.com"] = ["127.0.0.1"]
    one.limits = {HTTP: CountingLimit(order, "http"), DNS: CountingLimit(order, "dns")}
    ask_server(one=one)
    # before the turn for HTTP: behind a slow resolver the turns would pile up, and all go at once later
    assert order == ["dns", "http"] and one.record.counts == {("example.com", "in scope"): 1}


def test_a_services_lookup_doesnt_count(names):
    order, one = [], gate()
    one.limits = {DNS: CountingLimit(order, "dns")}

    async def go():
        async with HttpClient(one, timeout=1) as client:
            return await client.get("https://public-dns.info/list", reason=SERVICE)
    assert "Name or service not known" in asyncio.run(go()).error and names["asked"] == ["public-dns.info"] and order == []
    assert one.record.counts == {("public-dns.info", "listed service"): 1}


def test_a_client_with_resolvers_asks_those_and_not_this_machines_dns_server(names, monkeypatch):
    asked = []

    async def addresses(gate, name, resolvers, timeout, reason):
        asked.append((gate is one, name, resolvers, timeout, reason))
        return ["127.0.0.1"]
    monkeypatch.setattr(BifrostHTTP, "addresses", addresses)
    one = gate()

    async def go():
        running, port = await serve()
        async with HttpClient(one, timeout=2, resolvers=["192.0.2.53"], dns_timeout=0.7, as_browser=AS_BROWSER[0]) as client:
            page = await client.get(f"http://www.example.com:{port}/")
            await client.get("https://public-dns.info/list", reason=SERVICE)       # nothing listens there: only the question counts
            running.close()
            return page
    assert asyncio.run(go()).text == "hello" and names["asked"] == []
    assert asked == [(True, "www.example.com", ["192.0.2.53"], 0.7, "in scope"), (True, "public-dns.info", ["192.0.2.53"], 0.7, "listed service")]


def test_an_address_isnt_looked_up(names):
    one = gate(scope=["127.0.0.1"])
    assert ask_server(name="127.0.0.1", one=one)[0].text == "hello" and names["asked"] == [] and one.record.lookups == 0


def test_waiting_for_the_dns_limit_isnt_a_timeout(names):
    class SlowLimit:
        async def wait(self):
            await asyncio.sleep(0.4)
    names["www.example.com"], one = ["127.0.0.1"], gate()
    one.limits = {DNS: SlowLimit()}
    assert ask_server(one=one, timeout=0.2)[0].text == "hello"


def test_a_proxy_from_the_environment_isnt_used(names, monkeypatch):
    # it would open its own connections, around the check of the address
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    names["www.example.com"] = ["127.0.0.1"]
    assert ask_server()[0].text == "hello"


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    if shutil.which("openssl") is None:
        pytest.skip("needs openssl to make a test certificate")
    folder = tmp_path_factory.mktemp("certificate")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(folder / "key.pem"), "-out", str(folder / "cert.pem"), "-days", "1",
                    "-subj", "/CN=someone-else.invalid"], check=True, capture_output=True)
    return folder


def test_a_certificate_for_another_name_is_recorded_and_the_page_still_read(names, certificate):
    # like a service's own certificate on a name nobody claimed. The server hears the name we asked for (SNI), not an address
    names["www.example.com"], heard = ["127.0.0.1"], []
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(certificate / "cert.pem", certificate / "key.pem")
    context.sni_callback = lambda connection, name, original: heard.append(name)
    page, requests = ask_server(scheme="https", body="There isn't a site here", tls=context)
    assert page.tls_error and page.status == 200 and page.text == "There isn't a site here" and page.error is None
    assert requests == 2 and heard == ["www.example.com"] * 2       # once checking the certificate, once without
    # what it showed is passed on as it is (Muninn's decision HP14)
    assert page.certificate == ssl.PEM_cert_to_DER_cert((certificate / "cert.pem").read_text()) and page.tls_version == "TLSv1.3"


def test_over_http_there_is_no_certificate(names):
    names["www.example.com"] = ["127.0.0.1"]
    page, _ = ask_server()
    assert (page.status, page.certificate, page.tls_version) == (200, None, None)


def test_cookies_are_kept_apart_from_each_other_and_from_the_headers():
    answer = httpx.Response(200, headers=[("Set-Cookie", "a=1; Expires=Fri, 25 Dec 2026 10:00:00 GMT"), ("Server", "x"), ("Set-Cookie", "b=2")])
    page, _ = get("https://www.example.com/", Web({"https://www.example.com/": answer}))
    assert page.cookies == ["a=1; Expires=Fri, 25 Dec 2026 10:00:00 GMT", "b=2"] and page.headers["server"] == "x" and "set-cookie" not in page.headers


# --- who we say we are, in the record (Muninn's decision HP7) ---

@pytest.mark.parametrize("own, extra, said", [([], {}, CHROME), ([], {"User-Agent": "a browser"}, "a browser"), (["user-agent: research"], {}, "research"), ([], {"User-Agent": USER_AGENT}, None), (["user-agent: research"], {"User-Agent": "a browser"}, "a browser")])
def test_the_record_says_who_we_said_we_were_unless_it_was_ourselves(tmp_path, own, extra, said):
    one = Gate(Rules(scope=["*.example.com"], headers=own), record=Record(tmp_path / "run.traffic.jsonl"))
    get("https://www.example.com/", Web(), one, headers=extra)
    assert json.loads((tmp_path / "run.traffic.jsonl").read_text().splitlines()[1]).get("user_agent") == said


# --- the page Yggdrasil's own check asks for ---

def test_the_own_checks_page_doesnt_carry_the_targets_headers_and_starts_no_record(tmp_path, names):
    one, web = Gate(Rules(scope=["*.example.com"], headers=["X-Bug-Bounty: me"]), record=Record(tmp_path / "run.traffic.jsonl")), Web({EMPTY_PAGE: httpx.Response(204)})
    page, _ = get(EMPTY_PAGE, web, one, reason=OWN_CHECK)
    assert page.status == 204 and "x-bug-bounty" not in web.asked[0].headers and list(tmp_path.iterdir()) == []
    get("https://www.example.com/", web, one)
    lines = [json.loads(line) for line in (tmp_path / "run.traffic.jsonl").read_text().splitlines()]
    assert [(line["url"], line["reason"], line.get("own_check")) for line in lines[1:]] == [(EMPTY_PAGE, "own check", None), ("https://www.example.com/", "in scope", None)]


@pytest.mark.parametrize("url", ["https://www.example.com/", "http://www.google.com/"])
def test_the_own_check_is_no_way_to_any_other_page(url):
    web = Web()
    assert get(url, web, reason=OWN_CHECK)[0].refused and web.asked == []


def test_looking_up_the_own_checks_host_counts_as_its_own_check(names):
    names["connectivitycheck.gstatic.com"], one = [], gate()

    async def go():
        async with HttpClient(one, timeout=1) as client:
            await client.get(EMPTY_PAGE, OWN_CHECK)
    asyncio.run(go())
    assert one.record.counts == {("gstatic.com", "own check"): 1}


# --- POST, and what else a page says (Vor's decision CO6) ---

SEARCH = "https://ip.thc.org/api/v1/lookup/subdomains"


def post(web, one=None, url=SEARCH, **how):
    async def go():
        client = HttpClient(one or gate(), timeout=1, stand_in=httpx.MockTransport(web))
        async with client:
            return await client.post(url, {"domain": "example.com"}, **how), client
    return asyncio.run(go())


def test_a_post_sends_its_question_as_json():
    web = Web({SEARCH: httpx.Response(200, text="found")})
    page, client = post(web, headers={"X-Key": "abc"})
    (asked,) = web.asked
    assert (asked.method, json.loads(asked.content), asked.headers["content-type"], asked.headers["x-key"]) == ("POST", {"domain": "example.com"}, "application/json", "abc")
    assert (page.status, page.text, client.requests, asked.headers["user-agent"]) == (200, "found", 1, USER_AGENT)


def test_a_get_stays_a_get_without_a_body():
    web = Web()
    get("https://www.example.com/", web)
    assert (web.asked[0].method, web.asked[0].content) == ("GET", b"") and "content-type" not in web.asked[0].headers


@pytest.mark.parametrize("url", ["https://www.example.com/", "http://ip.thc.org/api/v1/lookup/subdomains", "https://thc.org/"])
def test_a_post_only_goes_to_a_listed_service_and_never_to_the_target(url):
    warnings, web = [], Web()
    page, client = post(web, gate(warnings), url=url)
    assert page.refused and web.asked == [] and client.requests == 0 and len(warnings) == 1


def test_a_post_doesnt_carry_the_targets_headers_and_isnt_redirected():
    web = Web({SEARCH: onward("https://ip.thc.org/elsewhere")})
    page, _ = post(web, gate(headers=["X-Bug-Bounty: me"]))
    assert "x-bug-bounty" not in web.asked[0].headers
    assert (page.status, page.redirect, len(web.asked)) == (302, "https://ip.thc.org/elsewhere", 1)


def test_the_record_says_what_a_post_asked_and_no_header(tmp_path):
    one = Gate(Rules(scope=["*.example.com"]), record=Record(tmp_path / "run.traffic.jsonl"))
    post(Web({SEARCH: httpx.Response(200)}), one, headers={"X-Key": "SECRET"})
    get("https://www.example.com/", Web(), one)
    posted, got = [json.loads(line) for line in (tmp_path / "run.traffic.jsonl").read_text().splitlines()[1:]]
    assert (posted["request"], posted["url"], posted["asked"], posted["reason"], posted["status"]) == ("POST", SEARCH, {"domain": "example.com"}, "listed service", 200)
    assert got["request"] == "GET" and "asked" not in got
    one.close()
    assert b"SECRET" not in gzip.decompress((tmp_path / "run.traffic.jsonl.gz").read_bytes())


def test_a_page_has_the_answers_headers():
    page, _ = get("https://www.example.com/", Web({"https://www.example.com/": httpx.Response(429, headers={"Retry-After": "30"})}))
    assert page.headers["retry-after"] == "30"
    assert get("https://www.example.org/", Web())[0].headers == {}


@pytest.mark.parametrize("size, cut", [(9, False), (10, False), (11, True), (50, True)])
def test_a_page_says_whether_it_is_all_of_it(size, cut):
    page, _ = get("https://www.example.com/", Web({"https://www.example.com/": httpx.Response(200, content=b"x" * size)}), most=10)
    assert (page.cut, len(page.body)) == (cut, min(size, 10))
    page, _ = post(Web({SEARCH: httpx.Response(200, content=b"x" * size)}), most=10)
    assert (page.cut, len(page.body)) == (cut, min(size, 10))


# --- where a link goes, for a module that follows them itself (Muninn) ---

@pytest.mark.parametrize("link, to", [
    ("/home", "https://www.example.com/home"), ("//shop.example.com/x#part", "https://shop.example.com/x"), ("http://www.example.com", "http://www.example.com/"), ("https://www.example.com?a=1", "https://www.example.com/?a=1"),
    ("https://\ud800.example.com/", None), ("/\ud800", None), ("https://xn--a.example.com/x", "https://xn--a.example.com/x"),
    ("https://www.example.org/", None), ("data:image/png;base64,AAAA", None), ("https://[bad/", None), ("http://www.example.com:bad/", None), ("javascript:alert(1)", None)])
def test_where_a_link_goes(link, to):
    warnings = []
    client = HttpClient(gate(warnings), timeout=1, stand_in=httpx.MockTransport(Web()))
    assert client.onward("https://www.example.com/a", link) == to and warnings == []


# --- several addresses ---

class Connection:
    def __init__(self, address):
        self.address, self.closed = address, False

    async def aclose(self):
        self.closed = True


def connect_all(takes):
    # takes: address -> seconds until it's connected, or an error. Returns what came of it, the addresses tried and the connections made
    tried, made = [], []

    async def connect(address):
        tried.append(address)
        if isinstance(takes[address], Exception):
            raise takes[address]
        try:
            await asyncio.sleep(takes[address])
        except asyncio.CancelledError:
            tried.append(f"{address} given up")
            raise
        made.append(Connection(address))
        return made[-1]
    return asyncio.run(first_connection(list(takes), connect)), tried, made


def test_the_next_address_is_tried_at_once_when_one_fails():
    started = time.monotonic()
    connection, tried, _ = connect_all({"a": OSError("no route"), "b": 0, "c": 0})
    assert connection.address == "b" and tried == ["a", "b"] and time.monotonic() - started < 0.2


def test_a_silent_address_doesnt_hold_up_the_next_one(monkeypatch):
    monkeypatch.setattr(BifrostConnection, "HEAD_START", 0.02)
    connection, tried, _ = connect_all({"a": 30, "b": 0})
    assert connection.address == "b" and tried == ["a", "b", "a given up"]


def test_a_slow_address_still_wins_from_a_slower_one(monkeypatch):
    monkeypatch.setattr(BifrostConnection, "HEAD_START", 0.02)
    assert connect_all({"a": 0.05, "b": 30})[0].address == "a"


def test_when_every_address_fails_the_first_error_counts():
    with pytest.raises(OSError, match="first"):
        connect_all({"a": OSError("first"), "b": OSError("second")})


def test_a_second_connection_made_at_the_same_moment_is_closed(monkeypatch):
    monkeypatch.setattr(BifrostConnection, "HEAD_START", 0)
    connection, _, made = connect_all({"a": 0.05, "b": 0.05})
    assert not connection.closed and all(one.closed for one in made if one is not connection)


# --- which part of a website (decision PA4 in commonPathScope) ---

APP, LOGIN = "https://www.example.com/app", "https://www.example.com/login"
PATHS = (PathScope(include=("www.example.com/app",), exclude=("*/contact",)),)


@pytest.mark.parametrize("url", [LOGIN, "https://www.example.com/", "https://www.example.com/app/../login", "https://www.example.com/app/%2e%2e/login", "https://shop.example.com/contact?x=1",
                                 "https://shop.example.com/a/../%43ontact"])
def test_a_page_outside_the_path_scope_is_never_asked_for(url):
    warnings, web = [], Web()
    page, _ = get(url, web, gate(warnings, paths=PATHS))
    assert page.refused and web.asked == [] and len(warnings) == 1


def test_a_page_in_it_is_and_one_on_a_site_without_a_part():
    for url in (APP, APP + "/x?next=/contact", "https://shop.example.com/"):
        assert not get(url, Web(), gate(paths=PATHS))[0].refused


def test_a_host_header_with_the_path_is_what_is_judged():
    held = gate(paths=PATHS)
    assert get("https://shop.example.com/login", Web(), held, headers={"Host": "www.example.com"})[0].refused
    assert not get("https://shop.example.com/app", Web(), held, headers={"Host": "www.example.com"})[0].refused


def test_a_redirect_out_of_the_path_scope_is_followed_and_recorded_as_part_of_the_visit(tmp_path):
    record = Record(tmp_path / "web.traffic.jsonl")
    held, web = Gate(Rules(scope=["*.example.com"], paths=PATHS), record=record), Web({APP: onward("/login"), LOGIN: onward("https://shop.example.com/in"), "https://shop.example.com/in": httpx.Response(200, text="in")})
    page, _ = get(APP, web, held, redirects=5)
    held.close()
    assert page.text == "in" and web.urls == [APP, LOGIN, "https://shop.example.com/in"] and held.refused == 0
    lines = [json.loads(line) for line in gzip.open(tmp_path / "web.traffic.jsonl.gz", "rt")]
    assert [(line["url"], line["reason"], line.get("because_of")) for line in lines if "request" in line] == [
        (APP, "in scope", None), (LOGIN, "part of a visit", "www.example.com/app"), ("https://shop.example.com/in", "in scope", None)]


def test_the_visit_stays_the_same_one_after_several_redirects():
    web = Web({APP: onward("/login"), LOGIN: onward("/welcome"), "https://www.example.com/welcome": httpx.Response(200, text="hi")})
    assert get(APP, web, gate(paths=PATHS), redirects=5)[0].text == "hi"


def test_a_redirect_to_an_excluded_page_isnt_followed_and_isnt_a_mistake():
    warnings, web = [], Web({APP: onward("/login"), LOGIN: onward("/contact/us")})
    page, _ = get(APP, web, gate(warnings, paths=PATHS), redirects=5)
    assert (page.status, page.redirect, web.urls, warnings) == (302, "/contact/us", [APP, LOGIN], [])


def test_a_test_for_bugs_doesnt_follow_one_out_of_the_path_scope():
    web = Web({APP: onward("/login")})
    assert get(APP, web, gate(paths=PATHS), redirects=5, testing=True)[0].status == 302 and web.urls == [APP]
    assert get(LOGIN, Web(), gate(paths=PATHS), reason=Visit("www.example.com", "/app"), testing=True)[0].refused


def test_who_follows_redirects_itself_hears_with_which_reason_to_ask():
    client = HttpClient(gate(paths=PATHS), 1)
    assert client.on_visit(APP + "/x", APP) == IN_SCOPE and client.on_visit(LOGIN, APP + "?a=1") == Visit("www.example.com", "/app?a=1")
    assert client.on_visit(LOGIN, APP, SERVICE) == SERVICE
    # from a page that the visit led to: it still began at /app
    assert client.onward(LOGIN, "/welcome") is None and client.onward(LOGIN, "/welcome", began=APP) == "https://www.example.com/welcome"
    assert client.onward(LOGIN, "/contact", began=APP) is None


def test_a_part_of_a_visit_counts_for_the_programs_limit_and_gets_its_headers():
    held, web, turns = gate(paths=PATHS, headers=["X-Bug-Bounty: me"]), Web(), []
    async def turn(name, path, reason, testing, own, who):
        turns.append((name, path, str(reason), who))
    held.web_turn = turn
    page, _ = get(LOGIN, web, held, reason=Visit("www.example.com", "/app"))
    assert page.status == 404 and turns == [("www.example.com", "/login", "part of a visit", {"www.example.com"})] and web.asked[0].headers["x-bug-bounty"] == "me"


# --- how fast ---

def test_other_companies_have_a_rate_of_their_own():
    order = []

    async def go():
        async with HttpClient(gate(), timeout=1, rate=1000, outside_rate=1000, stand_in=httpx.MockTransport(Web())) as client:
            client._pace, client._outside = CountingLimit(order, "rate"), CountingLimit(order, "outside")
            await client.get("https://www.example.com/")
            await client.part("https://cdn.provider.org/a.js", "GET", PagePart("www.example.com"), {}, 100)
        async with HttpClient(gate(), timeout=1, stand_in=httpx.MockTransport(Web())) as client:
            await client.part("https://cdn.provider.org/a.js", "GET", PagePart("www.example.com"), {}, 100)       # neither is needed
    asyncio.run(go())
    assert order == ["rate", "outside", "rate"]


@pytest.mark.parametrize("targets, own, most", [({HTTP: 10}, None, 10), ({HTTP: 10}, 4, 4), ({HTTP: 10}, 40, 10), ({}, 4, 4), ({DNS: 5}, None, None)])
def test_what_is_shown_as_the_most(tmp_path, targets, own, most):
    assert HttpClient(gate(rate_limits=targets, folder=tmp_path), 1, rate=own).at_most == most
