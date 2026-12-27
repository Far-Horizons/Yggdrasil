# Asking one name's questions: through the pool, the trusted resolvers or this machine's own DNS servers, and what the answers say
# together. A pool resolver that fails is no answer about the target, so a trusted one gets the same question (the referee).
# It decides nothing about the name: whether it counts as found, and whether to ask again, is up to the resolver (HuginnResolver).
from Huginn.HuginnEngine import EngineResult, HuginnEngine, Outcome
from Huginn.HuginnPacer import Pacer
from Huginn.HuginnResolverPool import failure_kind
from Huginn.HuginnResults import DNSRecord
from Huginn.HuginnTrusted import TrustedResolvers
from dataclasses import dataclass, field
from common.domains import follow
import dns.message
import dns.rdatatype


@dataclass
class LookupResult:
    nxdomain: bool
    records: list[DNSRecord]
    answered_types: list[dns.rdatatype.RdataType]
    failed_types: list[dns.rdatatype.RdataType]
    dangling_target: str | None = None      # the name is a CNAME chain that ends in this name, which doesn't exist
    claimed_by: set[str] = field(default_factory=set)   # pool resolvers whose answers say the name exists (not the referee's)
    denied_by: str | None = None            # the pool resolver behind a plain NXDOMAIN (not the referee's)
    straight_from_trusted: bool = False     # every type was asked straight through the trusted resolvers (no pool, no referee)


class Lookups:
    """engine: what sends the questions. trusted: the trusted resolvers, during a run with a resolver list."""

    def __init__(self, engine: HuginnEngine, rtypes: list[dns.rdatatype.RdataType]):
        self.engine, self.rtypes = engine, rtypes
        self.trusted: TrustedResolvers | None = None
        self.refereed = 0           # pool failures asked again through the trusted resolvers, this run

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
        straight = True                 # every type so far went straight through the trusted resolvers
        started_with = None             # the pacer's turn of the question that is out now

        async def another_turn() -> None:
            # the same question, to another resolver: it reaches the target too, so it waits for a turn of its own. The pacer
            # hears about the last one
            nonlocal started_with
            if pacer is not None:
                started_with = await pacer.wait_turn()

        for i, rtype in enumerate(rtypes):
            await another_turn()
            got_answer = None   # stays None if the lookup is cancelled (the run stopped) or hits a bug: that says nothing about the target
            try:
                pool = self.engine.pool
                if pool is not None and not trusted:
                    pool.refill()
                from_pool = False   # the answer came from a pool resolver (not a trusted one, not the referee)
                if self.trusted is not None and (trusted or (pool is not None and not pool.active)):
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
                    pacer.record(got_answer, started_with, judge=judge and (got_answer or judge_failures))
        return LookupResult(nxdomain=False, records=records, answered_types=answered_types, failed_types=failed_types,
                            claimed_by=claimed_by, straight_from_trusted=straight)

    async def ask_trusted(self, name: str, rtype: dns.rdatatype.RdataType, another_turn, judge: bool = True, judge_failures: bool = True,
                          unreachable: bool = False) -> EngineResult:
        # one question to the trusted resolvers: whichever can go soonest, at its own pacer's rate. When it fails, another one
        # gets the same question (decision HF: Google once went silent for us, and every question it got counted as "the
        # target doesn't answer"). If that one answers, the first was at fault; if it fails too, it is probably the target,
        # and neither is judged for it. Counted per resolver for the summary, and told to its pacer.
        # another_turn(): waits for the run's pacer, before the second question.
        # judge_failures False: a failure isn't judged when there is nobody to compare with (the pool failed on it as well).
        # unreachable: nobody answers for this part of the zone, so a second question would be wasted, and no failure is judged
        first, first_turn = await self._ask_one(name, rtype)
        if first.outcome == Outcome.REFUSED:
            return first        # never sent, so there is nothing to hold against this resolver, or in its favour
        failed = failure_kind(first) is not None
        if not failed or unreachable or not self.trusted.second_opinions(first.server):
            self.trusted.record(first, first_turn, judge=judge and (not failed or (judge_failures and not unreachable)))
            return first
        await another_turn()
        second, second_turn = await self._ask_one(name, rtype, instead_of=first.server)
        answered = second.outcome != Outcome.REFUSED and failure_kind(second) is None
        self.trusted.record(first, first_turn, judge=judge and answered)
        if second.outcome == Outcome.REFUSED:
            return second
        self.trusted.record(second, second_turn, judge=judge and answered)
        if answered:
            self.trusted.at_fault(first)
        return second

    async def _ask_one(self, name: str, rtype: dns.rdatatype.RdataType, instead_of: str | None = None) -> tuple[EngineResult, int]:
        server, turn = await self.trusted.take_turn(instead_of)
        return await self.engine.query(name, rtype, server=server), turn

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
