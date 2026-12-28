# The gate: every request asks it before it leaves. It decides nothing about a target itself (Heimdall does) and sends
# nothing itself (BifrostHTTP, BifrostDNS and Huginn's engine do). Per request, whoever sends it:
#   1. asks stops(name, kind, reason), for HTTP with the path of the address too: None means it may leave, a text says why not. Then it isn't sent, and the run goes on (BF5)
#   2. waits for turn(kind, reason): the program's limits, shared with every other process (BF10, BF11), and for HTTP the module's own rate
#   3. for a DNS question: says sending(name, reason), which counts it
# DNS lookups and refusals are recorded here (BifrostRecord), HTTP requests by the client, which knows what came of them.
from Bifrost.BifrostLimit import Limit, SharedLimit, Turns
from Bifrost.BifrostPauses import Pauses
from Bifrost.BifrostRate import FixedRate
from Bifrost.BifrostRecord import Record, record_path
from Bifrost.BifrostServices import Services, why_not_own_check, why_not_own_request
from Heimdall.HeimdallDecision import Rules, limits_on, narrower_limits, why_not
from Heimdall.HeimdallRules import rules_for
from Heimdall.HeimdallTarget import DNS, HTTP       # the kinds of traffic, which modules import from here
from common.text import safe
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import sys

MOST_WARNINGS = 5       # a module with a mistake can be refused a hundred thousand times; the total comes at the end

# Why a request is sent (decision BF2): it is about a name in scope, or one of four other reasons and nothing else
IN_SCOPE = "in scope"
SERVICE = "listed service"
OWN_CHECK = "own check"


@dataclass(frozen=True)
class ThirdParty:
    """A DNS lookup of somebody else's name, and the in-scope name that led to it (a CNAME's owner)."""
    because_of: str

    def __str__(self) -> str:
        return "third party"


@dataclass(frozen=True)
class PagePart:
    """A style, script, font or image that another company has, for drawing the page at an in-scope name (Eidolon's decision SH7). What
    of a page may be asked this way is up to BifrostParts."""
    because_of: str

    def __str__(self) -> str:
        return "part of a page"


@dataclass(frozen=True)
class Visit:
    """What a page loads from sites in scope, and where it sends its visitors on to, outside the path scope: it belongs to the visit that
    began at this name and path, which are in it (decision PA4 in commonPathScope)."""
    name: str
    path: str

    @property
    def because_of(self) -> str:
        return self.name + self.path

    def __str__(self) -> str:
        return "part of a visit"


Reason = str | ThirdParty | PagePart | Visit


def described(reason: Reason) -> dict:
    # a reason as the record writes it
    return {"reason": str(reason)} | ({"because_of": reason.because_of} if isinstance(reason, ThirdParty | PagePart | Visit) else {})


def warn_on_stderr(message: str) -> None:
    print(safe(message), file=sys.stderr)


