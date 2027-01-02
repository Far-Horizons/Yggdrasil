# May a kept copy be handed out for this request (decision RQ5)? Its key fits and it is recent enough already. What is left is the answer itself:
#   - keeping isn't handing out: a refusal, "too many requests" or a server's own mistake says something about that moment only
#   - it has to be as much of the page as is wanted, and fetched as carefully
#   - Vary: the server says which of a browser's headers it looked at
from Bifrost.BifrostPage import Page
from Fulla.FullaCopy import ANSWER, FINISHED_PAGE, NOT_SENT, Copy
from Gna.GnaRequest import FILES, Request
import dataclasses

ABOUT_THAT_MOMENT = (401, 403, 429)
LOGIN = ("authorization", "cookie")
UNPACKED = "accept-encoding"        # how the answer was packed doesn't matter: it is kept unpacked


def still_true(copy: Copy) -> bool:
    """Whether this answer says something about the page, and not only about the moment it was given."""
    return copy.kind == ANSWER and copy.whole and not copy.testing and copy.status is not None and copy.broken is None and 200 <= copy.status < 500 and copy.status not in ABOUT_THAT_MOMENT


def fits(copy: Copy, request: Request, sent: dict[str, str]) -> bool:
    """Whether this answer is one to this request: also for two that ask at the same moment. sent: all this request's headers (GnaRequest)."""
    if copy.tls_error is not None and not request.any_certificate:
        return False
    if copy.cut and request.most > copy.size:
        return False
    return not varies(copy, sent)


def varies(copy: Copy, sent: dict[str, str]) -> bool:
    # whether the server says that these headers could give another answer than the ones it got
    named = {name.strip().lower() for name in copy.headers.get("vary", "").split(",")} - {"", UNPACKED}
    before = {name.lower(): value for name, value in copy.sent.items()}
    return "*" in named or any(before.get(name) != sent.get(name) for name in named)


def as_copy(page: Page, request: Request, sent: dict[str, str], key: str, now: float, whole: bool, asked_by: str) -> Copy:
    """An answer that just came in, as something to keep. Its body and certificate go along separately. What a login is made of isn't kept: whose it was is enough."""
    kept = {name: value for name, value in sent.items() if name not in LOGIN or request.account is None}
    return Copy(url=page.url, fetched_at=now, key=key, method=request.method, status=page.status, error=page.error, redirect=page.redirect, headers=page.headers, cookies=page.cookies, encoding=page.encoding,
                address=page.address, tls_version=page.tls_version, tls_error=page.tls_error, most=request.most, cut=page.cut, broken=page.broken, size=len(page.body), sent=kept, reason=str(request.reason),
                began=request.began, testing=request.testing, account=request.account, asked_by=asked_by, whole=whole)


def as_finished(url: str, began: str | None, status: int, now: float, cut: bool, asked_by: str) -> Copy:
    """A page as its scripts made it. It has no key: nobody who asks for this address gets it, since no server ever said it."""
    return Copy(url=url, fetched_at=now, kind=FINISHED_PAGE, status=status, headers={"content-type": "text/html"}, cut=cut, reason=FINISHED_PAGE, began=began, asked_by=asked_by)


def as_unsent(url: str, method: str, sent: dict[str, str], began: str | None, now: float, cut: bool, asked_by: str) -> Copy:
    """What a page wanted to send. sent: its headers, as the browser would have sent them."""
    return Copy(url=url, fetched_at=now, kind=NOT_SENT, method=method, sent={name.lower(): value for name, value in sent.items()}, cut=cut, reason=NOT_SENT, began=began, asked_by=asked_by)


def as_page(copy: Copy, body: bytes, certificate: bytes | None, request: Request) -> Page:
    """A kept answer as Bifrost would have given it, with no more of the body than is wanted. A file doesn't bring its cookies along: they belong
    to the visit that it was fetched for, and this visit has its own."""
    return Page(url=copy.url, status=copy.status, error=copy.error, redirect=copy.redirect, body=body[:request.most], encoding=copy.encoding, tls_error=copy.tls_error, address=copy.address, headers=dict(copy.headers),
                cookies=[] if request.what in FILES else list(copy.cookies), certificate=certificate, tls_version=copy.tls_version, cut=copy.cut or len(body) > request.most, broken=copy.broken)


def of_its_own(page: Page) -> Page:
    """The same page for somebody else, who may change it."""
    return dataclasses.replace(page, headers=dict(page.headers), cookies=list(page.cookies))
