# Everything about wildcards: a parent that answers for every name below it, whether that exists or not: with an address, with an alias
# into nothing, or only with "it exists" (an empty wildcard, how some load balancers answer). Which names to ask to find
# one, what their answers say, when an answer for a name is only the wildcard's, and when several wildcards are really one.
# Only rules: who asks, how often and when is up to the resolver (HuginnResolver).
from Huginn.HuginnResults import NameSource, WildcardParent
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
import random
import string
import dns.rdatatype

ADDRESS_TYPES = (dns.rdatatype.RdataType.A, dns.rdatatype.RdataType.AAAA)


# --- finding one ---

@dataclass
class ProbeRound:
    """What one round of wildcard probes (wildcard_probes random names under a parent) found out."""
    ips: set[str]       # every A/AAAA value the probes got; any IP means a wildcard
    answered: bool      # at least one probe got a clean answer: NXDOMAIN, or every type answered
    dangling_targets: set[str] = field(default_factory=set)    # probes that got a dangling CNAME: a wildcard too
    empty: bool = False         # a probe was told that its name exists, with nothing there: a wildcard too, since no name is ever denied


def probe_names(parent: str, probes: int, length: int) -> list[str]:
    # names nobody would have made, so only a wildcard answers for them
    chars = string.ascii_lowercase + string.digits
    return [f"{''.join(random.choices(chars, k=length))}.{parent}" for _ in range(probes)]


async def probe(names: list[str], rtypes: list[dns.rdatatype.RdataType], lookup) -> ProbeRound:
    # one round: every address collected, and whether any probe got a clean answer. lookup(name, rtypes): one name's LookupResult
    ips: set[str] = set()
    dangling_targets: set[str] = set()
    answered = empty = False
    probe_types = [probe_type for probe_type in rtypes if probe_type in ADDRESS_TYPES]
    for name in names:
        result = await lookup(name, probe_types)
        ips |= {record.value for record in result.records if record.rtype in ADDRESS_TYPES}
        # a random name that dangles: the wildcard is a CNAME into a name that doesn't exist
        if result.dangling_target is not None:
            dangling_targets.add(result.dangling_target)
        # NXDOMAIN proves there is no wildcard (a dangling answer is not an NXDOMAIN here, see HuginnLookup). Without it, every type
        # has to be answered: an IPv6-only wildcard answers A with "no answer", so an A answer with a failed AAAA proves nothing
        if result.nxdomain or not result.failed_types:
            answered = True
            # one such answer is enough: a made-up name got it, so it says nothing about any other name
            empty = empty or not (result.nxdomain or result.records or result.dangling_target)
    return ProbeRound(ips=ips, answered=answered, dangling_targets=dangling_targets, empty=empty)


# --- whether a name's answer is only the wildcard's ---

def is_wildcard_answer(ips: set[str], dangling_target: str | None, wildcard: WildcardParent) -> bool:
    # a dangling name is a wildcard answer when it points where the wildcard points; a name with IPs when they all belong to the wildcard;
    # a name with nothing at all when made-up names get that too
    if dangling_target is not None:
        return dangling_target in wildcard.dangling_targets
    return ips.issubset(wildcard.ips) if ips else wildcard.empty


def under_known_wildcard(name: str, wildcards: Mapping[str, WildcardParent]) -> bool:
    # the name's direct parent found a wildcard with its own probes (an unknown parent never did)
    return name.partition(".")[2] in wildcards


def known_wildcard_answer(name: str, source: NameSource, ips: set[str], dangling_target: str | None, wildcards: Mapping[str, WildcardParent], unknown_parents: Collection[str], empty: bool = False) -> bool:
    # a name whose answer is what its parent's known wildcard answers for anything: nothing to confirm. A wildcard never answers
    # for a name that exists, so not for the ones in my own known file; any other name may not exist (decision RV1)
    # empty: it exists and has no record of any type that was asked. With an alias, say, it is a name of its own
    if source == NameSource.INPUT or not (ips or dangling_target is not None or empty):
        return False
    parent = name.partition(".")[2]
    if parent in unknown_parents:
        return False
    wildcard = wildcards.get(parent)
    return wildcard is not None and is_wildcard_answer(ips, dangling_target, wildcard)


def wildcard_could_answer(name: str, unanswered: Collection[dns.rdatatype.RdataType], wildcards: Mapping[str, WildcardParent], empty: bool = False) -> bool:
    # for a name whose addresses are unknown: all the wildcard's addresses are of types that got no answer here. (It answers IPv4
    # only: "no IPv6 address" is what it says too. With an answer for a type the wildcard has, the name is one of its own)
    # empty: nothing came with the answers there were, which is what an empty wildcard says
    wildcard = wildcards.get(name.partition(".")[2])
    if wildcard is not None and wildcard.empty and empty:
        return True
    types = {ADDRESS_TYPES[":" in ip] for ip in wildcard.ips} if wildcard is not None else set()
    return bool(types) and types <= set(unanswered)


# --- one wildcard, seen at several levels ---

def nearest_probed_ancestor(name: str, probed: set[str]) -> str | None:
    # the closest name above name that was probed, skipping the ones that weren't
    ancestor = name
    while "." in ancestor:
        ancestor = ancestor.partition(".")[2]
        if ancestor in probed:
            return ancestor
    return None


def same_wildcard(deeper: WildcardParent, upper: WildcardParent) -> bool:
    # every kind of answer must fit: an IP wildcard and a dangling one are different wildcards, even though an empty set fits anywhere
    return deeper.ips.issubset(upper.ips) and deeper.dangling_targets.issubset(upper.dangling_targets) and deeper.empty <= upper.empty


def merge_wildcards(wildcards: dict[str, WildcardParent], probed: set[str]) -> dict[str, str]:
    """For every wildcard parent: the parent of the entry it belongs to, which is itself or a wildcard higher up.

    A wildcard answers for every name below it that doesn't exist, at any depth, so a parent that doesn't exist
    (account.wild under *.wild) looks like a wildcard of its own when probed. A wildcard parent is merged into its
    nearest probed ancestor when that ancestor is a wildcard and every IP (and dangling target) the deeper probes saw
    is one of its own.
    A probed ancestor that isn't a wildcard exists, and a name that exists blocks the wildcard above it: no merge.
    """
    top: dict[str, str] = {}
    # shallowest first, so a wildcard's ancestors already know where they belong
    for parent in sorted(wildcards, key=lambda name: name.count(".")):
        ancestor = nearest_probed_ancestor(parent, probed)
        # ancestor in top: the nearest probed ancestor is a wildcard (every shallower wildcard is already in top)
        if ancestor is not None and ancestor in top and same_wildcard(wildcards[parent], wildcards[top[ancestor]]):
            top[parent] = top[ancestor]
        else:
            top[parent] = parent
    return top


def collapse_wildcards(wildcards: dict[str, WildcardParent], top: dict[str, str]) -> dict[str, WildcardParent]:
    """Only the top entries, each with the names rejected under every parent merged into it added to its count.
    Run once, at the end: until then every rejection is counted on the name's own parent, so a merge that changes
    later (after the re-probe) never moves a count to the wrong entry."""
    for parent, top_parent in top.items():
        if top_parent != parent:
            wildcards[top_parent].rejected += wildcards[parent].rejected
    return {top_parent: wildcards[top_parent] for top_parent in set(top.values())}
