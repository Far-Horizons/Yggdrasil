# Whose names are whose: the target's own names, and the first name in a CNAME chain that leaves them. One rule, used by the
# DNS checks (is a dangling target the target's own?) and by the provider matching (which hop is the service?)
from Charon.CharonIO import chain_hops
from Charon.CharonResults import Candidate
from common.domains import is_own_name as own_name
from common.domains import registrable_domain  # noqa: F401  (CharonDNS takes it from here)


def is_own_name(host: str, candidate: Candidate, scope: list[str]) -> bool:
    # decision N2, in common.domains since Argus asks the same question. For a dangling wildcard its parent's domain counts
    return own_name(host, candidate.checked_name(), scope)


def first_outside_hop(candidate: Candidate, scope: list[str]) -> str | None:
    # the first name the CNAME chain leads to outside the target's own names (decision CH1): the resource a takeover would
    # need, typically the customer's name at a service (x.azurestaticapps.net). What comes after it belongs to the service
    # (its load balancers, CDNs, other services it runs on). None when the chain never leaves the target's names.
    # A dangling wildcard has no chain, only its target
    hops = chain_hops(candidate.name, candidate.records) or [candidate.target]
    return next((host for host in hops if not is_own_name(host, candidate, scope)), None)
