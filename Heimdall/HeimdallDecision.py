# The decision: may this request leave? A pure function: it looks at the rules and answers, and sends or changes nothing.
# Bifrost, the gate every request goes through, asks it and makes sure that nothing leaves without a yes.
#
# Only requests that have to do with the target are decided here. What Bifrost sends for other reasons (a registry, a check
# of the network) isn't about any target; Bifrost has its own short lists for those (BifrostServices).
from Heimdall.HeimdallTarget import ACTIVE_TESTING, DNS, HTTP
from common.domains import is_own_name, registrable_domain
from common.scope import entry_domain, in_scope, is_excluded
from dataclasses import dataclass, field
import pathlib


@dataclass(frozen=True)
class Rules:
    """What a run may do: the scope it works with, and what the target's file says about its traffic. Without a target there
    is only the scope: every kind of traffic is allowed then, and there are no limits (Bifrost's decision BF4)."""
    scope: list[str]
    scope_exclude: list[str] | None = None
    headers: list[str] = field(default_factory=list)            # sent with every HTTP request to the target
    target: str | None = None                                   # the target's name
    folder: pathlib.Path | None = None                          # the target's folder: the limits shared by all processes are kept there
    allowed: frozenset[str] | None = None                       # the kinds of traffic the program allows; None: no target, so nothing says no
    rate_limits: dict[str, float] = field(default_factory=dict)  # per kind, requests per second

    def __post_init__(self):
        # in_scope reads "no scope" as "everything is in scope", which is the one thing a gate can never assume
        if self.scope is None:
            raise ValueError("a gate needs a scope: without one it couldn't refuse anything")


def why_not(rules: Rules, name: str, kind: str, because_of: str | None = None, testing: bool = False,
            page_part: bool = False) -> str | None:
    """Why a request about name may not leave, or None when it may.
    kind: how it travels (dns, http, port_scan). testing: it is also part of testing for bugs, which a program can forbid
    separately. because_of: the in-scope name that led to a name of somebody else (Bifrost's decision BF2). page_part: it is a file that
    the page at because_of needs to be drawn (Eidolon's decision SH7)."""
    if rules.allowed is not None:
        for needed in (kind, ACTIVE_TESTING) if testing else (kind,):
            if needed not in rules.allowed:
                return f"{rules.target}'s rules don't allow {needed} traffic"
    name = name.lower().rstrip(".")
    if in_scope(name, rules.scope, rules.scope_exclude):
        return None
    if because_of is None:
        return f"{name} isn't in scope"
    # a dangling name's target belongs to somebody else: asking DNS about it is fine, sending it anything else isn't. A font or a
    # script that a page of the target loads from another company is what every visitor's browser asks for
    if kind != DNS and not (page_part and kind == HTTP):
        return f"{name} isn't in scope, and only a DNS lookup may be about somebody else's name"
    if not in_scope(because_of.lower().rstrip("."), rules.scope, rules.scope_exclude):
        return f"{name} isn't in scope, and neither is {because_of}, the name that led to it"
    return why_not_part(rules, name) if page_part else None


def why_not_part(rules: Rules, name: str) -> str | None:
    # a name that isn't in scope: another company's, or one of the target's own that the program left out? Those are exactly the names a
    # scope is about, so they are never asked, also not for a style or an image
    if is_excluded(name, rules.scope_exclude):
        return f"{name} is excluded from the scope"
    if registrable_domain(name) is None:
        return f"{name} says nothing about whose it is"     # an address, for one: it may be the target's
    if any(is_own_name(name, entry_domain(entry), rules.scope) for entry in rules.scope):
        return f"{name} is the target's own, but isn't in scope"
    return None


def limits_on(kind: str, testing: bool = False) -> tuple[str, ...]:
    # whose limits a request counts towards (Bifrost's decision BF11): how it travels, always, so that testing for bugs over HTTP can't
    # come on top of a program's HTTP limit; and the limit for testing as well, when it is that
    return (kind, ACTIVE_TESTING) if testing else (kind,)
