# What Muninn works with: a name to ask, a website as it answered, and the result of a run. Plain data, no logic, no imports from
# the rest of Yggdrasil, so every other part can use it.
from dataclasses import dataclass, field

# Why a whole run isn't complete
INTERRUPTED = "interrupted"         # asked to stop
STALLED = "stalled"                 # the target stopped answering (decision HP8)


@dataclass(frozen=True)
class Host:
    """A name that exists, and its addresses as Huginn found them: names that share one are on the same server."""
    name: str
    addresses: tuple[str, ...] = ()


@dataclass(frozen=True)
class Hop:
    """A redirect that was followed."""
    url: str
    status: int
    to: str


@dataclass(frozen=True)
class Favicon:
    url: str
    sha256: str
    mmh3: int                       # the number search engines like Shodan know a favicon by
    md5: str | None = None          # and what Recog, a list of known software, knows it by (Kuebiko's decision TC12)


@dataclass(frozen=True)
class CertificateName:
    """A name in scope on a certificate. wildcard: it said "*.name", so it is about what lies below the name."""
    name: str
    wildcard: bool
    valid_from: str | None          # days, like 2026-12-25
    valid_until: str | None


@dataclass(frozen=True)
class Certificate:
    sha256: str
    names: tuple[str, ...] = ()     # as they are on it, in lower case: also what is out of scope
    subject: str = ""
    issuer: str = ""
    valid_from: str | None = None
    valid_until: str | None = None
    self_signed: bool = False
    problem: str | None = None      # why it couldn't be read (further)


@dataclass
class Site:
    """What answered at one address: https://www.example.com/, or http://www.example.com:8080/."""
    name: str
    url: str                                # what was asked first
    status: int | None = None               # of the last answer; None: no answer
    error: str | None = None                # why there is none
    hops: list[Hop] = field(default_factory=list)
    final_url: str | None = None            # where the answer came from, after the redirects
    redirect: str | None = None             # where that answer points on to, when it wasn't followed
    address: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    cookies: list[str] = field(default_factory=list)
    title: str | None = None
    page: str | None = None                 # the sha256 of the page, which is what Fulla calls it
    size: int = 0
    cut: bool = False                       # the page was larger than what was read
    favicon: Favicon | None = None
    certificate: Certificate | None = None  # of the first address, before any redirect
    tls_version: str | None = None
    tls_error: str | None = None            # what is wrong with it
    as_browser: bool = False                # it was asked as a normal browser (Eidolon's decision SH21), and not as ourselves or as the program wants
    firewall: str | None = None             # whose refusal this looks like
    fetched_at: str | None = None           # when that answer was in; None: there was none


@dataclass
class Input:
    path: str
    hosts: list[Host]
    generated_at: str | None = None
    complete: bool = True
    from_store: bool = False                # what the store last knew, not a fresh run


@dataclass
class MuninnResult:
    input: Input
    sites: list[Site]                       # one per address that was asked, answered or not
    certificate_names: list[CertificateName] = field(default_factory=list)
    copies_file: str | None = None          # the list of the copies this run used, next to web.json. The copies themselves are with Fulla
    out_of_scope: int = 0                   # names in the input that were left out
    unchecked: int = 0                      # addresses that weren't asked, or not to the end
    stop_reason: str | None = None

    @property
    def complete(self) -> bool:
        return self.stop_reason is None
