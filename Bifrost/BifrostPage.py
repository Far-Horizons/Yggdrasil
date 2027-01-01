# What comes back of one request: a Page, also when nothing was sent or nothing answered. And undoing the compression of its body
# as it comes in (response: httpx's), which is where a page can do harm: a few hundred bytes can hold gigabytes.
from dataclasses import dataclass, field
import zlib


@dataclass
class Page:
    """What came of one request (after redirects: of the last one)."""
    url: str
    status: int | None = None       # None: no answer
    redirect: str | None = None     # where a redirect points, when it wasn't followed
    body: bytes = b""               # at most what was asked for
    encoding: str = "utf-8"
    tls_error: str | None = None    # what is wrong with the certificate; the page was then read without checking it
    error: str | None = None        # why there is no answer
    refused: bool = False           # the gate didn't let it leave: nothing was sent
    address: str | None = None      # the address that answered
    headers: dict[str, str] = field(default_factory=dict)       # the answer's own, names in lower case, without its cookies
    cookies: list[str] = field(default_factory=list)            # each Set-Cookie header by itself: glued together they can't be told apart
    certificate: bytes | None = None                            # the server's, as it sent it (DER), also when something is wrong with it
    tls_version: str | None = None                              # "TLSv1.3"
    cut: bool = False               # the body isn't all of it: there was more than was asked for, or it broke off
    broken: str | None = None       # why it broke off, after the answer had begun ("timeout"): what did come is there
    rest: float = 0.0               # refused because its server wants to be left alone, for this many seconds more. After that it can be asked

    @property
    def text(self) -> str:
        try:
            return self.body.decode(self.encoding, errors="replace")
        except (LookupError, UnicodeError):     # Python knows it, but not as a text encoding ("hex"), or not for this ("idna")
            return self.body.decode("utf-8", errors="replace")


class Unpacker:
    """Undoes a page's compression, never further than was asked for: a few hundred bytes can hold gigabytes. httpx unpacks each
    piece whole, also twice when a page says so."""

    def __init__(self, response):
        packed = [one.strip().lower() for one in response.headers.get_list("content-encoding", split_commas=True)]
        packed = [one for one in packed if one not in ("", "identity")]
        if len(packed) > 1 or packed and packed[0] not in ("gzip", "x-gzip", "deflate"):
            raise ValueError(f"packed in a way that isn't read: {', '.join(packed)[:50]}")
        self._undo = zlib.decompressobj(zlib.MAX_WBITS | 32) if packed else None        # | 32: gzip or zlib, whichever it is
        self._first = True

    def unpack(self, piece: bytes, most: int) -> bytes:
        if self._undo is None:
            return piece
        try:
            unpacked = self._undo.decompress(piece, most)
        except zlib.error:
            if not self._first:
                raise
            self._undo = zlib.decompressobj(-zlib.MAX_WBITS)        # "deflate" without its header, as some servers send it
            unpacked = self._undo.decompress(piece, most)
        self._first = False
        return unpacked


async def pieces(response):
    # the body as it came; a stand-in's answer (tests) was read and unpacked when it was made
    if response.is_stream_consumed:
        response.headers.pop("content-encoding", None)
        yield response.content
    else:
        async for piece in response.aiter_raw():
            yield piece
