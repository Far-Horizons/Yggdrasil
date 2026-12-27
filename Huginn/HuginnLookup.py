# Asking one name's questions: at the target's own nameservers, through the pool, the trusted resolvers or this machine's own DNS
# servers, and what the answers say together. A pool resolver that fails is no answer about the target, so a trusted one gets the same question (the referee).
# It decides nothing about the name: whether it counts as found, and whether to ask again, is up to the resolver (HuginnResolver).
from Bifrost.BifrostGate import IN_SCOPE, Reason, ThirdParty
from Huginn.HuginnEngine import EngineResult, HuginnEngine, Outcome
from Huginn.HuginnGroups import Group, Groups
from Huginn.HuginnPacer import Pacer
from Huginn.HuginnResolverPool import failure_kind
from Huginn.HuginnResults import DNSRecord
from Huginn.HuginnTrusted import TrustedResolvers
from Huginn.HuginnZones import Once
from dataclasses import dataclass, field, replace
from common.domains import follow
from common.scope import at_or_below
import dns.message
import dns.rdatatype

DIRECT_TRIES = 2            # a name its own nameservers don't answer twice is asked at a trusted resolver: maybe they only don't answer us


@dataclass
class LookupResult:
    nxdomain: bool
    records: list[DNSRecord]
    answered_types: list[dns.rdatatype.RdataType]
    failed_types: list[dns.rdatatype.RdataType]
    dangling_target: str | None = None      # the name is a CNAME chain that ends in this name, which doesn't exist
    claimed_by: set[str] = field(default_factory=set)   # pool resolvers whose answers say the name exists (not the referee's)
    denied_by: str | None = None            # the pool resolver behind a plain NXDOMAIN (not the referee's)
    straight_from_trusted: bool = False     # every type was asked straight at who can be believed: the trusted resolvers, or the zone's own nameservers (no pool, no referee)


