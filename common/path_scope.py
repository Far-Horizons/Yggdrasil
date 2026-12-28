# Which part of a website is in scope. The domain scope (scope.py) says which names may be touched, and this which part of their
# websites. It can only narrow: a name that isn't in the domain scope stays closed whatever is written here.
#
# An entry is a site and a path in one text (decisions PA1, PA2):
#   "shop.example.com/api"    /api on that one site, and everything below it, but not /apis
#   "*.example.com/contact"   the same path on every site below example.com
#   "*/contact"               on every site of the scope
# A star in the path stands for any text: "*/*contact*". A site that no included path is about is open as a whole.
#
# One page can be written in many ways ("/%63ontact", "/a/../contact", "//contact"), and servers don't agree on them. So when in doubt
# an address is out: an exclusion counts when any reading of the address matches it, an inclusion only when all of them do.
from common.scope import covers
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit
import functools
import itertools
import re

EVERY_SITE = "*"
MOST_DECODED = 5        # how many times "%2563" -> "%63" -> "c" is undone at most
IN_A_PATH = "/:@!$&'()*+,;=~"       # what an address may have in its path as it is


def split_path_entry(entry: str) -> tuple[str, str]:
    # "shop.example.com/api" -> ("shop.example.com", "/api")
    site, slash, path = entry.partition("/")
    return site, slash + path


def name_and_path(url: str) -> tuple[str, str]:
    """What an address in a results file is about: "https://Shop.example.com:8443/api?x=1" -> ("shop.example.com", "/api?x=1")."""
    parts = urlsplit(url)
    return (parts.hostname or "").rstrip("."), (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def about_site(site: str, name: str) -> bool:
    return site == EVERY_SITE or covers(site, name)


def path_covers(pattern: str, path: str) -> bool:
    # the pattern has to end where the path does, or at a slash: "/api" covers "/api/users", not "/apis".
    # Looked for part by part instead of with a regular expression: a long address could keep one of those busy for hours
    if pattern == "/":
        return True
    first, *others = pattern.split("*")
    if not path.startswith(first):
        return False
    at = len(first)
    if not others:
        return path[at:at + 1] in ("", "/")
    for part in others[:-1]:
        found = path.find(part, at)
        if found == -1:
            return False
        at = found + len(part)
    last = others[-1]
    while (found := path.find(last, at)) != -1:
        end = found + len(last)
        if path[end:end + 1] in ("", "/"):
            return True
        at = found + 1
    return False


def decoded(path: str) -> str:
    # "%2563ontact" -> "/contact": some servers undo the encoding more than once
    for _ in range(MOST_DECODED):
        once = unquote(path)
        if once == path:
            break
        path = once
    return path


def without_dots(path: str) -> str:
    # "/a/../contact/." -> "/contact"
    kept = []
    for part in path.split("/")[1:]:
        if part == "..":
            del kept[-1:]
        elif part != ".":
            kept.append(part)
    return "/" + "/".join(kept)


def without_extras(path: str) -> str:
    # "/contact;session=1/x. " -> "/contact/x": Java servers ignore what is behind a ";", Windows servers a dot or a space at the end.
    # "/a/..;/contact" is a known way around a rule: "..;" is ".." to the server behind it
    names = [part.partition(";")[0] for part in path.split("/")]
    return "/".join(name if name in (".", "..") else name.rstrip(". ") for name in names)


@functools.lru_cache(maxsize=10_000)        # the gate asks about the same address several times
def readings(path: str) -> frozenset[str]:
    """Every way a server could read the path of an address. path: as it is sent, with or without the "?..." behind it."""
    path = re.split(r"[?#]", path, maxsplit=1)[0] or "/"
    # an encoded slash is a slash to one server and a letter to the next
    letter = unquote(re.sub(r"%(2f|5c)", r"%25\1", path, flags=re.IGNORECASE))
    found = set()
    for text in {letter, unquote(path), decoded(path)}:
        text = text.replace("\\", "/")
        for one in {text, re.sub("/+", "/", text)}:
            for more, last in itertools.product((one, without_extras(one)), (str, without_dots)):
                read = last(more)
                found.add(read.rstrip("/") or "/")
    return frozenset(found)


@dataclass(frozen=True)
class PathScope:
    """The path rules from one place: the target file, or the flags of a run. Entries as path_settings cleans them."""
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    def excluded_by(self, name: str, path: str) -> str | None:
        """The entry that closes this address, or None."""
        ways = {way.lower() for way in readings(path)}
        for entry in self.exclude:
            site, pattern = split_path_entry(entry)
            if about_site(site, name) and any(path_covers(pattern.lower(), way) for way in ways):
                return entry
        return None

    def included(self, name: str) -> list[str]:
        """The paths that are opened on this site; none: all of it is."""
        return [path for site, path in map(split_path_entry, self.include) if about_site(site, name)]

    def opens(self, name: str, path: str) -> bool:
        patterns = self.included(name)
        return not patterns or all(any(path_covers(pattern, way) for pattern in patterns) for way in readings(path))


# With a target there can be rules from two places, and an address needs a yes from both: a flag can only narrow (decision PA10)

def path_excluded_by(rules: tuple[PathScope, ...], name: str, path: str) -> str | None:
    return next((entry for one in rules if (entry := one.excluded_by(name, path)) is not None), None)


def in_path_scope(rules: tuple[PathScope, ...], name: str, path: str) -> bool:
    return path_excluded_by(rules, name, path) is None and all(one.opens(name, path) for one in rules)


def start_paths(rules: tuple[PathScope, ...], name: str) -> list[str]:
    """Where to begin on a site, as an address writes it (decision PA3): every path that is opened there, or the front page when it is open
    as a whole. Empty when there is nowhere to begin: the front page is excluded, or every path has a star in it."""
    opened = dict.fromkeys(path for one in rules for path in one.included(name)) or ["/"]
    paths = [quote(path, safe=IN_A_PATH) for path in opened if "*" not in path]
    return [path for path in paths if in_path_scope(rules, name, path)]
