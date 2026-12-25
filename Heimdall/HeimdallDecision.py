# The decision: may this request leave? A pure function: it looks at the rules and answers, and sends or changes nothing.
# Bifrost, the gate every request goes through, asks it and makes sure that nothing leaves without a yes.
#
# Only requests that have to do with the target are decided here. What Bifrost sends for other reasons (a registry, a check
# of the network) isn't about any target; Bifrost has its own short lists for those (BifrostServices).
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallIO import load_target
from Heimdall.HeimdallTarget import ACTIVE_TESTING, DNS
from common.scope import in_scope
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


def rules_for(config, target: str | None, heimdall: HeimdallConfig | None = None) -> Rules:
    # the rules of a run, from the module's finished config: its scope is the target's already, maybe narrowed with --scope
    # (HeimdallRules), and its headers are the target's and the ones from --header. target: --target NAME|PATH, or None
    own = {"scope": config.scope, "scope_exclude": config.scope_exclude, "headers": list(getattr(config, "headers", None) or [])}
    if target is None:
        return Rules(**own)
    loaded = load_target(target, heimdall)
    return Rules(**own, target=loaded.name, folder=pathlib.Path(loaded.path).parent, allowed=loaded.allowed, rate_limits=dict(loaded.rate_limits))


def why_not(rules: Rules, name: str, kind: str, because_of: str | None = None, testing: bool = False) -> str | None:
    """Why a request about name may not leave, or None when it may.
    kind: how it travels (dns, http, port_scan). testing: it is also part of testing for bugs, which a program can forbid
    separately. because_of: the in-scope name that led to a name of somebody else (Bifrost's decision BF2)."""
    if rules.allowed is not None:
        for needed in (kind, ACTIVE_TESTING) if testing else (kind,):
            if needed not in rules.allowed:
                return f"{rules.target}'s rules don't allow {needed} traffic"
    name = name.lower().rstrip(".")
    if in_scope(name, rules.scope, rules.scope_exclude):
        return None
    if because_of is None:
        return f"{name} isn't in scope"
    # a dangling name's target belongs to somebody else: asking DNS about it is fine, sending it anything else isn't
    if kind != DNS:
        return f"{name} isn't in scope, and only a DNS lookup may be about somebody else's name"
    if not in_scope(because_of.lower().rstrip("."), rules.scope, rules.scope_exclude):
        return f"{name} isn't in scope, and neither is {because_of}, the name that led to it"
    return None


def limits_on(kind: str, testing: bool = False) -> tuple[str, ...]:
    # whose limits a request counts towards (Bifrost's decision BF11): how it travels, always, so that testing for bugs over HTTP can't
    # come on top of a program's HTTP limit; and the limit for testing as well, when it is that
    return (kind, ACTIVE_TESTING) if testing else (kind,)
