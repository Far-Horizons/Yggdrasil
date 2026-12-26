# Connecting the way Chrome does (Eidolon's decision SH3): the first message of a TLS connection and the settings of HTTP/2 differ per
# program, whatever the User-Agent says, and Python's look nothing like a browser's. curl_cffi is a curl that was made to look like
# Chrome there. What it says in its headers is BifrostChrome's; whether a request may leave, and when, is the client's (BifrostHTTP).
#
# curl opens no connection by itself: it asks open_socket for each one, which only makes one to an address on the public internet
# (decision BF3). So a name that answers differently a moment later can't get around it, as with BifrostConnection.
#
# Two things need curl_cffi's inner parts, so its version is pinned: opening the sockets, and the server's certificate, for which its
# own function reads the wrong kind of memory and crashes Python (0.17.1). A test holds both.
from Bifrost import BifrostConnection
from Bifrost.BifrostConnection import MAX_ERROR, NotPublic
from Bifrost.BifrostPage import Page
from curl_cffi import AsyncCurl, Curl, CurlError, CurlInfo, CurlOpt
from curl_cffi.curl import CURL_WRITEFUNC_ERROR, ffi, lib
import asyncio
import ipaddress
import re
import socket
import ssl
import sys
import certifi
import httpx

LOOKS_LIKE = "chrome154"            # the newest Chrome it knows. Measured on 2026-12-26: the same connection as Chrome 159
NO_SOCKET = -1
HTTP_1, HTTP_2_OVER_TLS = 2, 4       # curl's numbers. Over plain http curl would offer to go on with HTTP/2, which Chrome never does
WRONG_CERTIFICATE = 60              # curl's number for it
TLS_RE = re.compile(rb"SSL connection using (\S+)")


def open_socket(address: str, port: int) -> socket.socket:
    """The only place where a socket for curl is made. The tests' guards hook in here: curl connects outside of Python's sight, so this
    says what is about to happen (sys.audit), as Python's own sockets do."""
    if not BifrostConnection.is_public(address):
        raise NotPublic(f"{address} isn't on the internet")
    made = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM)
    try:
        sys.audit("socket.connect", made, (address, port))
    except BaseException:
        made.close()
        raise
    return made


def where_to(sockaddr) -> tuple[str, int]:
    # curl's struct curl_sockaddr: family, socktype, protocol, addrlen (an int each), and then the address as the system writes it
    head = ffi.cast("int *", sockaddr)
    raw = bytes(ffi.buffer(ffi.cast("char *", sockaddr) + 16, head[3]))
    address = raw[8:24] if head[0] == socket.AF_INET6 else raw[4:8]
    return str(ipaddress.ip_address(address)), int.from_bytes(raw[2:4], "big")


def certificate_of(curl: Curl) -> bytes | None:
    # curl gives a struct curl_certinfo {int num_of_certs; struct curl_slist **certinfo;}, which curl_cffi takes for a list
    given = ffi.new("struct curl_slist **")
    if lib.curl_easy_getinfo(curl._curl, CurlInfo.CERTINFO, given) != 0 or not given[0]:
        return None
    start = ffi.cast("char *", given[0])
    if ffi.cast("int *", start)[0] < 1:
        return None
    line = ffi.cast("struct curl_slist ***", start + ffi.sizeof("void *"))[0][0]        # the first one is the server's own
    while line:
        name, _, value = ffi.string(line.data).partition(b":")
        if name == b"Cert":
            try:
                return ssl.PEM_cert_to_DER_cert(value.decode("ascii").strip() + "\n")
            except ValueError:
                return None
        line = line.next
    return None


