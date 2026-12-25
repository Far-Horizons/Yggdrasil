# A site's icon, as numbers. The same product often has the same icon wherever it runs, also when it hides its name, and
# search engines like Shodan list servers by it: by the MurmurHash3 of the icon's base64 text, so that one is kept as well,
# and its MD5, which Recog knows icons by (Kuebiko looks them up).
from Muninn.MuninnResults import Favicon
import base64
import hashlib

ALL = 0xFFFFFFFF


def murmur3(data: bytes, seed: int = 0) -> int:
    # MurmurHash3, the 32-bit version, as a signed number (the way Python's mmh3 package, and so Shodan, gives it)
    def mixed(block: int) -> int:
        block = block * 0xCC9E2D51 & ALL
        return (block << 15 | block >> 17) * 0x1B873593 & ALL
    value, whole = seed, len(data) // 4 * 4
    for start in range(0, whole, 4):
        value ^= mixed(int.from_bytes(data[start:start + 4], "little"))
        value = ((value << 13 | value >> 19) & ALL) * 5 + 0xE6546B64 & ALL
    if len(data) > whole:
        value ^= mixed(int.from_bytes(data[whole:], "little"))
    value ^= len(data)
    value = (value ^ value >> 16) * 0x85EBCA6B & ALL
    value = (value ^ value >> 13) * 0xC2B2AE35 & ALL
    value ^= value >> 16
    return value - 2 ** 32 if value >= 2 ** 31 else value


def favicon_of(page) -> Favicon | None:
    """page: what came back for the icon's address (Bifrost's Page). None when that isn't an icon: many sites answer everything
    they don't have with a page."""
    if page is None or page.status != 200 or not page.body or page.cut:
        return None
    if page.headers.get("content-type", "").lower().startswith("text/html") or page.body.lstrip()[:1] == b"<" and b"<svg" not in page.body[:1024]:
        return None
    return Favicon(page.url, hashlib.sha256(page.body).hexdigest(), murmur3(base64.encodebytes(page.body)), hashlib.md5(page.body, usedforsecurity=False).hexdigest())
