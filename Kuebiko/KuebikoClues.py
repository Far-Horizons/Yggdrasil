# Taking a website apart into the places signatures look: its headers, cookies, title, icon and certificate from web.json, and the
# scripts, meta tags, elements and text of its page. It recognises nothing itself.
#
# A page is hostile input. Muninn keeps the first part of it only, and what is left can still be made to choke a reader: the time
# selectolax takes grows with the square of how deep tags are nested (20 s at 100,000 levels), so a page that is absurdly deep is
# only looked at as text.
from Kuebiko.KuebikoResults import ADDRESS, COOKIE, HEADER, HTML, ICON, INLINE, ISSUER, META, SCRIPT, STYLE, SUBJECT, TEXT, TITLE, WebSite
from dataclasses import dataclass, field
from selectolax.lexbor import LexborHTMLParser, SelectolaxError
from urllib.parse import urljoin, urlsplit
import codecs
import re

DEEPEST = 5_000                 # levels: 0.02 s. Real pages have some tens
MOST_ELEMENTS = 50              # that one selector looks at
TAG = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9-]*)")
# tags that have no end, or that the next one ends: many of those in a row aren't deep
FLAT = frozenset("area base br col embed hr img input link meta param source track wbr p li dt dd option optgroup tr td th thead tbody tfoot a".split())
CHARSET = re.compile(r"charset\s*=\s*[\"']?([\w.:-]{1,40})", re.IGNORECASE)

Found = tuple[str | None, str]          # a name (of a header, a cookie, a meta tag) and the text


@dataclass
class PageClues:
    """What is on one page. Several sites can end at the same one."""
    found: dict[str, list[Found]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    _tree: LexborHTMLParser | None = None

    def elements(self, selector: str) -> list[tuple[dict[str, str], str]]:
        """The attributes and the text of what a CSS selector finds."""
        if self._tree is None:
            return []
        try:
            nodes = self._tree.css(selector)[:MOST_ELEMENTS]
        except SelectolaxError:         # not a selector: that signature never fits
            return []
        return [({name: value or "" for name, value in node.attributes.items()}, node.text()) for node in nodes]


@dataclass
class SiteClues:
    """Everything a site shows. page: None when there is nothing to look at."""
    found: dict[str, list[Found]]
    page: PageClues | None = None
    notes: list[str] = field(default_factory=list)


def text_of(body: bytes, content_type: str = "") -> str:
    # signatures are nearly all plain ASCII, so only an encoding that isn't built on that really matters
    if body.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return body.decode("utf-16", errors="replace")
    said = CHARSET.search(content_type)
    try:
        return body.decode(said.group(1) if said else "utf-8", errors="replace")
    except (LookupError, UnicodeError):     # no encoding, or none for a page ("hex", "idna")
        return body.decode("utf-8", errors="replace")


def too_deep(html: str) -> bool:
    depth = 0
    for closing, tag in TAG.findall(html):
        if tag.lower() not in FLAT:
            depth = max(0, depth - 1) if closing else depth + 1
            if depth > DEEPEST:
                return True
    return False


def look_at_page(body: bytes, url: str, content_type: str = "") -> PageClues:
    html = text_of(body, content_type)
    clues = PageClues({HTML: [(None, html)]})
    if too_deep(html):
        clues.notes.append(f"its page has tags more than {DEEPEST:,} deep, so it was only looked at as text")
        return clues
    tree = clues._tree = LexborHTMLParser(html)
    scripts = tree.css("script")
    clues.found[SCRIPT] = [(None, absolute(url, node.attributes["src"])) for node in scripts if (node.attributes.get("src") or "").strip()]
    clues.found[INLINE] = [(None, node.text()) for node in scripts if "src" not in node.attributes and node.text().strip()]
    clues.found[STYLE] = [(None, node.text()) for node in tree.css("style")]
    clues.found[META] = [(name.strip().lower(), node.attributes.get("content") or "") for node in tree.css("meta") for name in (node.attributes.get("name"), node.attributes.get("property")) if name]
    readable = tree.clone()
    readable.strip_tags(["script", "style", "template", "noscript"])
    if readable.body is not None:
        clues.found[TEXT] = [(None, " ".join(readable.body.text(separator=" ").split()))]
    return clues


def absolute(url: str, address: str) -> str:
    try:
        return urljoin(url, address.strip())
    except ValueError:                      # "http://[": it stays as it is written
        return address.strip()


def look_at_site(site: WebSite, page: PageClues | None) -> SiteClues:
    clues = SiteClues({HEADER: [(name, value) for name, value in site.headers], COOKIE: [(cookie.partition("=")[0].strip(), cookie) for cookie in site.cookies]})
    if site.firewall is not None:
        # decision TC8: the page is the firewall's
        clues.notes.append(f"{site.firewall} answered in its place: only its headers and cookies were looked at")
        return clues
    clues.found |= {ADDRESS: [(None, site.url)], TITLE: [(None, site.title)] if site.title else [],
                    ICON: [(None, f"{kind}:{value}") for kind, value in (("md5", site.icon_md5), ("mmh3", site.icon_mmh3)) if value is not None]}
    if host_of(site.url) == site.name:      # the certificate is of the address that was asked, and that may have sent on to another server
        clues.found |= {SUBJECT: [(None, site.subject)] if site.subject else [], ISSUER: [(None, site.issuer)] if site.issuer else []}
    if page is not None:
        clues.page = page
        clues.notes += page.notes
    elif site.page is not None:
        clues.notes.append("its page wasn't kept: only the rest was looked at")
    return clues


def host_of(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None
