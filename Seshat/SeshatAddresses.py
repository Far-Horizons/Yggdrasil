# From what stands in a text to what is meant: "/api/x" on https://www.example.com/start is https://www.example.com/api/x. And what has to be said about
# it: is it in scope, which parameters does it have. The same thing that was mentioned in several ways is written down once, in the strongest way.
from Seshat.SeshatFound import Found
from Seshat.SeshatResults import FOUND_AS, HOLE, NAME, Mention
from common.path_scope import PathScope, in_path_scope
from common.scope import STAR, in_scope
from dataclasses import dataclass
from urllib.parse import parse_qsl, urljoin, urlsplit, urlunsplit
import re

SCHEMES = {"http": 80, "https": 443, "ws": 80, "wss": 443}
SPACE = re.compile(r"\s")


@dataclass(frozen=True)
class Scope:
    """scope None: none was given, and then nothing can be said about it."""
    scope: list[str] | None = None
    exclude: list[str] | None = None
    paths: tuple[PathScope, ...] = ()

    def has_name(self, name: str) -> bool | None:
        return None if self.scope is None else in_scope(name, self.scope, self.exclude)

    def has(self, url: str) -> bool | None:
        """Of a whole address, which can have holes: https://{}.example.com/ is in scope when every name below example.com is."""
        if self.scope is None:
            return None
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        name = (parts.hostname or "").rstrip(".")
        if HOLE in name:
            known = name.rpartition(HOLE)[2].partition(".")[2]
            if not known:               # https://{}/: anywhere
                return None
            name = STAR + known
        return in_scope(name, self.scope, self.exclude) and in_path_scope(self.paths, name, parts.path or "/")


def whole(base: str, written: str) -> str | None:
    """None: it leads to no website. Where the beginning is only known when a script runs, {}/orders, it stays as it is."""
    if written.startswith(HOLE):
        return written
    try:
        parts = urlsplit(urljoin(base, written))
        port, host = parts.port, (parts.hostname or "").rstrip(".")
    except ValueError:                  # "http://[", or a port that is no number
        return None
    scheme = parts.scheme.lower()
    if scheme not in SCHEMES or not host:
        return None
    if ":" in host:
        host = f"[{host}]"
    # no fragment: that stays in the browser. And no name and password in front of the server
    return SPACE.sub("%20", urlunsplit((scheme, host if port in (None, SCHEMES[scheme]) else f"{host}:{port}", parts.path or "/", parts.query, "")))


def parameters_of(url: str) -> list[str]:
    try:
        return [name for name, _ in parse_qsl(url.partition("?")[2], keep_blank_values=True, max_num_fields=1_000) if HOLE not in name]
    except ValueError:
        return []


def placed(found: list[Found], url: str, pages: list[str], scope: Scope) -> list[Mention]:
    """url: of the text. pages: the ones that use it, which is what an address in a script is about."""
    mentions: dict[tuple, list[Mention]] = {}
    for one in sorted(found, key=lambda one: FOUND_AS.index(one.found_as)):        # the strongest first
        if one.what == NAME:
            add(mentions, Mention(NAME, one.written, one.found_as, scope.has_name(one.written)))
            continue
        for base in [one.base] if one.base is not None else pages or [url]:
            value = whole(base, one.written)
            if value is not None:
                names = tuple(dict.fromkeys([*parameters_of(value), *one.parameters]))
                add(mentions, Mention(one.what, value, one.found_as, None if value.startswith(HOLE) else scope.has(value), one.method, names, one.written if one.written != value else None))
    return [mention for several in mentions.values() for mention in several]


def add(mentions: dict[tuple, list[Mention]], new: Mention) -> None:
    # the stronger ones are in already: this one only counts when it says more than they do
    there = mentions.setdefault((new.what, new.value), [])
    if not any((new.method is None or new.method == old.method) and set(new.parameters) <= set(old.parameters) for old in there):
        there.append(new)