class Gate:
    def __init__(self, rules: Rules, warn: Callable[[str], None] = warn_on_stderr, record: Record | None = None):
        self.rules, self.warn = rules, warn
        self.record = record if record is not None else Record()
        self.services = Services()
        # one file per kind that is limited, in the target's own folder. Without a target there is no folder, and the limit is this run's alone
        self.limits: dict[str, Limit] = {kind: SharedLimit(rules.folder / "limits" / kind, rate) if rules.folder is not None else FixedRate(rate)
                                         for kind, rate in rules.rate_limits.items()}
        self.narrower: dict[str, SharedLimit] = {}      # and one per website and per part of them, made when it is needed
        self.turns = Turns()
        self.pauses = Pauses(rules.folder / "limits" if rules.folder is not None else None, rules.max_rest)      # servers that asked to be left alone, whoever they said it to
        self.refused = 0
        self._warned: set[str] = set()

    @classmethod
    def for_run(cls, module: str, config, results_path, rules: Rules | None = None, warn: Callable[[str], None] = warn_on_stderr) -> "Gate":
        """The gate of a module's run. rules: from its command line, with the target's (HeimdallRules.rules_for); without
        them the scope in its config is what counts (decision BF4). results_path: the run's output file, which the record
        is kept next to (decision BF13)."""
        rules = rules if rules is not None else rules_for(config, None)
        about = {"module": module, "target": rules.target, "scope": rules.scope, "scope_exclude": rules.scope_exclude or [],
                 "paths": [{"include": list(one.include), "exclude": list(one.exclude)} for one in rules.paths]}
        return cls(rules, warn, Record(record_path(results_path), about))

    def stops(self, name: str, kind: str, reason: Reason = IN_SCOPE, testing: bool = False, https: bool = True, path: str | None = None) -> str | None:
        """Why this request may not leave; None when it may. A refusal is a mistake in the module that asks, so it's warned about.
        path: for HTTP to a site of the target, what is asked for there, as it is sent."""
        # straight to Heimdall for a name in scope: Huginn's engine comes here for every lookup, so it has to be quick
        why = why_not(self.rules, name, kind, None, testing, path=path) if reason == IN_SCOPE else self.why_not(name, kind, reason, testing, https, path)
        if why is not None:
            self.refuse(why, "a mistake in the module that asked", name, kind, reason)
        return why

    def sending(self, name: str, reason: Reason = IN_SCOPE) -> None:
        """A DNS question is about to leave: counted here, after its turn, so that what a stop kept from leaving isn't."""
        # straight on: Huginn's engine comes here for every packet
        self.record.lookup(name, str(reason), reason == OWN_CHECK)

    def why_not(self, name: str, kind: str, reason: Reason = IN_SCOPE, testing: bool = False, https: bool = True, path: str | None = None) -> str | None:
        # only the answer, for asking ahead (a redirect's next stop); nothing is counted
        if reason == IN_SCOPE:
            return why_not(self.rules, name, kind, testing=testing, path=path)
        if isinstance(reason, Visit) and kind == HTTP:
            return why_not(self.rules, name, kind, testing=testing, path=path, visit_of=(reason.name, reason.path))
        if isinstance(reason, ThirdParty):
            return why_not(self.rules, name, kind, because_of=reason.because_of, testing=testing)
        if isinstance(reason, PagePart) and kind == HTTP:
            return why_not(self.rules, name, kind, because_of=reason.because_of, page_part=True, path=path)
        if reason == SERVICE and kind == HTTP:
            return self.services.why_not(name, https)
        if reason == OWN_CHECK and kind == DNS:
            return why_not_own_check(name)
        if reason == OWN_CHECK and kind == HTTP:
            return why_not_own_request(name)
        return f"{reason!r} is no reason to send {kind} traffic to {name}"

    def refuse(self, why: str, meaning: str, name: str, kind: str, reason: Reason) -> None:
        # refused, for whatever reason: never sent, recorded, and said, the same thing only once
        self.refused += 1
        self.record.refusal(why, own_check=reason == OWN_CHECK, kind=kind, name=name, **described(reason))
        if why in self._warned or len(self._warned) >= MOST_WARNINGS:
            return
        self._warned.add(why)
        self.warn(f"warning: not sent: {why} ({meaning})")

    async def turn(self, kind: str, reason: Reason = IN_SCOPE, testing: bool = False) -> None:
        # a program's limit is about its own servers: a registry or a check of the network doesn't count towards it.
        # A third party's name does, as part of what a run asks DNS about this target. For HTTP there is web_turn
        if not self.limits or reason in (SERVICE, OWN_CHECK):
            return
        for limited in limits_on(kind, testing):
            limit = self.limits.get(limited)
            if isinstance(limit, FixedRate):
                await self.turns.wait([limit])
            elif limit is not None:
                await limit.wait()

    async def web_turn(self, name: str, path: str, reason: Reason = IN_SCOPE, testing: bool = False, own: Sequence[FixedRate] = ()) -> None:
        """The turn of a web request: when all the limits it falls under have room (BifrostLimit's Turns). own: the rates of the module itself."""
        limits = []
        # a file of a page at another company doesn't load the program's servers either
        if reason not in (SERVICE, OWN_CHECK) and not isinstance(reason, PagePart):
            limits = [self.limits[limited] for limited in limits_on(HTTP, testing) if limited in self.limits]
            limits += [self._narrower(label, rate) for label, rate in narrower_limits(self.rules, name, path).items()]
        await self.turns.wait([*limits, *own])

    def _narrower(self, label: str, rate: float) -> SharedLimit:
        if label not in self.narrower:
            self.narrower[label] = SharedLimit(self.rules.folder / "limits" / label, rate, keep_open=False)
        return self.narrower[label]

    def close(self) -> None:
        if self.refused > len(self._warned):
            self.warn(f"warning: {self.refused:,} requests weren't sent in total, because the gate refused them")
        for limit in self.limits.values():
            if isinstance(limit, SharedLimit):
                limit.close()
        self.limits = {}
        self.record.close()
