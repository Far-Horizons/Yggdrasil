# What the store's answers are made of (MimirQuery): a run, a name, a finding, a website, as they were stored. Plain data, no
# logic beyond one of them, and no imports from the rest of Yggdrasil, so whoever reads the store can use it.
from dataclasses import dataclass

# the statuses that say a name existed in that run; "unverified" may be a wildcard's answer, "failed" says nothing
EXISTED = ("resolved", "no_ip", "dangling")
CONCLUSIVE = (*EXISTED, "gone")     # and the ones that say whether it does


@dataclass(frozen=True)
class Run:
    folder: str                 # the run folder's name, which is also how a run is called
    format: str
    format_version: int
    time: str
    complete: bool | None       # False: the module's run was stopped; None: the file doesn't say (from before 2026-12-22)
    stop_reason: str | None
    input_folder: str | None    # a takeover run: the resolved run it read, when that is known; a technologies or looks run: the web run
    wildcards_checked: bool | None = None       # a resolved run. False: its "no wildcards" says nothing; None: the file doesn't say
    signatures: str | None = None               # a technologies run: what it recognised software by
    model: str | None = None                    # a looks run: what made its fingerprints
    same_look: float | None = None              # a looks run: how far apart two may be to look alike
    reader_version: int | None = None           # a mentions run: another one finds other things in the same text


@dataclass(frozen=True)
class NameState:
    name: str
    status: str                 # in the most recent run that checked it
    time: str                   # when that was
    first_seen: str | None      # the first and last run in which it existed (EXISTED); None: never
    last_seen: str | None
    dangling_target: str | None


@dataclass(frozen=True)
class Sighting:
    run: str
    time: str
    status: str
    source: str | None
    dangling_target: str | None
    records: tuple[tuple[str, str, str], ...]       # (owner, rtype, value), in the order of the file
    failed_types: tuple[str, ...]                   # record types that never got an answer


@dataclass(frozen=True)
class StoredFinding:
    run: str
    time: str
    name: str
    kind: str
    target: str | None
    verdict: str | None
    score: int | None
    verdict_from: str | None
    details: dict               # the rest of the finding, as Charon wrote it

    @property
    def points_at(self) -> str | None:
        # what has to be claimed: the name the verdict's list recognised. Behind it a service can lead somewhere else every
        # time, so `target`, the end of the chain, would make the same finding a new one
        match = (self.details.get("providers") or {}).get(self.verdict_from)
        return match["host"] if match else self.target


@dataclass(frozen=True)
class StoredChange:
    reported: str               # when the report was made
    kind: str
    name: str
    time: str                   # when the run that showed it was made
    details: dict               # the rest of the change, as Argus wrote it


@dataclass(frozen=True)
class Collected:
    """What one outside source said about a name in one run (Vor). It doesn't mean that the name exists."""
    run: str
    time: str
    source: str
    knows_from: str             # "certificates" or "dns"
    wildcard: bool              # it was about "*.name", so not about the name itself
    first_seen: str | None      # days: 2026-12-25
    last_seen: str | None
    valid_until: str | None     # the last day of its certificate


@dataclass(frozen=True)
class StoredSite:
    """What answered at one address in one run (Muninn)."""
    run: str
    time: str
    name: str
    url: str                    # what was asked: https://www.example.com/
    status: int | None          # None: nothing answered
    error: str | None
    final_url: str | None
    redirect: str | None
    title: str | None
    as_browser: bool
    firewall: str | None
    page: str | None            # its name with Fulla, or in an older run's web.pages.zip
    certificate_until: str | None
    details: dict               # the rest, as Muninn wrote it


@dataclass(frozen=True)
class StoredProduct:
    name: str
    versions: tuple[str, ...]
    cpe: str | None
    certainty: int
    shown: bool                 # False: of a kind that says little about security
    details: dict               # its kinds, what implies it, and every sign of it, as Kuebiko wrote them


@dataclass(frozen=True)
class StoredSoftware:
    """What was recognised at one place in one run (Kuebiko)."""
    run: str
    time: str
    name: str
    url: str                    # where the answers came from: https://www.example.com/
    status: int
    firewall: str | None        # who answered in its place
    products: tuple[StoredProduct, ...]     # by name
    details: dict


@dataclass(frozen=True)
class StoredLook:
    """What one place looked like in one run (Eidolon)."""
    run: str
    time: str
    name: str
    url: str                    # where the answers came from: https://www.example.com/
    status: int | None          # None: there was no page
    error: str | None
    picture: str | None         # its name in the run's looks.pictures
    taken_at: str | None
    fingerprint: str | None     # for common.fingerprints; only when it was visited
    finished: bool
    visited: bool               # False: nothing changed, and this is what was known
    details: dict               # the rest, as Eidolon wrote it


@dataclass(frozen=True)
class MentionHistory:
    """In which runs each website mentioned something, for comparing them (Argus). The fields as in StoredMention."""
    what: str
    value: str
    found_as: str
    method: str | None
    parameters: tuple[str, ...]
    seen: dict[str, tuple[str, ...]]        # website -> the runs


@dataclass(frozen=True)
class StoredMention:
    """Something that kept texts mention (Seshat). It doesn't mean that it exists."""
    what: str                   # "address", "form", "name"
    value: str                  # {} stands for a part that is only known when a script runs
    found_as: str               # "link", "call", "text", ...
    method: str | None
    parameters: tuple[str, ...]
    in_scope: bool | None       # None: it can't be told
    first_seen: str             # when a text with it was there for the first and the last time
    last_seen: str
    places: tuple[str, ...]     # the addresses of those texts
    runs: tuple[str, ...]       # the runs that read it, oldest first
