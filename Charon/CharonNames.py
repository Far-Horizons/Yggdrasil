# Whose names are whose: the target's own names. One rule, used by the DNS checks (is a dangling target the target's own?) and by
# the provider matching (which hop is the service?)
from Charon.CharonResults import Candidate
from common.domains import is_own_name as own_name
from common.domains import registrable_domain  # noqa: F401  (CharonDNS takes it from here)


def is_own_name(host: str, candidate: Candidate, scope: list[str]) -> bool:
    # decision N2, in common.domains since Argus asks the same question. For a dangling wildcard its parent's domain counts
    return own_name(host, candidate.checked_name(), scope)
