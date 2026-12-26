# Connecting as Chrome, over real connections to servers on 127.0.0.1. What both ways of connecting have in common is tested in
# test_http.py and test_odd_answers.py.
import asyncio
import shutil
import socket
import ssl
import subprocess
import pytest
from Bifrost import BifrostConnection, BifrostCurl
from Bifrost.BifrostConnection import NotPublic
from Bifrost.BifrostCurl import ChromeConnections, Transfer, header_line, said, where_to
from curl_cffi import AsyncCurl, CurlError
from curl_cffi.curl import ffi

NAME = "www.example.com"
OPEN_SOCKET = BifrostCurl.open_socket       # as it is: in a test the guard in conftest.py is in front of it


@pytest.fixture(autouse=True)
def this_machine_counts_as_public(monkeypatch):
    real = BifrostConnection.is_public
    monkeypatch.setattr(BifrostConnection, "is_public", lambda address: address in ("127.0.0.1", "::1") or real(address))


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    if shutil.which("openssl") is None:
        pytest.skip("needs openssl to make a test certificate")
    folder = tmp_path_factory.mktemp("certificate")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(folder / "key.pem"), "-out", str(folder / "cert.pem"), "-days", "1",
                    "-subj", "/CN=someone-else.invalid"], check=True, capture_output=True)
    return folder


