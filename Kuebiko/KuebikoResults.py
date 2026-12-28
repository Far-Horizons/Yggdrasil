# What Kuebiko works with: a website as Muninn wrote it down, the software that was recognised on it and why, and the result of a
# run. Plain data, no logic, no imports from the rest of Yggdrasil, so every other part can use it.
from dataclasses import dataclass, field

INTERRUPTED = "interrupted"         # why a run isn't complete: asked to stop

# Where a sign was found. The names are in technologies.json too
HEADER, COOKIE, META, SCRIPT, INLINE, STYLE, ELEMENT, HTML, TEXT, TITLE, ADDRESS, ICON, SUBJECT, ISSUER = PLACES = (
    "header", "cookie", "meta", "script", "inline script", "style", "element", "html", "text", "title", "address", "icon", "certificate subject", "certificate issuer")


@dataclass(frozen=True)
class WebSite:
    """What one address answered, from web.json."""
    name: str                       # the name that was asked
    asked: str                      # the address that was asked: https://www.example.com/
    url: str                        # where the answer came from, after redirects
    status: int
    firewall: str | None = None     # whose refusal it looks like: then the page isn't the site's
    headers: tuple[tuple[str, str], ...] = ()       # names in lower case
    cookies: tuple[str, ...] = ()   # as they were set: "name=value; Path=/"
    title: str | None = None
    page: str | None = None         # its name among the kept pages
    icon_md5: str | None = None
    icon_mmh3: int | None = None
    subject: str | None = None      # of the certificate of the address that was asked
    issuer: str | None = None


@dataclass(frozen=True)
class Sign:
    """One reason to think that some software runs here."""
    where: str                      # one of PLACES
    name: str | None                # which header, cookie, meta tag or element
    found: str                      # what was there, cut short
    source: str                     # the list that knows this sign
    certainty: int = 100


@dataclass
class Product:
    name: str
    versions: list[str] = field(default_factory=list)       # more than one is possible: two copies of jQuery on a page
    cpe: str | None = None          # its name in vulnerability databases, without a version: cpe:2.3:a:f5:nginx
    kinds: list[str] = field(default_factory=list)          # "Web servers", "CMS"
    certainty: int = 100            # percent
    shown: bool = True              # False: of a kind that is written down and not reported (decision TC2)
    implied_by: list[str] = field(default_factory=list)     # software that can't do without it
    signs: list[Sign] = field(default_factory=list)


@dataclass
class Site:
    """One place where answers come from, and what runs there."""
    name: str                       # the host in url
    url: str
    status: int
    reached_from: list[str] = field(default_factory=list)   # the addresses that were asked and ended here
    firewall: str | None = None
    notes: list[str] = field(default_factory=list)          # what couldn't be looked at, and why
    products: list[Product] = field(default_factory=list)


@dataclass(frozen=True)
class ListUsed:
    name: str
    version: str                    # the commit, or for our own list what is in it (a hash)
    date: str | None                # of that version
    signatures: int


@dataclass
class Input:
    path: str
    sites: list[WebSite]
    generated_at: str | None = None
    complete: bool = True
    silent: int = 0                 # addresses that gave no answer, so there is nothing to look at
    pages_path: str | None = None   # before version 2: the file with the kept pages; None: none were kept, or it is gone
    with_fulla: bool = False        # since version 2 the pages are in the target's collection


@dataclass
class KuebikoResult:
    input: Input
    sites: list[Site]
    lists: list[ListUsed]
    signatures: str = ""            # changes when anything that recognises software does: Argus compares it (decision TC11)
    out_of_scope: int = 0           # addresses that were left out
    unchecked: int = 0              # answers a stopped run didn't get to
    stop_reason: str | None = None
    pages: bool = False             # the pages were there to look at

    @property
    def complete(self) -> bool:
        return self.stop_reason is None
