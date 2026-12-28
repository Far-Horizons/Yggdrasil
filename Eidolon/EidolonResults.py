# What Eidolon works with: a place where a website answered, as Muninn wrote it down, what it looked like, and the result of a run.
# Plain data, no logic, no imports from the rest of Yggdrasil, so every other part can use it.
from dataclasses import dataclass, field

# What may be missing from a picture, as far as the page itself told (decision SH8). The names are in looks.json too
SENDS = "wants to send data"        # a POST or the like to the target, which is never sent. What it loads that way isn't there
ELSEWHERE = "wants data from another company"
UNSTYLED = "styles or scripts are missing"      # they failed, were too large, or it wanted too many files

# Why a whole run isn't complete
INTERRUPTED = "interrupted"         # asked to stop
STALLED = "stalled"                 # the target stopped answering


@dataclass(frozen=True)
class Place:
    """Where an answer came from, after redirects, and what Muninn saw there."""
    url: str
    name: str
    status: int
    title: str | None = None
    firewall: str | None = None                 # whose refusal Muninn's page looked like
    address: str | None = None                  # names that share one are on the same server
    reached_from: tuple[str, ...] = ()          # the addresses that were asked and ended here
    opened_at: str | None = None                # where the browser begins, when that isn't url: one of reached_from that is in the path scope


@dataclass
class NotGot:
    """A file the page asked for and didn't get (Viracocha's Missing)."""
    url: str
    what: str
    method: str
    why: str
    detail: str = ""


@dataclass
class Look:
    """One place, as it looks."""
    name: str
    url: str
    reached_from: list[str] = field(default_factory=list)
    status: int | None = None                   # what the browser got; None: there was no page
    error: str | None = None                    # and why
    final_url: str | None = None                # where the browser ended up: a page's own script can send it on
    finished: bool = False                      # the page was done; otherwise the time was up, and it is what there was
    picture: str | None = None                  # its file in the pictures folder
    taken_at: str | None = None                 # when that picture was made: an earlier one is kept when nothing changed
    fingerprint: str | None = None              # what it looks like, for comparing (common.fingerprints)
    looked_at: str | None = None                # when it was visited last
    visited: bool = True                        # in this run
    skipped: str | None = None                  # why not
    requests: int = 0                           # files that were asked for
    pings: int = 0                              # statistics it tried to send
    missing: list[NotGot] = field(default_factory=list)
    marks: list[str] = field(default_factory=list)      # why it may not be what a visitor sees: SENDS, ELSEWHERE, UNSTYLED
    as_browser: bool = False                    # it met a normal browser, and not ourselves or what the program wants
    account: str | None = None                  # who was logged in. Nobody yet (decision SH19)
    seen: dict = field(default_factory=dict)    # what Muninn saw there: status, title, firewall


@dataclass(frozen=True)
class Input:
    path: str
    places: list[Place]
    generated_at: str | None = None
    complete: bool = True
    without_page: int = 0                       # addresses that gave no answer, or only send on to somewhere that wasn't read


@dataclass
class EidolonResult:
    input: Input
    looks: list[Look]
    pictures_folder: str | None = None
    model: str | None = None                    # what made the fingerprints. Those of two models can't be compared
    same_look: float = 0.0                      # how far apart two may be to look alike
    out_of_scope: int = 0
    unchecked: int = 0                          # places it didn't get to
    stop_reason: str | None = None
    copies_file: str | None = None              # the list of the copies this run used, next to looks.json. The copies themselves are with Fulla

    @property
    def complete(self) -> bool:
        return self.stop_reason is None
