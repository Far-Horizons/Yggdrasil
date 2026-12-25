# Whose names are whose: the target's own names. One rule, used by the DNS checks (is a dangling target the target's own?) and by
# the provider matching (which hop is the service?). And which names a CNAME chain leads through.
from Charon.CharonResults import Candidate, Record
from common.domains import follow
from common.domains import is_own_name as own_name
from common.domains import registrable_domain  # noqa: F401  (CharonDNS takes it from here)


def is_own_name(host: str, candidate: Candidate, scope: list[str]) -> bool:
    # decision N2, in common.domains since Argus asks the same question. For a dangling wildcard its parent's domain counts
    return own_name(host, candidate.checked_name(), scope)


def chain_hops(name: str, records: list[Record]) -> list[str]:
    # the names the CNAMEs lead through from name (owner -> value), in order; empty if name has no CNAME
    return follow(name, {record.owner: record.value for record in records if record.rtype == "CNAME"})


def chain_end(name: str, records: list[Record]) -> str | None:
    # the last name the CNAMEs lead to; None if name has no CNAME
    hops = chain_hops(name, records)
    return hops[-1] if hops else None
