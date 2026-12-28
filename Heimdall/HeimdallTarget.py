# What a target is: one bug bounty program's scope and rules, as read from its target file (see HeimdallIO).
# Plain data, no logic beyond answering questions about itself.
from common.path_scope import PathScope
from dataclasses import dataclass, field
import datetime

# The kinds of traffic a module can send (decision R6a). Each module declares which of these it sends; a target lists
# which are allowed. passive: nothing reaches the target (certificate transparency, archives, registries).
# dns: lookups of the target's names (cache misses at public resolvers reach its nameservers). http: requests to its
# web servers, or to a provider's servers about its names. port_scan, active_testing: later modules.
PASSIVE = "passive"
DNS = "dns"
HTTP = "http"
PORT_SCAN = "port_scan"
ACTIVE_TESTING = "active_testing"
KINDS = (PASSIVE, DNS, HTTP, PORT_SCAN, ACTIVE_TESTING)


@dataclass(frozen=True)
class PartLimit:
    """A limit for parts of websites, which all of them share (decision PA6 in commonPathScope)."""
    parts: PathScope                    # as what it "excludes": that is read the widest, and here too a request counts when in doubt
    rate: float

    def holds(self, name: str, path: str) -> bool:
        return self.parts.excluded_by(name, path) is not None


@dataclass
class Target:
    name: str                           # the target folder's name, e.g. "canterbury"
    path: str                           # the target file it came from
    rules_checked: datetime.date        # when the program's rules were last checked against its page
    scope: list[str]                    # cleaned entries: "*.example.com" (every name below it) and "example.com" (only itself), see common.scope
    scope_exclude: list[str]            # cleaned the same way, each inside a scope entry
    allowed: frozenset[str]             # the kinds of traffic the program allows
    paths: PathScope = PathScope()      # which parts of its websites are open or closed (common.path_scope); empty: all of every site in scope
    platform: str | None = None
    program_url: str | None = None
    ip_ranges: list[str] = field(default_factory=list)          # networks ("192.0.2.0/24"); no module uses them yet
    rate_limits: dict[str, float] = field(default_factory=dict)  # requests per second, per kind, e.g. {"http": 5}; a kind that isn't here has no limit
    http_per_website: float | None = None                       # and for each website by itself, a name with all its ports
    http_parts: tuple[PartLimit, ...] = ()                      # and for parts of them
    headers: list[str] = field(default_factory=list)            # "Name: value", sent with every HTTP request
    notes: str = ""

    def rate_limit(self, kind: str) -> float | None:
        # the most requests per second of this kind; None: the program states no limit for it (decision P6, Bifrost's BF11)
        return self.rate_limits.get(kind)

    def allows(self, kind: str) -> bool:
        return kind in self.allowed
