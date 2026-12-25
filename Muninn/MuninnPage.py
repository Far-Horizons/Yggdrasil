# What a page says about itself: its title and its icon. Only the top of a page is looked at, which is where both are, and which
# keeps a page that was made to choke a reader harmless (measured: under 0.05 s for the worst 64 KB tried).
from html.parser import HTMLParser
import codecs
import re

TOP = 64 * 1024             # how much of a page is looked at
LONGEST_TITLE = 300
CHARSET = re.compile(rb"charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:-]{1,40})", re.IGNORECASE)


class Top(HTMLParser):
    """The first title and the first icon."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title: str | None = None
        self.icon: str | None = None
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        about = {name: value or "" for name, value in attrs}
        if tag == "title" and self.title is None:
            self._in_title, self.title = True, ""
        elif tag == "link" and self.icon is None and "icon" in about.get("rel", "").lower().split() and about.get("href", "").strip():
            self.icon = about["href"].strip()

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def text_of(body: bytes, encoding: str, content_type: str = "") -> str:
    # what the server says about the encoding goes first; without that, what the page itself says
    said = CHARSET.search(body[:1024]) if "charset" not in content_type.lower() else None
    if said is not None:
        try:
            encoding = codecs.lookup(said.group(1).decode()).name
        except LookupError:
            pass
    try:
        return body.decode(encoding, errors="replace")
    except (LookupError, UnicodeError):         # a name of something that isn't a text encoding ("hex"), or not for a page ("idna")
        return body.decode("utf-8", errors="replace")


def plain(text: str) -> str:
    # on one line, without anything a terminal would act on: the text comes from outside
    return "".join(character for character in " ".join(text.split()) if character.isprintable())


def read(body: bytes, encoding: str = "utf-8", content_type: str = "") -> tuple[str | None, str | None]:
    """The title and the icon's address as the page writes it; None for what it doesn't have."""
    top = Top()
    top.feed(text_of(body[:TOP], encoding, content_type))
    title = plain(top.title or "")[:LONGEST_TITLE]
    return title or None, top.icon
