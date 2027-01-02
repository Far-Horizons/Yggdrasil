# What a module asks Gna for, and what makes two requests the same (decision RQ3). The key says that as a text: Fulla keeps it with the copy, and
# finds the copy back by it without knowing what it means.
#
#   always part of it          the method, the address as it is sent, who we say we are, who is logged in, whether it is a test for bugs, and
#                              every header that isn't a browser's own
#   the cookies                too, except for a file that draws a page (a style, script, font or image) without a login: every visit gets new
#                              cookies, and no visit would ever share a script with another one
#   the browser's own headers  not: they differ per page. What an answer says about them (Vary) is looked at in GnaReuse
#
# What has nothing in it is left out. So a part can be added later (a server that a module picks, say) and the older keys stay right.
from Bifrost.BifrostChrome import DOCUMENT, FONT, IMAGE, SCRIPT, STYLE, USER_AGENT
from Bifrost.BifrostCookies import Chain
from Bifrost.BifrostGate import IN_SCOPE, Reason
from Bifrost.BifrostHTTP import MAX_BODY, HttpClient, as_sent
from dataclasses import dataclass, field
import hashlib
import json

FILES = (STYLE, SCRIPT, FONT, IMAGE)
CHROME = "chrome"
# what a browser says by itself. Origin isn't one of these: an answer can name who may use it (Access-Control-Allow-Origin), and a browser holds to that
BROWSERS_OWN = {"accept", "accept-encoding", "accept-language", "cache-control", "connection", "dnt", "pragma", "priority", "purpose", "referer", "upgrade-insecure-requests", "user-agent"}
BROWSERS_OWN_BEGIN = "sec-"


@dataclass(frozen=True)
class Request:
    """One request, as Bifrost's client takes it. any_certificate, chain, icon_of, testing: see HttpClient.get."""
    url: str
    reason: Reason = IN_SCOPE           # why it is asked: Gna only passes it on to the gate
    began: str | None = None            # where the visit began, when that isn't this address
    method: str = "GET"
    what: str = DOCUMENT                # what a browser would want it for (BifrostChrome)
    headers: dict[str, str] = field(default_factory=dict)
    most: int = MAX_BODY                # the most of the body that is wanted
    any_certificate: bool = False
    chain: Chain | None = None
    icon_of: str | None = None
    testing: bool = False
    part: bool = False                  # a file for a page in a browser, with the browser's own headers and cookies in headers (HttpClient.part)
    account: str | None = None          # who is logged in. Nothing makes these yet
    page: str | None = None             # the page that wants this file: Fulla writes down which pages use a copy. No part of what makes a request the same


def digest(text: str) -> str:
    # short, and a cookie or a key can't be read back from it
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def headers_of(request: Request, client: HttpClient) -> dict[str, str]:
    """Everything this request sends, with its cookies, names in lower case."""
    headers = {name.lower(): value for name, value in client.would_send(request.url, request.reason, request.headers, request.icon_of, request.part).items()}
    cookies = request.chain.header(request.url) if request.chain is not None else None
    return headers | ({"cookie": cookies} if cookies is not None else {})


def key_of(request: Request, sent: dict[str, str]) -> str:
    """sent: headers_of this request."""
    agent = sent.get("user-agent")
    own = {name: value for name, value in sorted(sent.items()) if name != "cookie" and name not in BROWSERS_OWN and not name.startswith(BROWSERS_OWN_BEGIN)}
    cookies = sent.get("cookie") if request.what not in FILES or request.account is not None else None
    parts = {"method": request.method, "url": as_sent(request.url), "as": CHROME if agent == USER_AGENT else agent, "headers": digest(json.dumps(own)) if own else None, "account": request.account, "testing": request.testing,
             "cookies": digest(cookies) if cookies else None}
    return json.dumps({name: value for name, value in parts.items() if value}, separators=(",", ":"))
