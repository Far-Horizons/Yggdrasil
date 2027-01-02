# What one kept copy is. Plain data, no imports from the rest of Yggdrasil, so every other part can use it.
from dataclasses import dataclass, field

# What kind of thing it is. Only an answer is ever handed out again (Gna's decision RQ1)
ANSWER = "answer"                       # what a server said to one request
FINISHED_PAGE = "finished page"         # a page after its scripts ran, which no server ever sent
NOT_SENT = "not sent"                   # what a page wanted to send to the target, and never did: method, url and sent say how, and the body is the data (Seshat's decision RD12)
ELSEWHERE = "elsewhere"                 # a text that was never a request to the target: public code, an app. Nothing makes these yet
FROM_BEFORE = "from before"             # an answer from before there was a collection, taken over from an old run folder (Gna's decision RQ19). Less is known about it
KINDS = (ANSWER, FINISHED_PAGE, NOT_SENT, ELSEWHERE, FROM_BEFORE)
SAID_BY_A_SERVER = (ANSWER, FROM_BEFORE)        # what a server once said: for who reads pages, whenever they came. Gna only looks at ANSWER


@dataclass(frozen=True)
class Copy:
    """One answer, and how it was asked. The body itself is kept apart: many copies can have the same one."""
    url: str
    fetched_at: float                   # when it was in, in seconds since 1970
    key: str | None = None              # what makes a request the same as an earlier one, as Gna wrote it. None: it is never handed out
    kind: str = ANSWER
    method: str = "GET"
    status: int | None = None           # None: no answer
    error: str | None = None            # why there is none
    redirect: str | None = None
    headers: dict[str, str] = field(default_factory=dict)       # the answer's, names in lower case, without its cookies
    cookies: list[str] = field(default_factory=list)            # each Set-Cookie header by itself
    encoding: str = "utf-8"
    address: str | None = None          # the server that answered
    tls_version: str | None = None
    tls_error: str | None = None        # what was wrong with its certificate
    certificate: str | None = None      # the sha256 of the certificate, which is kept like a body
    body: str | None = None             # the sha256 of the body; None: it was empty, or there was no answer
    size: int = 0                       # of the body, in bytes
    most: int | None = None             # how much of the body was asked for at most
    cut: bool = False                   # the body isn't all of it
    broken: str | None = None           # why it broke off
    sent: dict[str, str] = field(default_factory=dict)          # the request's headers, as they went out
    reason: str = ""                    # why it was asked, as Bifrost's record calls it
    began: str | None = None            # where the visit began, when it isn't at this address itself
    testing: bool = False               # it was a test for bugs
    account: str | None = None          # who was logged in. Nothing makes these yet
    asked_by: str = ""                  # the module
    whole: bool = True                  # the body was kept. Off: only a note that it was asked
    number: int | None = None           # its place in the collection; None: not in it yet
