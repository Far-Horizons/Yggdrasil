# What Chrome says about itself (Eidolon's decisions SH20 and SH21): towards a target we are a normal browser. A server looks at the
# headers, at their order, and at how the connection is made; the last one is BifrostCurl's. This is the one place that knows which
# Chrome we are, so the three always tell the same story. It sends nothing.
#
# A new Chrome comes out every few weeks. When this one gets old: put the new number and its sec-ch-ua (that changes with every
# version) here, and look with scratch/tools/check_chrome.py whether the connection still looks the same.
from common.domains import registrable_domain
from urllib.parse import urlsplit

VERSION = 159
USER_AGENT = f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{VERSION}.0.0.0 Safari/537.36"
BRANDS = f'"Google Chrome";v="{VERSION}", "Not/A)Brand";v="8", "Chromium";v="{VERSION}"'

# in every request
ALWAYS = {"User-Agent": USER_AGENT, "sec-ch-ua": BRANDS, "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Linux"',
          "Accept": "*/*", "Accept-Encoding": "gzip, deflate, br, zstd", "Accept-Language": "en-US,en;q=0.9"}
# and when somebody types an address
PAGE = {"Upgrade-Insecure-Requests": "1", "Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-User": "?1", "Sec-Fetch-Dest": "document", "Priority": "u=0, i",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"}
IMAGES = "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8"

# what a page wants a file for
DOCUMENT, STYLE, SCRIPT, FONT, IMAGE, CALL, PING, MEDIA, OTHER = "document", "style", "script", "font", "image", "call", "ping", "media", "other"
# and how that is told to a server. A browser adds it on the way out, so it isn't in what a page asks us
FETCHED_AS = {DOCUMENT: ("iframe", "navigate"), STYLE: ("style", "no-cors"), SCRIPT: ("script", "no-cors"), FONT: ("font", "cors"), IMAGE: ("image", "no-cors"), CALL: ("empty", "cors")}

ORDER = ("host", "connection", "content-length", "cache-control", "sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform", "origin", "content-type", "upgrade-insecure-requests", "user-agent")
ORDER_AT_THE_END = ("accept", "sec-fetch-site", "sec-fetch-mode", "sec-fetch-user", "sec-fetch-dest", "referer", "accept-encoding", "accept-language", "cookie", "priority")
ONLY_OVER_HTTPS = ("sec-", "priority")      # how these begin; and over http it doesn't read the newer ways of packing


def as_chrome(headers: dict[str, str], https: bool) -> dict[str, str]:
    """These headers with what Chrome always sends, in its order. A name that is given wins; what Chrome doesn't know goes in the middle."""
    merged = {name.lower(): (name, value) for name, value in ALWAYS.items()}
    if not https:
        merged |= {"accept-encoding": ("Accept-Encoding", "gzip, deflate"), "connection": ("Connection", "keep-alive")}     # HTTP/2, which https uses, has no such thing
    merged |= {name.lower(): (name, value) for name, value in headers.items()}
    if not https:
        merged = {key: header for key, header in merged.items() if not key.startswith(ONLY_OVER_HTTPS)}

    def place(key: str) -> tuple[int, int]:
        return (0, ORDER.index(key)) if key in ORDER else (2, ORDER_AT_THE_END.index(key)) if key in ORDER_AT_THE_END else (1, 0)
    return dict(merged[key] for key in sorted(merged, key=place))


def about_a_file(what: str, url: str, page: str, asks_across: bool = False) -> dict[str, str]:
    """What Chrome adds about a file that a page loads: what it is for, and whether the two are of the same site. asks_across: the page asks
    whether it may use another site's file (it sends an Origin)."""
    dest, mode = FETCHED_AS.get(what, ("empty", "no-cors"))
    here, there = urlsplit(page), urlsplit(url)
    if same_origin(page, url):
        site = "same-origin"
    elif here.scheme == there.scheme and registrable_domain(here.hostname or "") == registrable_domain(there.hostname or "") is not None:
        site = "same-site"
    else:
        site = "cross-site"
    return {"Sec-Fetch-Site": site, "Sec-Fetch-Mode": "cors" if asks_across and mode == "no-cors" else mode, "Sec-Fetch-Dest": dest}


def about_an_icon(url: str, page: str) -> dict[str, str]:
    """The same for a page's icon, with what else goes along when it isn't a real browser that asks."""
    from_where = page if same_origin(page, url) else "{0.scheme}://{0.netloc}/".format(urlsplit(page))
    return about_a_file(IMAGE, url, page) | {"Accept": IMAGES, "Referer": from_where}


def same_origin(one: str, other: str) -> bool:
    return urlsplit(one)[:2] == urlsplit(other)[:2]
