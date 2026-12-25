# The one shape every list of signatures is turned into: which clue belongs to which software. The lists each have a format of
# their own (KuebikoWebappanalyzer, KuebikoRecog, KuebikoIcons, KuebikoOwn); everything after them only knows this.
from dataclasses import dataclass, field
import re


@dataclass(frozen=True)
class Clue:
    """Something to look for, in one place (KuebikoResults.PLACES)."""
    where: str
    name: str | None = None         # which header, cookie, meta tag; for an element its CSS selector. None: any
    pattern: str | None = None      # a regular expression; None: being there is enough. For an icon: "md5:..." or "mmh3:..."
    version: str = ""               # the version it gives: "\\1" is the pattern's first group
    certainty: int = 100            # percent; 0: it says nothing by itself, only which version
    attribute: str | None = None    # an element: the attribute the pattern is about. None: its text
    name_pattern: str | None = None # a cookie whose name differs per site: a regular expression for it. Its name is tried as it is, too
    pieces: bool = False            # the pattern is about each word by itself: "Apache/2.4 mod_ssl/2.2"


@dataclass(frozen=True)
class Implied:
    """Software that has to be there as well."""
    product: str
    certainty: int = 100
    version: str = ""


@dataclass(frozen=True)
class Signature:
    product: str
    source: str                             # the list it is from
    clues: tuple[Clue, ...] = ()            # one that fits is enough
    cpe: str | None = None
    kinds: tuple[str, ...] = ()
    implies: tuple[Implied, ...] = ()
    needs: tuple[str, ...] = ()             # only counts when one of these products is there
    needs_kinds: tuple[str, ...] = ()       # or something of one of these kinds
    excludes: tuple[str, ...] = ()          # products that it can't be at the same time


@dataclass
class ReadList:
    """What a list gave. refused: entries that couldn't be read; each costs only itself."""
    signatures: list[Signature] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)


def product_cpe(text: str | None) -> str | None:
    """The product in a CPE, without its version, in one way of writing it: "cpe:/a:apache:http_server:2.4" and
    "cpe:2.3:a:apache:http_server:*:*..." are both "cpe:2.3:a:apache:http_server"."""
    if not isinstance(text, str):
        return None
    parts = re.split(r"(?<!\\):", text.strip().lower())         # a colon in a name is written "\:"
    if parts[0] != "cpe" or len(parts) < 2:
        return None
    parts = [parts[1].removeprefix("/"), *parts[2:]] if parts[1].startswith("/") else parts[2:]
    if len(parts) < 3 or parts[0] not in ("a", "o", "h") or any(part in ("", "*", "-") for part in parts[1:3]):
        return None
    return ":".join(("cpe:2.3", *parts[:3]))
