# The DNS checks for dangling candidates (checkpoint C): is the target still missing, is it the target's own name,
# and is the domain it belongs to registered at all? A few dozen lookups per run, through public resolvers (decision T6),
# each of them through the gate (BifrostDNS).
from Bifrost.BifrostDNS import NOT_SENT, lookup
from Bifrost.BifrostGate import DNS, IN_SCOPE, Gate, Reason, ThirdParty
from Charon.CharonResults import (EXISTS, FAILED, NXDOMAIN, REGISTERED, UNREGISTERED, Candidate, DnsCheck, Finding, Kind)
from Charon.CharonNames import is_own_name, registrable_domain
import asyncio


def in_own_zone(candidate: Candidate, scope: list[str]) -> bool:
    # is the dangling target the target's own name? (the rule lives in CharonNames, shared with the provider matching)
    return is_own_name(candidate.target, candidate, scope)


class DnsChecker:
    """Runs the DNS checks for a list of findings, with at most `concurrency` lookups waiting at once.
    Tests put a stand-in for lookup here, so they never send real queries."""

    def __init__(self, gate: Gate, resolvers: list[str], timeout: float, concurrency: int):
        self.gate, self.resolvers, self.timeout = gate, resolvers, timeout
        self._slots = asyncio.Semaphore(concurrency)    # a lookup takes a slot while it waits for its answer
        self.lookups = 0        # lookups sent, for the summary

    async def ask(self, name: str, rtype: str, reason: Reason) -> str:
        # every resolver in turn, until one answers
        for resolver_ip in self.resolvers:
            async with self._slots:
                self.lookups += 1
                answer = await lookup(self.gate, name, rtype, resolver_ip, self.timeout, reason)
            if answer == NOT_SENT:
                self.lookups -= 1
                return FAILED       # another resolver won't change what the gate says
            if answer != FAILED:
                return answer
        return FAILED

    def _reason(self, name: str, candidate: Candidate) -> Reason:
        # what a dangling name points at is usually somebody else's: the name that led there is why we ask
        return IN_SCOPE if self.gate.why_not(name, DNS) is None else ThirdParty(candidate.name)

    async def check(self, candidate: Candidate) -> DnsCheck:
        own_zone = in_own_zone(candidate, self.gate.rules.scope)
        target = await self.ask(candidate.target, "A", self._reason(candidate.target, candidate))
        domain = registrable_domain(candidate.target)
        domain_status = None
        # only worth asking when the target is gone and someone else could own its domain
        if target == NXDOMAIN and not own_zone and domain is not None:
            answer = await self.ask(domain, "NS", self._reason(domain, candidate))
            domain_status = {NXDOMAIN: UNREGISTERED, EXISTS: REGISTERED, FAILED: FAILED}[answer]
        return DnsCheck(target=target, domain=domain, domain_status=domain_status, own_zone=own_zone)

    async def check_all(self, findings: list[Finding], on_done=None) -> None:
        # fills in finding.dns for the dangling candidates; resolves candidates are left to the HTTP checks.
        # on_done(finding), when given, is called as each one finishes (the display follows the run with it)
        async def one(finding):
            finding.dns = await self.check(finding.candidate)
            if on_done is not None:
                on_done(finding)
        await asyncio.gather(*(one(f) for f in findings if f.candidate.kind in (Kind.DANGLING, Kind.DANGLING_WILDCARD)))

    def run(self, findings: list[Finding], on_done=None) -> None:
        asyncio.run(self.check_all(findings, on_done))