class Transfer:
    """One request, and what came back of it so far."""

    def __init__(self, most: int):
        self.most = most
        self.status: int | None = None
        self.headers: list[tuple[bytes, bytes]] = []
        self.answered = False                           # its headers came to an end: before that there is no answer yet
        self.body = bytearray()
        self.tls: str | None = None
        self.problem: BaseException | None = None       # why a connection wasn't opened
        self.full = False                               # there was more than was asked for
        self._open = ffi.callback("int(void *, int, void *)", self._socket, error=NO_SOCKET)        # kept here: curl only has its address

    def on_header(self, line: bytes) -> int:
        if line.startswith(b"HTTP/"):       # a new answer: before the real one there can be a "100 Continue" or "103 Early Hints"
            code = line.split(None, 2)[1:2]
            self.status, self.headers = int(code[0]) if code and code[0].isdigit() else None, []
        elif not line.strip():
            self.answered = self.status is not None and self.status >= 200
        elif b":" in line:
            name, _, value = line.partition(b":")
            self.headers.append((name.strip(), value.strip()))
        return len(line)

    def on_body(self, piece: bytes) -> int:
        self.body += piece[:self.most + 1 - len(self.body)]
        self.full = len(self.body) > self.most
        return CURL_WRITEFUNC_ERROR if self.full else len(piece)        # an error is how to tell curl that it's enough

    def on_talk(self, kind: int, text: bytes) -> None:
        found = TLS_RE.search(text) if kind == 0 else None
        if found is not None:
            self.tls = found.group(1).decode("ascii", errors="replace")

    def _socket(self, _, purpose, sockaddr) -> int:
        try:
            return open_socket(*where_to(sockaddr)).detach()
        except BaseException as error:      # it can't go through curl, so it waits here
            self.problem = error
            return NO_SOCKET


