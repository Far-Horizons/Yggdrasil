# One text in, what it mentions out: the entrance for who has a text already (Sleipnir, later), and what runs inside the box. It knows what kind of
# text it is, and hands it to the reader for that kind.
from Seshat.SeshatData import read_css, read_json, read_unsent, read_xml
from Seshat.SeshatDecoding import decoded
from Seshat.SeshatFound import Found
from Seshat.SeshatPage import read_page
from Seshat.SeshatScript import read_script
from Seshat.SeshatText import search
from dataclasses import dataclass
from urllib.parse import urlsplit
import re

PAGE, SCRIPT, JSON, CSS, XML, PLAIN = "page", "script", "json", "css", "xml", "text"
NOTHING_TO_READ = re.compile(r"(?:image/(?!svg)|font/|audio/|video/|application/(?:font|x-font|pdf|zip|gzip|x-gzip|wasm|vnd\.ms-fontobject|x-shockwave-flash))", re.IGNORECASE)
BY_TYPE = ((re.compile(r"html", re.IGNORECASE), PAGE), (re.compile(r"(?:java|ecma)script", re.IGNORECASE), SCRIPT), (re.compile(r"json", re.IGNORECASE), JSON), (re.compile(r"text/css", re.IGNORECASE), CSS), (re.compile(r"xml", re.IGNORECASE), XML))
BY_END = ((".js", SCRIPT), (".mjs", SCRIPT), (".json", JSON), (".map", JSON), (".css", CSS), (".xml", XML), (".html", PAGE), (".htm", PAGE))
BEGINS_A_PAGE = re.compile(r"\s*(?:<!--.*?-->\s*)*<(?:!doctype\s+html|html|head|body)\b", re.IGNORECASE | re.DOTALL)
BEGINNING = 2_000           # characters that are looked at to see what a text is


@dataclass(frozen=True)
class Text:
    url: str
    body: bytes
    content_type: str = ""
    encoding: str = "utf-8"
    unsent: str | None = None           # it is what a page wanted to send to url, and this is the method


def kind_of(text: Text) -> str | None:
    """None: there is nothing to read in it, like a picture."""
    if NOTHING_TO_READ.match(text.content_type.strip()):
        return None
    start = text.body[:BEGINNING]
    said = next((kind for pattern, kind in BY_TYPE if pattern.search(text.content_type)), None)
    if said is not None and not (said == SCRIPT and start.lstrip()[:1] == b"<"):         # an error page in a script's place
        return said
    if b"\x00" in start and not start.startswith((b"\xff\xfe", b"\xfe\xff")):
        return None
    beginning = decoded(start, text.encoding).lstrip("\ufeff")
    if BEGINS_A_PAGE.match(beginning):
        return PAGE
    if beginning.lstrip().startswith("<?xml"):
        return XML
    try:
        path = urlsplit(text.url).path.lower()
    except ValueError:
        path = ""
    return next((kind for end, kind in BY_END if path.endswith(end)), JSON if beginning.lstrip()[:1] in ("{", "[") else PLAIN)


def read(text: Text, domains: tuple[str, ...]) -> list[Found]:
    """domains: below which names count that stand by themselves, without an address (SeshatText)."""
    if text.unsent is not None:
        return read_unsent(decoded(text.body, text.encoding), text.content_type, text.url, text.unsent)
    kind = kind_of(text)
    if kind is None:
        return []
    body = decoded(text.body, text.encoding).lstrip("\ufeff")
    if kind == PAGE:
        found = read_page(body, text.url, domains, read_script)
    elif kind == SCRIPT:
        found = read_script(body, domains, None, text.url)
    elif kind == JSON:
        found = read_json(body, domains, text.url)
        if found is None:           # not JSON after all, or only the first part of it
            found = search(body, domains, base=text.url, paths=True)
    elif kind == CSS:
        found = read_css(body, domains, text.url)
    elif kind == XML:
        found = read_xml(body, domains, text.url)
    else:
        found = search(body, domains, base=text.url)
    return list(dict.fromkeys(found))


def read_as_text(text: Text, domains: tuple[str, ...]) -> list[Found]:
    """For a text that couldn't be read in a better way: only what looks like something."""
    if text.unsent is not None:             # what it holds stays with Fulla (decision RD12): only where it was for
        return read_unsent("", "", text.url, text.unsent)
    kind = kind_of(text)
    if kind is None:
        return []
    return list(dict.fromkeys(search(decoded(text.body, text.encoding), domains, base=None if kind == SCRIPT else text.url, paths=True)))