def talk(*requests, answer=b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok", tls=None, scheme="http", name=NAME, addresses=("127.0.0.1",), verify=False, timeout=3, most=1000, host="127.0.0.1", wait=0.0):
    """Each of the requests: (path, method, headers). Returns the pages, what the server heard, and how many connections it had."""
    heard, connections = [], []

    async def handle(reader, writer):
        connections.append(1)
        try:
            while True:
                heard.append((await reader.readuntil(b"\r\n\r\n")).decode())
                await asyncio.sleep(wait)
                writer.write(answer)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        writer.close()

    async def go():
        server = await asyncio.start_server(handle, host, 0, ssl=tls)
        port, chrome = server.sockets[0].getsockname()[1], ChromeConnections()
        chrome.open()
        try:
            return [await chrome.answer(f"{scheme}://{name}:{port}{path}", method, headers, most, verify, list(addresses), timeout) for path, method, headers in requests]
        finally:
            await chrome.close()
            server.close()
    return asyncio.run(go()), heard, len(connections)


def with_tls(certificate):
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(certificate / "cert.pem", certificate / "key.pem")
    return context


# --- where it connects to (decision BF3) ---

@pytest.mark.parametrize("address", ["10.0.0.5", "192.168.1.1", "169.254.169.254", "fd00::1", "::ffff:10.0.0.5", "0.0.0.0"])
def test_no_socket_is_made_for_a_private_address(address):
    with pytest.raises(NotPublic):
        OPEN_SOCKET(address, 80)


def test_a_name_with_only_private_addresses_is_refused_before_anything():
    with pytest.raises(NotPublic, match="www.example.com points at an address that isn't on the internet \\(10.0.0.5, fd00::1\\)"):
        talk(("/", "GET", {}), addresses=("10.0.0.5", "fd00::1"))


def test_the_check_is_on_the_connection_itself_too(monkeypatch):
    # as if curl went somewhere else than it was told: what counts is the socket it asks for
    asked = []
    monkeypatch.setattr(BifrostCurl, "open_socket", lambda address, port: asked.append((address, port)) or (_ for _ in ()).throw(NotPublic("isn't on the internet")))
    with pytest.raises(NotPublic):
        talk(("/", "GET", {}))
    assert asked and asked[0][0] == "127.0.0.1"


def test_every_socket_says_where_it_goes(monkeypatch):
    # for the guard on processes a test starts: curl itself connects outside of Python's sight
    said_so = []
    monkeypatch.setattr(BifrostCurl.sys, "audit", lambda event, *arguments: said_so.append((event, arguments[1])))
    BifrostCurl.open_socket("127.0.0.1", 81).close()
    assert said_so == [("socket.connect", ("127.0.0.1", 81))]


def test_an_address_is_read_as_curl_gives_it():
    def given(family, raw):
        head = b"".join(number.to_bytes(4, "little") for number in (family, 1, 6, len(raw)))
        kept = ffi.new("char[]", head + raw)
        return where_to(ffi.cast("void *", kept))
    family = lambda one: int(one).to_bytes(2, "little")
    assert given(socket.AF_INET, family(socket.AF_INET) + (443).to_bytes(2, "big") + bytes([192, 0, 2, 7]) + bytes(8)) == ("192.0.2.7", 443)
    assert given(socket.AF_INET6, family(socket.AF_INET6) + (8443).to_bytes(2, "big") + bytes(4) + bytes.fromhex("20010db8000000000000000000000007") + bytes(4)) == ("2001:db8::7", 8443)


def test_ipv6_works():
    if not socket.has_ipv6:
        pytest.skip("no IPv6")
    (page,), _, _ = talk(("/", "GET", {}), host="::1", addresses=("::1",))
    assert (page.body, page.address) == (b"ok", "::1")


def test_a_port_that_isnt_one():
    async def go():
        chrome = ChromeConnections()
        chrome.open()
        page = await chrome.answer("http://www.example.com:99999/", "GET", {}, 10, True, ["127.0.0.1"], 1)
        await chrome.close()
        return page
    assert asyncio.run(go()).error == "99999 isn't a port"


# --- what it sends ---

def test_the_request_is_sent_as_it_is_given():
    (page,), (request,), _ = talk(("/a//b/?x=%20y&z", "OPTIONS", {"User-Agent": "me", "X-Empty": "", "X-Bad": "a\r\nX-Injected: 1", "Accept": "x"}))
    lines = request.split("\r\n")
    assert lines[0] == "OPTIONS /a//b/?x=%20y&z HTTP/1.1" and page.body == b"ok"
    assert sorted(line for line in lines[1:] if line and not line.startswith("Host")) == ["Accept: x", "User-Agent: me", "X-Empty:"]     # and nothing curl adds by itself


@pytest.mark.parametrize("name, value, line", [("A", "b", b"A: b"), ("A", "", b"A;"), ("A", " ", b"A;"), ("A", "b\nC: d", None), ("A\r", "b", None), ("A", "b\0", None), ("A", "\u00e9", b"A: \xc3\xa9")])
def test_a_header_is_one_line(name, value, line):
    assert header_line(name, value) == line


# --- what comes back ---

def test_a_hint_before_the_answer_isnt_the_answer():
    (page,), _, _ = talk(("/", "GET", {}), answer=b"HTTP/1.1 103 Early Hints\r\nLink: </a.css>\r\nX-Hint: 1\r\n\r\nHTTP/1.1 404 Not Found\r\nX-Real: 1\r\nContent-Length: 0\r\n\r\n")
    assert page.status == 404 and "x-real" in page.headers and "x-hint" not in page.headers


def test_a_redirect_isnt_followed():
    (page,), heard, _ = talk(("/", "GET", {}), answer=b"HTTP/1.1 302 Found\r\nLocation: /next\r\nContent-Length: 0\r\n\r\n")
    assert (page.status, page.redirect, len(heard)) == (302, "/next", 1)


def test_exactly_as_much_as_was_asked_for_is_whole():
    answer = b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n0123456789"
    (page,), _, _ = talk(("/", "GET", {}), answer=answer, most=10)
    assert (page.body, page.cut, page.broken) == (b"0123456789", False, None)
    (page,), _, _ = talk(("/", "GET", {}), answer=answer, most=9)
    assert (page.body, page.cut, page.broken) == (b"012345678", True, None)


def test_no_answer_says_why():
    (page,), _, _ = talk(("/", "GET", {}), wait=5, timeout=0.2)
    assert (page.status, page.error) == (None, "timeout")
    (page,), _, _ = talk(("/", "GET", {}), answer=b"\0\1 nonsense\r\n\r\n")
    assert page.status is None and page.error and "curl.se" not in page.error


def test_what_curl_says_without_its_advice():
    assert said(CurlError("Failed to perform, curl: (28) Connection timed out. See https://curl.se/libcurl/c/x.html first", 28)) == "Connection timed out"
    assert len(said(CurlError("x" * 900))) == 200


# --- the certificate ---

def test_the_certificate_is_the_servers_and_also_there_when_it_is_wrong(certificate):
    own = ssl.PEM_cert_to_DER_cert((certificate / "cert.pem").read_text())
    (page,), _, _ = talk(("/", "GET", {}), tls=with_tls(certificate), scheme="https")
    assert (page.body, page.certificate == own, page.tls_version, page.tls_error) == (b"ok", True, "TLSv1.3", None)
    (page,), heard, _ = talk(("/", "GET", {}), tls=with_tls(certificate), scheme="https", verify=True)
    assert page.status is None and page.tls_error == page.error and "certificate" in page.tls_error and heard == []


def test_who_is_trusted_is_the_list_the_other_client_uses(certificate, monkeypatch):
    # both ways of connecting have to agree on which certificates are right
    monkeypatch.setattr(BifrostCurl.certifi, "where", lambda: str(certificate / "cert.pem"))
    (page,), heard, _ = talk(("/", "GET", {}), tls=with_tls(certificate), scheme="https", name="someone-else.invalid", verify=True)
    assert (page.status, page.tls_error, len(heard)) == (200, None, 1)


def test_a_connection_that_is_used_again_still_knows_its_certificate(certificate):
    pages, _, connections = talk(("/", "GET", {}), ("/a", "GET", {}), tls=with_tls(certificate), scheme="https")
    assert connections == 1 and pages[1].certificate == pages[0].certificate is not None and pages[1].tls_version == "TLSv1.3"


def test_a_stop_takes_the_request_back(monkeypatch):
    taken_back, real = [], AsyncCurl.remove_handle
    monkeypatch.setattr(AsyncCurl, "remove_handle", lambda self, curl: taken_back.append(1) or real(self, curl))

    async def silent(reader, writer):
        await asyncio.sleep(5)

    async def go():
        server = await asyncio.start_server(silent, "127.0.0.1", 0)
        chrome = ChromeConnections()
        chrome.open()
        asking = asyncio.create_task(chrome.answer(f"http://{NAME}:{server.sockets[0].getsockname()[1]}/", "GET", {}, 10, True, ["127.0.0.1"], 5))
        await asyncio.sleep(0.1)
        asking.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asking
        await chrome.close()
        server.close()
    asyncio.run(go())
    assert taken_back == [1]


@pytest.mark.parametrize("lines, status, answered", [([b"HTTP/2 200 \r\n"], 200, False), ([b"HTTP/2 200 \r\n", b"\r\n"], 200, True), ([b"HTTP/1.1 100 Continue\r\n", b"\r\n"], 100, False), ([b"HTTP/1.1 what\r\n", b"\r\n"], None, False)])
def test_when_an_answer_is_one(lines, status, answered):
    transfer = Transfer(10)
    for line in lines:
        assert transfer.on_header(line) == len(line)
    assert (transfer.status, transfer.answered) == (status, answered)