class Lookups:
    """engine: what sends the questions. trusted: the trusted resolvers, during a run with a resolver list."""

    def __init__(self, engine: HuginnEngine, rtypes: list[dns.rdatatype.RdataType]):
        self.engine, self.rtypes = engine, rtypes
        self.trusted: TrustedResolvers | None = None
        self.groups: Groups | None = None       # the nameservers that are asked directly, during a run with a resolver list
        self.refereed = 0           # pool failures asked again through the trusted resolvers, this run
        self.followed = Once()      # what a CNAME out of a zone ends in, asked once per run (see _follow)

    def add_records(self, response:dns.message.Message, records: list[DNSRecord]) -> None:
        # names are case-insensitive in DNS, so an owner and a CNAME's or DNAME's target are kept in lower case: a chain
        # written as "MyBucket.s3..." in one record and "mybucket.s3..." in the next is still one chain (chain_end).
        # Other values (an IP, a TXT text) are kept as they are
        for rrset in response.answer:
            record_type = rrset.rdtype
            if record_type == dns.rdatatype.RdataType.RRSIG and record_type not in self.rtypes:
                continue        # the signature some servers send along: nothing about the name
            owner = rrset.name.to_text().rstrip(".").lower()     # no trailing dot: the rest of Yggdrasil expects none
            for rdata in rrset:
                value = rdata.to_text().rstrip(".")
                if record_type in (dns.rdatatype.RdataType.CNAME, dns.rdatatype.RdataType.DNAME):
                    value = value.lower()
                record = DNSRecord(owner=owner, rtype=record_type, value=value)
                if record not in records:
                    records.append(record)

    async def lookup(self, name: str, rtypes: list[dns.rdatatype.RdataType], pacer: Pacer | None = None, attempt: int = 0,
                      trusted: bool = False, again: bool = False, unreachable: bool = False, besides: str | None = None) -> LookupResult:
        # asks the types in order through the engine. pacer None means no pacing, for calls outside a run.
        # besides: a second opinion on what this pool resolver said, so from another network of the pool.
        # attempt: how many times this name failed before, so the engine can send a retry to the next server.
        # Only a first try is judged by the pacers (decision K2): a retry (attempt > 0) or another round for a name that
        # failed before (again: a re-probe, a late trusted check) is counted, but takes no part in their rate decisions;
        # otherwise a broken corner of the zone, retried at the end of a phase, halves the rate down to the minimum
        judge = attempt == 0 and not again
        # unreachable: the name's parent never answered its wildcard probes, so that part of the zone answers nobody. Its
        # failures say nothing about how fast we ask (decision Q1: on canterbury.ac.nz, confirmations into the broken
        # api-uat kept the trusted resolvers between 1 and 8/s); its answers still count
        judge_failures = not unreachable
        records: list[DNSRecord] = []
        answered_types: list[dns.rdatatype.RdataType] = []
        failed_types: list[dns.rdatatype.RdataType] = []
        claimed_by: set[str] = set()    # pool resolvers whose answers say the name exists
        straight = True                 # every type so far went straight to who can be believed
        started_with = None             # the pacer's turn of the question that is out now


        async def another_turn(about: str = name) -> int:
            # every question waits for one, also the same one to another resolver: that reaches the target too. The pacer hears about
            # the last one. about: the name that is asked about, when a CNAME led to another. Returns the turn of the nameservers' group
            nonlocal started_with
            if pacer is not None:
                started_with = await pacer.wait_turn()
            # its own nameservers get the question whoever asks it, so it always waits for their turn. That comes last: what waits
            # after it piles up, and then goes to them all at once (in the rehearsal: 400 in a second instead of 200)
            group = self.groups.of(about) if self.groups is not None else None
            return await group.turn() if group is not None else 0

        for i, rtype in enumerate(rtypes):
            group_turn = await another_turn()
            result, directly = None, self._servers(name) != []
            got_answer = None   # stays None if the lookup is cancelled (the run stopped) or hits a bug: that says nothing about the target
            try:
                pool = self.engine.pool
                if pool is not None and not trusted:
                    pool.refill()
                from_pool = False   # the answer came from a pool resolver (not a trusted one, not the referee)
                if directly and attempt < DIRECT_TRIES:
                    result = await self._ask_nameserver(name, rtype, group_turn, another_turn, records, attempt, judge, judge_failures)
                    directly = result is not None       # otherwise the name is in a part that others have: like any other name
                if result is not None:
                    pass            # its own nameserver said it
                elif self.trusted is not None and (trusted or directly or (pool is not None and not pool.active)):
                    # through the trusted resolvers (probes, re-checks; or everything once the referee has dropped every
                    # resolver in the pool), taking turns among them. (When the pool empties after this check, while the
                    # question waits for the program's limit, the engine calls it a failure and the referee gets it)
                    result = await self.ask_trusted(name, rtype, another_turn, judge=judge, unreachable=unreachable)
                else:
                    straight = False
                    result = await self.engine.query(name, rtype, attempt, besides=besides)
                    from_pool = self.engine.pool is not None
                    if result.outcome in (Outcome.FAILED, Outcome.TIMEOUT) and self.engine.pool is not None and self.trusted is not None:
                        # a pool resolver failed: that alone says nothing about the target. The referee (a trusted resolver)
                        # gets the same question. From here on the lookup is the referee's: its result is used, and it's
                        # what the pacer hears
                        await another_turn()
                        result = await self.referee(name, rtype, another_turn, failed=result, judge=judge, unreachable=unreachable)
                        from_pool = False
                if result.outcome == Outcome.NOERROR:
                    # the name exists: with records of this type, or without (a CNAME elsewhere, or "no such record")
                    got_answer = True
                    if from_pool:
                        claimed_by.add(result.server)
                    self.add_records(response=result.message, records=records)
                    answered_types.append(rtype)
                elif result.outcome == Outcome.NXDOMAIN:
                    got_answer = True
                    if not any(answered != dns.rdatatype.RdataType.CNAME for answered in answered_types):
                        # NXDOMAIN is about the end of the chain: with a CNAME in the answer, the name exists and points at nothing.
                        # (An answered CNAME question doesn't change that: it is about the first step, not about the end)
                        if result.message is not None:
                            self.add_records(response=result.message, records=records)
                        target = self.chain_end(name, records)
                        if target is not None:
                            if from_pool:
                                claimed_by.add(result.server)
                            return LookupResult(nxdomain=False, records=records, answered_types=[], failed_types=[], dangling_target=target,
                                                claimed_by=claimed_by, straight_from_trusted=straight)
                        if answered_types:      # it exists without a CNAME, says the earlier answer
                            answered_types.append(rtype)
                            continue
                        return LookupResult(nxdomain=True, records=[], answered_types=[], failed_types=[],
                                            denied_by=result.server if from_pool else None, straight_from_trusted=straight)
                    answered_types.append(rtype)
                else:
                    # FAILED or TIMEOUT: no information about the name. REFUSED (the gate didn't let it leave) says nothing about
                    # the target either, so the pacer doesn't hear about it
                    got_answer = False if result.outcome != Outcome.REFUSED else None
                    failed_types.append(rtype)
                    if i == 0:
                        break
            finally:
                # runs on every way out of the try, the early NXDOMAIN return included. NXDOMAIN is an answer too
                if pacer is not None and got_answer is not None:
                    # what a nameserver doesn't answer is for the pacer of its group, not for the run's
                    pacer.record(got_answer, started_with, judge=judge and not directly and (got_answer or judge_failures))
        return LookupResult(nxdomain=False, records=records, answered_types=answered_types, failed_types=failed_types,
                            claimed_by=claimed_by, straight_from_trusted=straight)

    def _servers(self, name: str) -> list[str]:
        # the nameservers that can be asked about this name directly, now
        group = self.groups.of(name) if self.groups is not None else None
        return group.servers(self.groups.zones.zone_of(name).name) if group is not None else []

    async def _ask_nameserver(self, name: str, rtype: dns.rdatatype.RdataType, turn: int, another_turn, records: list[DNSRecord],
                              attempt: int, judge: bool, judge_failures: bool) -> EngineResult | None:
        # one question to a nameserver that has the zone itself. None: the name turns out to be in a part that was handed to others, who
        # aren't asked directly. A CNAME to somewhere else goes in records: that the name exists is certain then, whatever comes of the rest
        while True:
            zone, group = self.groups.zones.zone_of(name), self.groups.of(name)
            result = await self.engine.query(name, rtype, server=group.server(zone.name, attempt), direct=True, before_tcp=group.turn)
            answered = result.outcome in (Outcome.NOERROR, Outcome.NXDOMAIN, Outcome.REFERRAL)
            group.record(result, turn, judge=judge and (answered or judge_failures))
            if result.outcome != Outcome.REFERRAL:
                break
            part, nameservers = result.referral
            if part == zone.name or not at_or_below(part, [zone.name]) or not at_or_below(name, [part]):
                return replace(result, outcome=Outcome.FAILED)      # it sends us back up, or somewhere else: it doesn't have this zone
            await self.groups.zones.add(part, nameservers, name)
            if not self._servers(name):
                return None
            turn = await another_turn()
            if not self._servers(name):     # they were given up while this waited
                return None
        elsewhere = self._ends_elsewhere(name, rtype, result, group)
        if not elsewhere:           # nothing more to find out; also for "CNAME .", which leads nowhere on purpose
            return result
        if "\\" in elsewhere:       # odd characters, which Huginn can't ask about: a resolver follows it by itself
            await another_turn()
            return await self.ask_trusted(name, rtype, another_turn, judge=judge, judge_failures=False)
        self.add_records(result.message, records)
        return await self._follow(elsewhere, rtype, name, another_turn, judge)

    def _ends_elsewhere(self, name: str, rtype: dns.rdatatype.RdataType, result: EngineResult, group: Group) -> str | None:
        # a nameserver only knows its own zones: where a CNAME leaves those, its answer stops. The name to go on with, or None when
        # the answer is whole. Its word about the end counts when that is in a zone it has, and it says so (the SOA of that zone)
        if result.message is None or rtype == dns.rdatatype.CNAME:
            return None
        chain: list[DNSRecord] = []
        self.add_records(result.message, chain)
        end = self.chain_end(name, chain)
        if end is None or any(record.owner == end and record.rtype == rtype for record in chain):
            return None
        says_so = any(rrset.rdtype == dns.rdatatype.SOA for rrset in result.message.authority)
        return None if says_so and self.groups.of(end) is group else end

    async def _follow(self, target: str, rtype: dns.rdatatype.RdataType, because_of: str, another_turn, judge: bool) -> EngineResult:
        # where a CNAME to somebody else ends, by the trusted resolvers. One answer per target is enough for a run: below
        # pages.8451.com all 208,000 guesses lead to the same one. Who asks for it meanwhile waits for the same answer
        async def ask() -> EngineResult:
            await another_turn(target)
            return await self.ask_trusted(target, rtype, lambda: another_turn(target), judge=judge, judge_failures=False, reason=ThirdParty(because_of))
        return await self.followed.do((target, rtype), ask, keep=lambda result: result.outcome in (Outcome.NOERROR, Outcome.NXDOMAIN))

    async def stop(self) -> None:
        # the end of a run: nobody waits any more for what is still being asked
        await self.followed.stop()
        if self.groups is not None:
            await self.groups.zones.once.stop()

    async def ask_about_zone(self, pacer: Pacer, name: str, rtype: dns.rdatatype.RdataType, because_of: str, server: str | None = None) -> EngineResult:
        """A question of HuginnZones: at a trusted resolver, or directly at a nameserver, which gets a second chance when a packet is lost."""
        turn = 0

        async def another_turn() -> None:
            nonlocal turn
            turn = await pacer.wait_turn()
            if server is not None and (group := self.groups.at(server)) is not None:        # it has other zones of the target too
                await group.turn()

        for _ in range(DIRECT_TRIES):
            await another_turn()
            if server is None:
                result = await self.ask_trusted(name, rtype, another_turn, judge_failures=False, reason=ThirdParty(because_of))
            else:
                result = await self.engine.query(name, rtype, server=server, reason=ThirdParty(because_of), direct=True)
            pacer.record(result.outcome != Outcome.TIMEOUT, turn, judge=False)
            if server is None or result.outcome != Outcome.TIMEOUT:
                break
        return result

    async def ask_trusted(self, name: str, rtype: dns.rdatatype.RdataType, another_turn, judge: bool = True, judge_failures: bool = True,
                          unreachable: bool = False, reason: Reason = IN_SCOPE) -> EngineResult:
        # one question to the trusted resolvers: whichever can go soonest, at its own pacer's rate. When it fails, another one
        # gets the same question (decision HF: Google once went silent for us, and every question it got counted as "the
        # target doesn't answer"). If that one answers, the first was at fault; if it fails too, it is probably the target,
        # and neither is judged for it. Counted per resolver for the summary, and told to its pacer.
        # another_turn(): waits for the run's pacer, before the second question.
        # judge_failures False: a failure isn't judged when there is nobody to compare with (the pool failed on it as well).
        # unreachable: nobody answers for this part of the zone, so a second question would be wasted, and no failure is judged
        first, first_turn = await self._ask_one(name, rtype, reason)
        if first.outcome == Outcome.REFUSED:
            return first        # never sent, so there is nothing to hold against this resolver, or in its favour
        failed = failure_kind(first) is not None
        if not failed or unreachable or not self.trusted.second_opinions(first.server):
            self.trusted.record(first, first_turn, judge=judge and (not failed or (judge_failures and not unreachable)))
            return first
        await another_turn()
        second, second_turn = await self._ask_one(name, rtype, reason, instead_of=first.server)
        answered = second.outcome != Outcome.REFUSED and failure_kind(second) is None
        self.trusted.record(first, first_turn, judge=judge and answered)
        if second.outcome == Outcome.REFUSED:
            return second
        self.trusted.record(second, second_turn, judge=judge and answered)
        if answered:
            self.trusted.at_fault(first, judge)
        return second

    async def _ask_one(self, name: str, rtype: dns.rdatatype.RdataType, reason: Reason = IN_SCOPE, instead_of: str | None = None) -> tuple[EngineResult, int]:
        server, turn = await self.trusted.take_turn(instead_of)
        return await self.engine.query(name, rtype, server=server, reason=reason), turn

    async def referee(self, name: str, rtype: dns.rdatatype.RdataType, another_turn, failed: EngineResult, judge: bool = True,
                      unreachable: bool = False) -> EngineResult:
        # asks the trusted resolvers what a pool resolver failed to answer (failed). If they answer, the failure was the pool
        # resolver's, and the pool hears so (at_fault); if they fail too, the target (or the way to it) is the likely cause,
        # so that failure isn't judged by the trusted resolver's pacer: two resolvers failing on one name point at the
        # target's zone, not at the trusted resolver (decision K2)
        result = await self.ask_trusted(name, rtype, another_turn, judge=judge, judge_failures=False, unreachable=unreachable)
        self.refereed += 1
        if result.outcome in (Outcome.NOERROR, Outcome.NXDOMAIN):
            self.engine.pool.at_fault(failed)
        return result

    @staticmethod
    def chain_end(name: str, records: list[DNSRecord]) -> str | None:
        # follows the CNAMEs from name (owner -> value) and returns the last value; None if name has no CNAME
        aliases = {record.owner: record.value for record in records if record.rtype == dns.rdatatype.RdataType.CNAME}
        return [name, *follow(name, aliases)][-1] if name in aliases else None
