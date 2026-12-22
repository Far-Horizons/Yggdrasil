# What a target is: one bug bounty program's scope and rules, as read from its target file (see HeimdallIO).
# Plain data, no logic beyond answering questions about itself, and no imports from the rest of Yggdrasil.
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


@dataclass
class Target:
    name: str                           # the target folder's name, e.g. "canterbury"
    path: str                           # the target file it came from
    rules_checked: datetime.date        # when the program's rules were last checked against its page
    scope: list[str]                    # cleaned entries: "*.example.com" (every name below it) and "example.com" (only itself), see common.scope
    scope_exclude: list[str]            # cleaned the same way, each inside a scope entry
    allowed: frozenset[str]             # the kinds of traffic the program allows
    platform: str | None = None
    program_url: str | None = None
    ip_ranges: list[str] = field(default_factory=list)          # networks ("192.0.2.0/24"); no module uses them yet
    max_rate: float | None = None                               # requests per second reaching the target; None: no limit stated
    rate_limits: dict[str, float] = field(default_factory=dict)  # per kind, e.g. {"http": 5}; wins over max_rate for that kind
    headers: list[str] = field(default_factory=list)            # "Name: value", sent with every HTTP request
    notes: str = ""

    def rate_limit(self, kind: str) -> float | None:
        # the most requests per second of this kind: its own limit, else the overall one, else none (decision P6)
        return self.rate_limits.get(kind, self.max_rate)

    def allows(self, kind: str) -> bool:
        return kind in self.allowed