class ChromeConnections:
    """The connections of one client to its targets. Used within one event loop, from open() to close()."""

    def __init__(self):
        self._many: AsyncCurl | None = None
        self._seen: dict[tuple, tuple] = {}     # a connection that is used again shows no certificate a second time

    def open(self) -> None:
        self._many = AsyncCurl()

    async def close(self) -> None:
        await self._many.close()
        self._many = None

    async def answer(self, url: str, method: str, headers: dict[str, str], most: int, verify: bool, addresses: list[str], timeout: float) -> Page:
        """Sends one request and makes a Page of what comes back; whatever a server sends is a page that failed at worst. addresses: where the
        name is, looked up by the client. timeout: for all of it; what came until then is the page."""
        asked = httpx.URL(url)
        host, port = asked.raw_host.decode("ascii"), asked.port or (443 if asked.scheme == "https" else 80)
        public = [address for address in addresses if BifrostConnection.is_public(address)]
        if not public:
            raise NotPublic(f"{host} points at an address that isn't on the internet ({', '.join(addresses)})")
        if port > 65535:
            return Page(url, error=f"{port} isn't a port")
        transfer, curl = Transfer(most), Curl()
        try:
            self._set_up(curl, transfer, asked, host, port, method, headers, verify, public)
            curl.opened_by_bifrost = True       # what the tests' guard looks for
            why, wrong = None, None
            done = self._many.add_handle(curl)
            try:
                await asyncio.wait({done}, timeout=timeout)
            finally:
                if not done.done():         # it takes too long, or the run is stopped
                    self._many.remove_handle(curl)
            if done.cancelled():
                why = "timeout"
            elif isinstance(error := done.exception(), CurlError):
                if not transfer.full:
                    why = said(error)
                    wrong = why if error.code == WRONG_CERTIFICATE else None
            elif error is not None:
                raise error
            if transfer.problem is not None and not transfer.answered:
                raise transfer.problem
            page = self._page(url, curl, transfer, why, (host, port, verify))
            page.tls_error = wrong
            return page
        finally:
            curl.close()

    def _set_up(self, curl: Curl, transfer: Transfer, asked: httpx.URL, host: str, port: int, method: str, headers: dict[str, str], verify: bool, public: list[str]) -> None:
        if curl.impersonate(LOOKS_LIKE, default_headers=False) != 0:
            raise RuntimeError(f"this curl_cffi can't look like {LOOKS_LIKE}")
        places = ",".join(f"[{address}]" if ":" in address else address for address in public)
        for option, value in (
            (CurlOpt.URL, f"{asked.scheme}://{asked.netloc.decode('ascii')}{asked.raw_path.decode('ascii')}"),
            (CurlOpt.CUSTOMREQUEST, method), (CurlOpt.PATH_AS_IS, 1), (CurlOpt.HTTP_VERSION, HTTP_2_OVER_TLS if asked.scheme == "https" else HTTP_1),
            (CurlOpt.RESOLVE, [f"{host}:{port}:{places}"]),     # it never looks a name up itself
            (CurlOpt.PROXY, ""), (CurlOpt.NOPROXY, "*"),        # nor listens to a proxy in the environment, which would open its own connections
            (CurlOpt.PROTOCOLS_STR, "http,https"), (CurlOpt.FOLLOWLOCATION, 0),
            (CurlOpt.HTTPHEADER, [line for name, text in headers.items() if (line := header_line(name, text)) is not None]),
            (CurlOpt.CAINFO, certifi.where()),         # who is trusted: the same list as httpx's, whatever curl_cffi thinks
            (CurlOpt.SSL_VERIFYPEER, int(verify)), (CurlOpt.SSL_VERIFYHOST, 2 * verify), (CurlOpt.CERTINFO, 1),
            (CurlOpt.WRITEFUNCTION, transfer.on_body), (CurlOpt.HEADERFUNCTION, transfer.on_header),
            (CurlOpt.VERBOSE, 1), (CurlOpt.DEBUGFUNCTION, transfer.on_talk),        # the only way it tells the TLS version
        ):
            curl.setopt(option, value)
        for name, text in headers.items():
            if name.lower() == "accept-encoding":
                curl.setopt(CurlOpt.ACCEPT_ENCODING, text)      # and unpack what comes
        if lib._curl_easy_setopt(curl._curl, CurlOpt.OPENSOCKETFUNCTION, transfer._open) != 0:
            raise RuntimeError("this curl_cffi doesn't let us open its connections, so nothing is sent with it")

    def _page(self, url: str, curl: Curl, transfer: Transfer, why: str | None, place: tuple) -> Page:
        certificate = certificate_of(curl) if url.startswith("https") else None
        if certificate is not None or transfer.tls is not None:
            self._seen[place] = certificate, transfer.tls
        if not transfer.answered:
            return Page(url, error=why or "it sent no answer")
        answer = httpx.Response(transfer.status, headers=transfer.headers)      # reads headers and charsets the way the other client does
        certificate, tls = self._seen.get(place, (None, None))
        return Page(url, status=answer.status_code, redirect=answer.headers.get("location") if answer.is_redirect else None, body=bytes(transfer.body[:transfer.most]),
                    encoding=answer.encoding or "utf-8", address=curl.getinfo(CurlInfo.PRIMARY_IP).decode("ascii") or None,
                    headers={name: value for name, value in answer.headers.items() if name != "set-cookie"}, cookies=answer.headers.get_list("set-cookie"),
                    certificate=certificate, tls_version=tls, cut=transfer.full or why is not None, broken=why)


def said(error: CurlError) -> str:
    # "Failed to perform, curl: (28) Connection timed out. See https://curl.se/..." -> "Connection timed out"
    text = re.sub(r"^Failed to perform, curl: \(\d+\) ", "", str(error))
    return text.partition(". See https://curl.se/")[0][:MAX_ERROR]


def header_line(name: str, value: str) -> bytes | None:
    # as curl wants it: one without a value needs a ";". One that would end the line and start another isn't sent
    if any(sign in name + value for sign in "\r\n\0"):
        return None
    return f"{name}: {value}".encode("utf-8", errors="replace") if value.strip() else f"{name};".encode("utf-8", errors="replace")
