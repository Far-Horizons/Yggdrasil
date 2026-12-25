# The DNS checks (checkpoint C): does the name still lead where Huginn saw it lead, is the end of the chain missing, is that the
# target's own name, and is the domain it belongs to registered at all? A few dozen lookups per run, through public resolvers (decision T6),
# each of them through the gate (BifrostDNS).
from Bifrost.BifrostDNS import NOT_SENT, chain
from Bifrost.BifrostGate import DNS, IN_SCOPE, Gate, Reason, ThirdParty
from Charon.CharonIO import chain_hops
from Charon.CharonResults import (EXISTS, FAILED, NXDOMAIN, REGISTERED, UNREGISTERED, Candidate, DnsCheck, Finding, Kind)
from Charon.CharonNames import is_own_name, registrable_domain
import asyncio
import random
import string


class DnsChecker:
    """Runs the DNS checks for a list of findings, with at most `concurrency` lookups waiting at once.
    Tests put a stand-in for chain here, so they never send real queries."""

    def __init__(self, gate: Gate, resolvers: list[str], timeout: float, concurrency: int):
        self.gate, self.resolvers, self.timeout = gate, resolvers, timeout
        self._slots = asyncio.Semaphore(concurrency)    # a lookup takes a slot while it waits for its answer
        self.lookups = 0        # lookups sent, for the summary

    async def ask(self, name: str, rtype: str, reason: Reason) -> tuple[str, list[str]]:
        # every resolver in turn, until one answers: what it says about the name, and where its CNAMEs lead
        for resolver_ip in self.resolvers:
            async with self._slots:
                self.lookups += 1
                answer, hops = await chain(self.gate, name, rtype, resolver_ip, self.timeout, reason)
            if answer == NOT_SENT:
                self.lookups -= 1
                return FAILED, []       # another resolver won't change what the gate says
            if answer != FAILED:
                return answer, hops
        return FAILED, []

    async def follow(self, candidate: Candidate) -> tuple[str, list[str]]:
        # where the name leads now. A wildcard has no name of its own to ask for, so a made-up one below it stands in
        name = candidate.name
        if candidate.kind == Kind.DANGLING_WILDCARD:
            name = f"{''.join(random.choices(string.ascii_lowercase, k=12))}.{candidate.checked_name()}"
        answer, hops = await self.ask(name, "A", IN_SCOPE)
        if answer != FAILED and not hops:
            # no CNAME: before that counts as "fixed", asked for by name. Not every resolver sends the chain along with a "no"
            _, hops = await self.ask(name, "CNAME", IN_SCOPE)
        return answer, hops

    def _reason(self, name: str, candidate: Candidate) -> Reason:
        # what a dangling name points at is usually somebody else's: the name that led there is why we ask
        return IN_SCOPE if self.gate.why_not(name, DNS) is None else ThirdParty(candidate.name)

    async def check(self, candidate: Candidate, at_service: bool = False) -> DnsCheck:
        # at_service: a provider list knows the target, so it is never the target's own (decision RV4)
        own_zone = is_own_name(candidate.target, candidate, self.gate.rules.scope) and not at_service
        domain = registrable_domain(candidate.target)
        answer, hops = await self.follow(candidate)
        changed = self._changed(candidate, answer, hops)
        target = answer
        if changed is None and candidate.kind != Kind.RESOLVES and hops[-1:] != [candidate.target]:
            # no answer for the name, or its chain ends somewhere else for this resolver: what Huginn saw at the end is asked by itself
            target, _ = await self.ask(candidate.target, "A", self._reason(candidate.target, candidate))
        domain_status = None
        # only worth asking when the target is gone and someone else could own its domain
        if changed is None and candidate.kind != Kind.RESOLVES and target == NXDOMAIN and not own_zone and domain is not None:
            registered, _ = await self.ask(domain, "NS", self._reason(domain, candidate))
            domain_status = {NXDOMAIN: UNREGISTERED, EXISTS: REGISTERED, FAILED: FAILED}[registered]
        return DnsCheck(target=target, domain=domain, domain_status=domain_status, own_zone=own_zone, changed=changed,
                        dead=hops[-1] if answer == NXDOMAIN and hops else None)

    @staticmethod
    def _changed(candidate: Candidate, answer: str, hops: list[str]) -> str | None:
        # whether the target changed the record since Huginn's run, and into what
        if answer == FAILED:
            return None         # nobody could tell
        if not hops:
            return "doesn't exist any more" if answer == NXDOMAIN else "has no CNAME any more"
        # only the name's own record: what comes after it is the service's, and differs from one resolver to the next. A wildcard's
        # own record isn't in the file
        before = chain_hops(candidate.name, candidate.records)[:1]
        return f"leads to {hops[0]} now" if before and before != hops[:1] else None

    async def check_all(self, findings: list[Finding], on_done=None) -> None:
        # fills in finding.dns.
        # on_done(finding), when given, is called as each one finishes (the display follows the run with it)
        async def one(finding):
            finding.dns = await self.check(finding.candidate, at_service=bool(finding.matches))
            if on_done is not None:
                on_done(finding)
        await asyncio.gather(*(one(f) for f in findings))

    def run(self, findings: list[Finding], on_done=None) -> None:
        asyncio.run(self.check_all(findings, on_done))
