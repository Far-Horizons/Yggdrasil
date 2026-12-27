from common.exit_codes import DONE, STALLED, STOPPED
from dataclasses import dataclass, field
from enum import Enum
import dns.rdatatype


class NameSource(Enum):
    INPUT = "input"            # in the known domains file
    COLLECTED = "collected"    # an outside source (Vor) knew it once: it may be gone, or never have been more than a wildcard's answer
    INFERRED = "inferred"      # a parent of a known domain, added by the harvester
    GENERATED = "generated"    # made by the permutator; the only source a wildcard can reject

# The names somebody said exist: when they don't, that is worth telling ("gone"), so they are followed to the end. Only the ones in the
# known file (INPUT) are trusted to be more than a wildcard's answer (the logic review's decision RV1)
SAID_TO_EXIST = (NameSource.INPUT, NameSource.COLLECTED)

class StopReason(Enum):
    INTERRUPTED = "interrupted"    # Ctrl-C or kill (SIGINT / SIGTERM)
    STALLED = "stalled"            # the target stopped answering, even at the minimum rate

@dataclass(frozen=True)
class DNSRecord:
    owner: str
    rtype: dns.rdatatype.RdataType
    value: str   # an IP for A/AAAA, a target name for CNAME/DNAME

@dataclass
class FailedQuery:
    name: str
    source: NameSource
    rtype: dns.rdatatype.RdataType
    fails: int

@dataclass
class ResolvedDomain:
    name: str
    source: NameSource
    records: list[DNSRecord]

@dataclass
class DanglingDomain:
    """A name whose CNAME chain ends in a name that doesn't exist: a subdomain-takeover candidate."""
    name: str
    source: NameSource
    records: list[DNSRecord]    # the CNAME chain
    target: str                 # the end of the chain, which doesn't exist

@dataclass
class WildcardParent:
    name: str
    ips: set[str]   # every IP seen across all probes
    rejected: int   # how many candidates were dropped because of it
    dangling_targets: set[str] = field(default_factory=set)    # a wildcard CNAME into a name that doesn't exist: where it points
    empty: bool = False     # every name below it seems to exist, with nothing there: there, only a name with a record is found

@dataclass(frozen=True)
class Lie:
    """A pool resolver's claim the trusted resolvers contradicted (decision P1: recorded, to see who lies)."""
    server: str
    name: str
    claim: str      # "exists" or "doesn't exist"


@dataclass
class ResolverResult:
    resolved: list[ResolvedDomain]
    exist_without_ip: list[ResolvedDomain]
    wildcards: dict[str, WildcardParent]
    failed: list[FailedQuery]
    complete: bool = True                   # False when the run was stopped before every name was checked
    stop_reason: StopReason | None = None
    unchecked: int = 0                      # names never finished because the run stopped
    unknown_parents: set[str] = field(default_factory=set)    # parents whose wildcard probes never got an answer
    dangling: list[DanglingDomain] = field(default_factory=list)
    gone: list[str] = field(default_factory=list)   # known and collected names that don't exist (confirmed by the trusted resolvers, when there's a pool)
    unverified: list[ResolvedDomain] = field(default_factory=list)  # real or a wildcard's answer, can't tell: a name under an unknown parent, or a collected or inferred one that only got the wildcard's answer
    wildcards_checked: bool = False         # every parent was probed for a wildcard; without it, "no wildcards" says nothing
    liars: list[Lie] = field(default_factory=list)  # every claim a pool resolver made that the trusted resolvers contradicted


# the exit code a run ends with: 0 when it checked everything, otherwise why it stopped (130 is the usual code for Ctrl-C)
EXIT_CODES = {None: DONE, StopReason.STALLED: STALLED, StopReason.INTERRUPTED: STOPPED}
