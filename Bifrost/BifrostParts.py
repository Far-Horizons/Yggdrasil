# What a page in a browser may load (Eidolon's decisions SH7, SH8, SH9). The browser has no network: every file it wants is asked about here
# first. This is the rule, and nothing else: whose names may be asked is Heimdall's decision, what a visit got and didn't get is Viracocha's to
# keep track of (ViracochaFiles), and Gna gets the files (her decision RQ6).
#
#   at the target (a name in scope)    every file, asked with GET, and the question a browser asks before some calls (OPTIONS). Also outside
#                                      the path scope, as in any visit; never at an excluded path (decision PA4 in commonPathScope)
#   at another company                 only styles, scripts, fonts and images: what is needed to draw the page
#   anywhere                           nothing that sends data: a POST can change something, and nobody is watching
from Bifrost.BifrostChrome import CALL, DOCUMENT, FONT, IMAGE, MEDIA, OTHER, PAGE, PING, SCRIPT, STYLE, about_a_file
from Bifrost.BifrostGate import HTTP, PagePart, Reason
from Bifrost.BifrostHTTP import HttpClient, path_of
from common.scope import in_scope
from dataclasses import dataclass, field
from urllib.parse import urlsplit

DRAWING = (STYLE, SCRIPT, FONT, IMAGE)      # the only kinds another company is asked for
ASKING = ("GET", "OPTIONS")                 # what sends no data

# why a page may not have a file
SENDS_DATA = "sends data"                   # a POST or the like
NOT_ALLOWED = "not allowed"                 # it is at a name, or for something, that isn't asked for

# another company gets these of the browser's headers and no others: no cookies, no keys, nothing a script made up
FOR_OTHERS = ("accept", "accept-language", "origin", "referer", "sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site", "priority")
# and these are ours to say, whoever is asked
OURS = ("host", "user-agent", "accept-encoding", "connection", "content-length")


@dataclass(frozen=True)
class Wanted:
    """A file a page asks for."""
    url: str
    what: str                               # DOCUMENT, STYLE, ...
    method: str = "GET"
    headers: dict[str, str] = field(default_factory=dict)       # the browser's own, its cookies for that site included
    main: bool = False                      # the page itself, or where it sends us: not a frame in it
    data: bytes = field(default=b"", repr=False)     # what it wants to send along
    part: bool = False                      # the browser only gave us a part of that data, or nothing of it


@dataclass(frozen=True)
class Refusal:
    """It isn't asked for."""
    why: str                                # SENDS_DATA or NOT_ALLOWED
    detail: str = ""
    at_target: bool = False                 # it sends data to an address that may be asked for otherwise: what it wanted to send may be kept (Seshat's decision RD12)


@dataclass(frozen=True)
class Permission:
    """It may be asked for: with this reason and these headers, and no others."""
    reason: Reason
    headers: dict[str, str]
    any_certificate: bool                   # at the target the page is what counts; a script of another company with a wrong certificate could be anybody's


def may_load(wanted: Wanted, client: HttpClient, page: str, began: str, outside: bool = True) -> Permission | Refusal:
    """page: the address the visit is at now, which is who asks for the file. began: where the visit began. outside: whether other companies are
    asked at all. It only answers: where a page wants its files from is the page's choice, not a mistake of a module, so nothing is counted or warned about."""
    if not wanted.url.lower().startswith(("http://", "https://")):
        return Refusal(NOT_ALLOWED, "only http and https are asked for")
    gate, name = client.gate, host(wanted.url)
    if wanted.method not in ASKING or wanted.what == PING:
        return Refusal(SENDS_DATA, at_target=at_the_target(wanted.url, client, began))
    if in_scope(name, gate.rules.scope, gate.rules.scope_exclude):
        try:
            path = path_of(wanted.url)
        except ValueError as error:     # a page can ask for anything
            return Refusal(NOT_ALLOWED, f"not an address: {error}")
        reason = client.on_visit(wanted.url, began)
        refused = gate.why_not(name, HTTP, reason, path=path)
        if refused is None and wanted.what == MEDIA:        # a film never ends, and one picture is made of the page
            refused = "films and sound aren't loaded"
        own = {name: value for name, value in wanted.headers.items() if name.lower() not in OURS}
    else:
        reason = PagePart(host(began))
        if not outside:
            return Refusal(NOT_ALLOWED, f"{name} isn't in scope")
        if wanted.what not in DRAWING or wanted.method != "GET":
            return Refusal(NOT_ALLOWED, f"{name} isn't in scope, and only what draws the page comes from elsewhere")
        refused = gate.why_not(name, HTTP, reason)
        own = {name: value for name, value in wanted.headers.items() if name.lower() in FOR_OTHERS}
    if refused is not None:
        return Refusal(NOT_ALLOWED, refused)
    if client.as_browser:       # what a browser adds on the way out: what the file is for, and whose page wants it
        asks_across = "origin" in {name.lower() for name in wanted.headers}
        own = (PAGE if wanted.main else about_a_file(wanted.what, wanted.url, page, asks_across=asks_across)) | own
    return Permission(reason, own, any_certificate=not isinstance(reason, PagePart))


def at_the_target(url: str, client: HttpClient, began: str) -> bool:
    """Whether a visit that began there may ask for this address. Somebody else's servers, and the pages that are out of scope, are no business of ours."""
    try:
        path = path_of(url)
    except ValueError:              # not an address: a page can want anything
        return False
    return client.gate.why_not(host(url), HTTP, client.on_visit(url, began), path=path) is None


def host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").rstrip(".")
    except ValueError:          # "https://[/": nobody's name, so nobody is asked
        return ""
