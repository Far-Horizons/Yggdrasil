# What Vor works with: a name as a source gave it, what became of each source, and the result of a run. Plain data and the
# rules for merging it, no imports from the rest of Yggdrasil, so every other part can use it.
from dataclasses import dataclass, field

# what a source knows names from
CERTIFICATES = "certificates"       # certificate logs: the name was on a certificate
DNS_DATA = "dns"                    # somebody saw the name in DNS

# How asking a source ended
DONE = "done"                       # everything it has
PARTIAL = "partial"                 # some of it: a limit, or an error after the first answers
FAILED = "failed"                   # nothing
SKIPPED = "skipped"                 # not asked: it needs a key, and there is none
CUT_OFF = "cut off"                 # the run was stopped while it was being asked

# Why a whole run isn't complete
INTERRUPTED = "interrupted"         # asked to stop
STALLED = "stalled"                 # no source answered (decision CO9)


@dataclass(frozen=True)
class Hit:
    """One name as a source gave it, uncleaned ("*.Dev.example.com"). Days are texts like 2026-12-25, which sort as days."""
    name: str
    first_seen: str | None = None
    last_seen: str | None = None
    valid_until: str | None = None      # the last day of its certificate


@dataclass
class Sighting:
    """What one source says about one name, over everything it gave. wildcard: it was about "*.name", so about what is below the
    name and not about the name itself; the two are kept apart, since only a certificate for the name itself says it is in use."""
    source: str
    wildcard: bool
    first_seen: str | None = None
    last_seen: str | None = None
    valid_until: str | None = None

    def add(self, hit: Hit) -> None:
        # the widest span: the earliest first day, the latest last one
        self.first_seen = min(filter(None, (self.first_seen, hit.first_seen)), default=None)
        self.last_seen = max(filter(None, (self.last_seen, hit.last_seen)), default=None)
        self.valid_until = max(filter(None, (self.valid_until, hit.valid_until)), default=None)


@dataclass
class SourceReport:
    source: str
    knows_from: str                 # CERTIFICATES or DNS_DATA
    outcome: str = CUT_OFF          # what it stays when the run is stopped before the end
    message: str = ""               # why it isn't simply DONE
    requests: int = 0


@dataclass
class Previous:
    """What a next run needs to know about the one before it. scope None: that one didn't say (from before 2026-12-25)."""
    continue_from: dict[str, dict[str, str]] = field(default_factory=dict)
    last_asked: dict[str, dict[str, str]] = field(default_factory=dict)
    scope: list[str] | None = None
    scope_exclude: list[str] = field(default_factory=list)


@dataclass
class VorResult:
    questions: list[str]                                # the domains that were asked about
    sources: list[SourceReport]
    names: dict[str, list[Sighting]]                    # every name in scope, and who knows it
    outside_scope: int = 0                              # different names that were left out: not in scope,
    invalid: int = 0                                    # or not a name a host can have
    continue_from: dict[str, dict[str, str]] = field(default_factory=dict)     # source -> domain -> where its next run goes on (decision CO8)
    last_asked: dict[str, dict[str, str]] = field(default_factory=dict)        # source -> domain -> when it last gave an answer about it
    scope: list[str] = field(default_factory=list)                              # what was in scope: only those names are in `names`
    scope_exclude: list[str] = field(default_factory=list)
    stop_reason: str | None = None

    @property
    def complete(self) -> bool:
        return self.stop_reason is None
