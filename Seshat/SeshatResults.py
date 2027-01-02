# What Seshat finds in a text, and the shape of a run's result. Plain data, no imports from the rest of Yggdrasil.
from dataclasses import dataclass, field

# what a mention is about
NAME = "name"                   # a name by itself, without an address: "static.example.com" in a header or a comment
ADDRESS = "address"
FORM = "form"                   # value: where it sends to
WHATS = (NAME, ADDRESS, FORM)

# how it was mentioned (decision RD2). The first group says that somebody means to go there; each module decides what is strong enough for it
LINK = "link"                   # <a href>, and what else leads a visitor on
REDIRECT = "redirect"           # the answer itself sends on
SENDS = "form"                  # a form sends there
CALL = "call"                   # a script hands it to a function that asks for it
WANTED = "wanted"               # a page really wanted to send something there, and wasn't let (decision RD8)
# a page needs it
FILE = "file"                   # a script, a style, an image, a frame
# it is written down
ROUTE = "route"                 # an address inside an app, which its own script handles: "/orders/:id"
HEADER = "header"               # in a header: what a page may load (Content-Security-Policy), for one
DATA = "data"                   # a value in JSON or XML
COMMENT = "comment"
TEXT = "text"                   # only text that looks like it: also things like "/mXZM5UwlQ=="
FOUND_AS = (LINK, REDIRECT, SENDS, CALL, WANTED, FILE, ROUTE, HEADER, DATA, COMMENT, TEXT)      # the strongest first

HOLE = "{}"                     # stands in an address for a part that is only known when the script runs

INTERRUPTED = "interrupted"     # why a run stopped early


@dataclass(frozen=True)
class Mention:
    what: str                                   # WHATS
    value: str                                  # a whole address, or a name
    found_as: str                               # FOUND_AS
    in_scope: bool | None = None                # None: no scope was given
    method: str | None = None                   # as far as the text says
    parameters: tuple[str, ...] = ()            # their names: of an address, a form, or what is sent along
    written: str | None = None                  # as it stands in the text, when that isn't the value


@dataclass
class Reading:
    """One text at one address, and what it mentions. The same text at two addresses is two of them: "/api" isn't the same place then."""
    url: str
    kind: str                                   # Fulla's: an answer, a finished page, ...
    text: str | None = None                     # the sha256 of the body, which is its name in Fulla; None: there was only a header
    content_type: str = ""
    status: int | None = None
    target_server: bool | None = None           # whether the server it came from is in scope (decision RD4). None: no scope was given
    pages: list[str] = field(default_factory=list)      # the pages that use it, for a script or a style
    first_seen: str = ""                        # of the copies that were read now
    last_seen: str = ""
    cut: bool = False                           # only the first part of the text was kept
    notes: list[str] = field(default_factory=list)      # what couldn't be read, and why
    mentions: list[Mention] = field(default_factory=list)


@dataclass(frozen=True)
class Read:
    """A copy that was read, and how many pages used it then: with another page it has to be read again (decision RD10)."""
    copy: int
    pages: int = 0


@dataclass
class SeshatResult:
    copies: str                                 # the folder of the collection
    readings: list[Reading] = field(default_factory=list)
    read: list[Read] = field(default_factory=list)
    out_of_scope: int = 0                       # copies of visits that are outside the scope now
    unread: int = 0                             # copies a stopped run didn't get to
    stop_reason: str | None = None

    @property
    def complete(self) -> bool:
        return self.stop_reason is None
