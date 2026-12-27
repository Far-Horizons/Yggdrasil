# A run of Huginn: which of these names exist? The run goes through its phases (checking the pool, probing for wildcards, the names
# level by level, what is left for the trusted resolvers), and follows every name from its first question to its place in the results.
# What it uses is apart: one lookup (HuginnLookup), who has the zone a name is in (HuginnZones) and how fast those are asked
# (HuginnGroups), the rules for wildcards (HuginnWildcards), which
# guesses are worth asking (HuginnBranches), what the trusted resolvers think
# of the pool (HuginnClaims), and how it is all told (HuginnReport).
from dataclasses import dataclass, field
from Huginn.HuginnBranches import Branches, Level, denied_above, names_above
from Huginn.HuginnClaims import Claims
from Huginn.HuginnConfig import HuginnConfig
from Huginn.HuginnEngine import HuginnEngine
from Huginn.HuginnGroups import Group, Groups, Lane, Lanes
from Huginn.HuginnLookup import LookupResult, Lookups
from Huginn.HuginnPacer import Pacer
from Huginn.HuginnReport import Progress, RunReport, describe_moment, failed_names
from Huginn.HuginnResolverList import file_age_days, load_resolver_list
from Huginn.HuginnResolverPool import ResolverPool, split_by_networks
from Huginn.HuginnResults import SAID_TO_EXIST, NameSource, DNSRecord, FailedQuery, ResolvedDomain, DanglingDomain, WildcardParent, ResolverResult, StopReason
from Huginn.HuginnTrusted import TrustedResolvers
from Huginn.HuginnZones import Once, Zones
from Huginn.HuginnWildcards import ADDRESS_TYPES, ProbeRound, collapse_wildcards, known_wildcard_answer, merge_wildcards, probe, probe_names, under_known_wildcard, wildcard_could_answer
from collections.abc import Iterable, Mapping
from common.console import format_duration
from common.display import EVENTS, make_display
from common.instructions import STOP, Instructions
from Bifrost.BifrostGate import DNS, OWN_CHECK, Gate
from Bifrost.BifrostNetworkCheck import require_network
from common.domains import parse_domain
from common.scope import at_or_below, entry_domain, in_scope
from functools import partial
import asyncio
import ipaddress
import signal
import time
import dns.rdatatype

FEED_AHEAD_MIN = 1_000      # the name phase keeps twice the lookups in flight waiting in its queue, and at least this many
NETWORKS_EVERY = 60.0       # how often the event log says which networks of public resolvers left questions unanswered (seconds)
FEED_INTERVAL = 0.01        # how often the feeder tops the queue up again (seconds)


class RunStop:
    """Whether, and why, a run has to stop early. Set by Ctrl-C, SIGTERM or a stall; the first reason counts."""

    def __init__(self):
        self.reason: StopReason | None = None
        self.event = asyncio.Event()

    def request(self, reason: StopReason) -> None:
        if self.reason is None:
            self.reason = reason
            self.event.set()


@dataclass
class _QueryCount:
    lookups: int = 0        # stands in for the pacer's count on the canary checks' status line (they aren't paced)
    unanswered: int = 0     # not counted for the canaries: their status line shows how many passed instead


@dataclass
class PendingParent:
    name: str
    failed_rounds: int = 0      # rounds in which every probe failed (timeout, SERVFAIL)
    finished: bool = False      # has an outcome: wildcard, no wildcard, or unknown
    retry_at: float = 0.0       # not before this time (the resolver's clock): the cool-down after a failed round
    again: bool = False         # a re-probe: every round failed before, so no round is judged by the pacers (decision K2)


@dataclass
class PendingName:
    name: str
    remaining_types: dict[dns.rdatatype.RdataType, int] # dict key is record type, value is how many times it has failed
    records: list[DNSRecord]
    given_up: dict[dns.rdatatype.RdataType, int]
    source: NameSource
    answered: bool = False
    end_answered: bool = False      # ... by a type that follows the CNAMEs to the end (all but CNAME itself), so the chain ends somewhere
    dangling_target: str | None = None
    last_round: bool = False # if the first type repeatedly fails (NoNameservers, Timeout) the other types all get 1 try if they have not been tried yet
    retry_at: float = 0.0       # not before this time (the resolver's clock): the cool-down after a failed attempt
    confirming: bool = False    # asked through the trusted resolvers, to confirm what the pool said (see _conclude)
    claimed_records: list[DNSRecord] = field(default_factory=list)  # what the pool answered, kept for unverified
    vouched_by: set[str] = field(default_factory=set)    # pool resolvers whose answers say this name exists
    pool_claim: bool | None = None  # confirming: the pool said it exists (True) or doesn't (False); None: no claim to judge
    claimed_by: set[str] = field(default_factory=set)    # confirming: the pool resolvers behind that claim
    wildcard_check: bool = False    # confirming a pool NXDOMAIN for a name right under a known wildcard (see _conclude_not_found)
    again: bool = False         # a late trusted check: it failed before, so no lookup is judged by the pacers (decision K2)
    only_trusted: bool = True   # every round so far went straight through the trusted resolvers (the pool was empty)
    second_opinion_on: str | None = None    # the pool resolver that said this name doesn't exist, when another one is asked about it (see _conclude_not_found)
    done: bool = False          # has its place in the results (or is dropped): set by the worker

class HuginnResolver:
    def __init__(self, config: HuginnConfig, gate: Gate | None = None):
        self.config = config
        # every lookup asks the gate (Bifrost). A run hands over its own, with the target's rules and the record; without one
        # the scope in the config is what counts
        self.gate = gate if gate is not None else Gate.for_run("Huginn", config, results_path=None)
        # the engine sends the queries: with a resolver list through a pool of them (built per run, see _prepare_pool),
        # without one to this machine's DNS servers, in their order
        self.pool_servers: list[str] | None = None
        self.skipped_resolver_lines = 0
        self.excluded_resolvers: list[str] = []     # on the list, but in pool_exclude_networks
        if self.config.resolvers_path is not None:
            listed, self.skipped_resolver_lines = load_resolver_list(self.config.resolvers_path)
            # resolvers in pool_exclude_networks never enter the pool, so they get no canary checks either (decision P2 A)
            self.pool_servers, self.excluded_resolvers = split_by_networks(listed, self.config.pool_exclude_networks)
            if not self.pool_servers and self.excluded_resolvers:
                raise ValueError(f"every resolver in resolvers_path ({self.config.resolvers_path!r}) is in pool_exclude_networks; "
                                 f"pass --pool-exclude-networks with nothing after it to use them anyway")
            if not self.pool_servers:
                raise ValueError(f"resolvers_path ({self.config.resolvers_path!r}) holds no resolver IP addresses")
            engine = HuginnEngine(self.gate, self.pool_servers, timeout=self.config.resolver_timeout)
        else:
            engine = HuginnEngine.from_system(self.gate, timeout=self.config.resolver_timeout)
        self.rtypes = [dns.rdatatype.from_text(rtype_string) for rtype_string in self.config.resolver_rtypes]
        self.lookups = Lookups(engine, self.rtypes)
        self.claims = Claims(self._event)           # what the trusted resolvers think of what the pool said
        self.report = RunReport(self.config, self.lookups, self.claims, len(self.pool_servers) if self.pool_servers is not None else None, len(self.excluded_resolvers))
        self.display = None                         # the run's display, during a run (see _event)
        self.branches: Branches | None = None       # the guesses of this run that wait for another one, when those below a missing name are skipped
        self.denied_by_mistake: list[str] = []      # guesses that were said not to exist, with something below them that does
        self.denied: set[str] = set()               # the known names this run found not to exist, for the safety check on that rule
        self.clock = time.monotonic     # for the run's timers and the retry cool-downs; tests swap it for a fake clock
        self.ignore_unreachable = True      # failures below a silent parent aren't judged: decided per run, after the probes (decision RV2)
        self.on_the_internet = lambda address: ipaddress.ip_address(address).is_global      # only those are asked directly; tests have their own
        self.retry_cooldown = self.config.retry_cooldown    # tests set it to 0, so a retry doesn't make them wait

    # the engine and the trusted resolvers belong to the lookups; a run prepares them, and looks at them now and then
    @property
    def engine(self) -> HuginnEngine:
        return self.lookups.engine

    @engine.setter
    def engine(self, engine: HuginnEngine) -> None:
        self.lookups.engine = engine

    @property
    def trusted(self) -> TrustedResolvers | None:
        return self.lookups.trusted

    @trusted.setter
    def trusted(self, trusted: TrustedResolvers | None) -> None:
        self.lookups.trusted = trusted

    def resolve_all(self, generated: Iterable[str], input_names: Iterable[str] = (), inferred_names: Iterable[str] = (), collected_names: Iterable[str] = ()) -> ResolverResult:
        return asyncio.run(self._resolve_all_async(generated, input_names, inferred_names, collected_names))

    async def _resolve_all_async(self, generated: Iterable[str], input_names: Iterable[str] = (), inferred_names: Iterable[str] = (), collected_names: Iterable[str] = ()) -> ResolverResult:
        results = ResolverResult(resolved=[], exist_without_ip=[], wildcards={}, failed=[])
        # every name is resolved once; if it was passed in more than one group, the strongest counts: input, collected, inferred, generated
        sources: dict[str, NameSource] = {}
        for name in generated:
            sources[name] = NameSource.GENERATED
        for name in inferred_names:
            sources[name] = NameSource.INFERRED
        for name in collected_names:
            sources[name] = NameSource.COLLECTED
        for name in input_names:
            sources[name] = NameSource.INPUT
        self._check_scope(sources)
        display = make_display(self.config.output, self.config.verbose, self.config.silent)
        started = self.clock()
        self.lookups.refereed, self.lookups.followed = 0, Once()
        self.claims.start_over()
        self.display = display      # for events from deep inside the run (_event); put away at the end

        def elapsed() -> str:
            return format_duration(self.clock() - started)

        stop = RunStop()

        def on_stall(message: str) -> None:
            display.error(message + "; stopping and saving what was found so far")
            stop.request(StopReason.STALLED)

        # one pacer for the whole run: probes and names share the same rate
        pacer = Pacer(max_rate=self.config.resolver_rate, min_rate=self.config.resolver_min_rate, report=lambda message: display.event("rate", message), on_stall=on_stall,
                      **self.config.pacer_settings())
        display.set_title(self.report.title(len(sources)))
        display.set_panels(lambda: self.report.panels(pacer, results))
        restore_signals = self._catch_stop_signals(stop, display)
        warn, self.gate.warn = self.gate.warn, display.error        # while the dashboard has the screen
        try:
            return await self._run_phases(sources, results, pacer, stop, display, elapsed)
        finally:
            display.close()     # the dashboard gives the terminal back, also after an error
            self.gate.warn = warn
            restore_signals()
            await self.lookups.stop()
            self.engine.pool = None
            self.trusted = self.lookups.groups = None
            self.display = None
            self.branches, self.denied, self.denied_by_mistake = None, set(), []
            await self.engine.close()

    def _catch_stop_signals(self, stop: RunStop, display):
        # Ctrl-C (SIGINT) and kill (SIGTERM) stop the run cleanly instead of killing it, so what was found is kept.
        # Returns a function that puts the previous handlers back.
        loop = asyncio.get_running_loop()
        previous = {}

        def interrupted() -> None:
            display.error("interrupted: stopping and saving what was found so far")
            stop.request(StopReason.INTERRUPTED)

        if self.config.output == EVENTS:
            # run by a program: it says stop on stdin, and is gone when stdin closes (common.instructions). Its thread may
            # still be there when this loop is not any more: then there's nothing left to stop
            def instructed() -> None:
                try:
                    loop.call_soon_threadsafe(interrupted)
                except RuntimeError:
                    pass
            Instructions({STOP: instructed}, problem=display.error)

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                handler = signal.getsignal(sig)
                loop.add_signal_handler(sig, interrupted)
                previous[sig] = handler
            except (NotImplementedError, RuntimeError, ValueError):
                pass    # signals can't be caught here (e.g. not in the main thread): Ctrl-C works as it normally does

        def restore() -> None:
            for sig, handler in previous.items():
                loop.remove_signal_handler(sig)
                signal.signal(sig, handler)
        return restore

    async def _run_phases(self, sources: dict[str, NameSource], results: ResolverResult, pacer: Pacer, stop: RunStop,
                          display, elapsed) -> ResolverResult:
        phases: list[tuple[str, Progress]] = []     # the phases that ran, in order, for the summary line
        pacer.context = lambda: describe_moment(phases)     # rate changes say in which phase, when and how far they happened
        if self.pool_servers is not None:
            # without a resolver list this machine's own DNS servers are asked, whoever they are: nothing to check
            if self.config.network_check:
                await require_network({DNS}, self.config.trusted_resolvers, display, self.gate)
            await self._prepare_pool(display, stop, phases)
            if self.config.ask_nameservers and self.trusted is not None:        # a stop during the checks leaves none
                await self._find_nameservers(sources, pacer, display, phases, stop)
        probed: set[str] = set()                        # every parent checked for a wildcard so far
        top: dict[str, str] = {}                        # every wildcard parent -> the parent of the entry it belongs to
        wildcard_for: dict[str, WildcardParent] = {}    # the same, pointing at the entry itself
        held: list[PendingName] = []                    # generated names with an IP under an unknown parent, decided after the re-probe
        # with a pool: known names the pool and the referee couldn't answer for, tried once more through the trusted resolvers
        # at the end; and every confirmation started (the pool's answer, its confirmation), for a run that stops before it's done
        late_checks: list[PendingName] | None = [] if self.trusted is not None else None
        awaiting: list[tuple[PendingName, PendingName]] = []
        names_checked = 0

        async def probe_parents(to_probe: list[str], label: str) -> None:
            nonlocal top, wildcard_for
            if not self.config.wildcard_detection or stop.reason is not None:   # a run stopped during the resolver checks goes no further
                return
            if probed and not to_probe:     # a deeper level with nothing new to check
                return
            probed.update(to_probe)
            items = await self._run_probe_phase(sorted(to_probe), probed, "probing parents", label, phases, results, pacer, stop, display)
            # a stop left these without an outcome. Not "no wildcard": then the ones below them would look like wildcards of their own
            results.unknown_parents |= {item.name for item in items if not item.finished}
            results.wildcards_checked = stop.reason is None
            # a silent corner of the zone says nothing about how fast we ask, but when most of it is silent, that may be us: too
            # fast, or blocked. Then its failures count as always: the run slows down, and stalls when that doesn't help
            # Everything below a silent parent is silent too, so a corner counts once, however many parents are in it
            corners = [parent for parent in probed if not self._below_a_silent_parent(parent, results)]
            silent = sum(parent in results.unknown_parents for parent in corners)
            self.ignore_unreachable = len(corners) - silent >= self.config.unreachable_parent_share * len(corners)
            if stop.reason is None and silent and not self.ignore_unreachable:      # after a stop they simply weren't asked
                display.error(f"warning: {silent:,} of the {len(corners):,} parents didn't answer at all: the target may be down, or blocking us")
            # one wildcard seen at several levels becomes one entry; the rest point to it.
            # Unknown parents are left out: nothing is known about them, so they don't block a merge like a name that exists
            top = merge_wildcards(results.wildcards, probed - results.unknown_parents)
            wildcard_for = {parent: results.wildcards[top_parent] for parent, top_parent in top.items()}

        async def resolve_names(names: Mapping[str, NameSource], label: str, status: str = "resolving names") -> None:
            nonlocal names_checked
            if stop.reason is not None:     # a run stopped while probing never starts on the names
                return
            # the queue starts empty: the feeder hands out the names as it drains, so only a few thousand PendingNames are
            # alive at once, however many names there are (each one is ~1 KB; all at once, 5 million names took 5.9 GB)
            name_queue = Lanes(self.lookups.groups)
            feeder = self._feed(name_queue, names)
            name_progress = Progress(total=len(names), pacer=pacer, clock=self.clock)
            phases.append((label, name_progress))

            def describe_resolving() -> str:
                return (f"{status}: {name_progress.count()}, resolved: {len(results.resolved):,}, "
                        f"without IP: {len(results.exist_without_ip):,}, dangling: {len(results.dangling):,}, failed: {failed_names(results):,}, "
                        f"{f'skipped: {branches.skipped:,}, ' if branches is not None and branches.skipped else ''}"
                        f"{self.report.pool_status()}{name_progress.pace()}, {format_duration(name_progress.elapsed())}")

            await self._run_phase(name_queue, self._worker, describe_resolving, name_progress, display, stop, results, pacer,
                                  name_progress, display, wildcard_for, held, late_checks, awaiting, feeder=feeder, label=label,
                                  note=lambda: f"resolved {len(results.resolved):,} · dangling {len(results.dangling):,}")
            # a stop before a confirmation was done: what the pool said can't be trusted on its own. A name the pool said
            # exists was checked (unverified, or the pool's failures). A name the pool said doesn't exist is left unchecked
            # (decision K7): nothing trustworthy is known, and before this it ended up in no list at all
            for pending, confirmation in awaiting:
                if not confirmation.done and confirmation.pool_claim is not False:
                    self._unconfirmed(pending, results)
                    name_progress.done += 1
            names_checked += name_progress.done

        parents = self._parents_to_probe(sources)
        branches = Branches(sources, parents) if self.config.skip_missing_parents else None
        if branches is None or not branches.waiting:
            # no guess is below another guess, or everything is asked anyway: all the names at once
            await probe_parents(list(parents), "wildcard probing")
            await resolve_names(sources, "resolving")
        else:
            self.branches = branches
            await probe_parents(branches.first_parents, "wildcard probing")
            if branches.known:
                await resolve_names({name: sources[name] for name in branches.known}, "known names", "resolving known names")
            level = Level(names=branches.first_level, parents=[])
            # the safety check on skipping (decision HF3): first with the known names, before anything is skipped
            exist = [domain.name for domains in (results.resolved, results.exist_without_ip, results.dangling) for domain in domains]
            if stop.reason is None and await self._target_denies_one_of(denied_above(exist, self.denied), pacer, display):
                left = branches.everything_left()
                level = Level(names=level.names + left.names, parents=left.parents)
            depth, checked = 1, 0
            while level.names and stop.reason is None:
                which = f" {depth}" if depth > 1 else ""
                await probe_parents(level.parents, "wildcard probing" + which)
                await resolve_names(dict.fromkeys(level.names, NameSource.GENERATED), "resolving" + which, "resolving names" + (f", level {depth}" if depth > 1 else ""))
                if stop.reason is not None:
                    break
                # ... and then with what was found below names that were said not to exist
                suspects, checked = self.denied_by_mistake[checked:], len(self.denied_by_mistake)
                broken = await self._target_denies_one_of(suspects, pacer, display)
                level = branches.everything_left() if broken else branches.next_level(level.names)
                depth += 1

        if stop.reason is None and results.unknown_parents:
            # a second chance for the parents nobody answered for, long after their first rounds
            again = sorted(results.unknown_parents)
            probed.update(again)                # one that was denied by mistake wasn't checked before
            results.unknown_parents = set()     # the probe workers add back the ones that fail again
            items = await self._run_probe_phase(again, probed, "re-probing parents", "re-probing", phases, results, pacer, stop, display,
                                                again=True)
            for item in items:
                if not item.finished:           # the run stopped before this parent had an outcome
                    results.unknown_parents.add(item.name)
            top = merge_wildcards(results.wildcards, probed - results.unknown_parents)
            wildcard_for = {parent: results.wildcards[top_parent] for parent, top_parent in top.items()}

        # the held names: rejected, kept, or (parent still unknown, or no re-probe because the run stopped) unverified
        for item in held:
            self._finalize(item=item, results=results, wildcard_for=wildcard_for)
        if late_checks is not None:     # without a pool there is nobody better to ask
            late_checks += [PendingName(name=name, remaining_types={}, records=[], given_up={}, source=NameSource.GENERATED)
                            for name in self.denied_by_mistake]
        if late_checks:
            await self._run_trusted_checks(late_checks, phases, results, pacer, stop, display, wildcard_for)
        results.wildcards = collapse_wildcards(results.wildcards, top)
        results.liars = list(self.claims.lies)
        self.claims.discard_discredited(results, self.engine.pool)

        results.complete = stop.reason is None
        results.stop_reason = stop.reason
        skipped = branches.skipped if branches is not None else 0
        if stop.reason is not None and self.branches is not None and self.branches.waiting:
            results.wildcards_checked = False       # some parents were never checked, and which ones is written down nowhere
        results.unchecked = len(sources) - names_checked - skipped
        headline, lines, sections = self.report.at_the_end(results, phases, len(sources), names_checked, elapsed(),
                                                           skipped, branches.skipped_below if branches is not None else 0)
        display.report(headline, lines, sections)
        return results

    async def _target_denies_one_of(self, suspects: Iterable[str], pacer: Pacer, display) -> bool:
        # suspects: names that were said not to exist, with something below them that does. One pool resolver may have been wrong
        # about one; when the trusted resolvers (or without a pool, the same servers once more) say it too, it is the target's
        # own DNS, and skipping what is below a missing name could hide names that exist
        for name in sorted(suspects):
            result = await self.lookups.lookup(name, self.rtypes[:1], pacer, trusted=self.trusted is not None)
            if result.nxdomain:
                already = f" ({self.branches.skipped:,} were already skipped)" if self.branches.skipped else ""
                display.error(f"warning: the target's DNS says {name} doesn't exist, while something below it does. So from here on every "
                              f"guess is asked, also below names that don't exist{already}")
                return True
        return False

    async def _run_trusted_checks(self, late_checks: list[PendingName], phases: list[tuple[str, Progress]], results: ResolverResult,
                                  pacer: Pacer, stop: RunStop, display, wildcard_for: dict[str, WildcardParent]) -> None:
        # Known names that neither the pool nor the referee could answer for get one more try through the trusted resolvers,
        # minutes after their last one: a temporary problem may be over by now. (Everything the pool did answer was
        # confirmed straight away, see _conclude.) Paced like everything else: it reaches the target too
        items = [PendingName(name=pending.name, remaining_types=dict.fromkeys(self.rtypes, 0), records=[], given_up={},
                             source=pending.source, confirming=True, claimed_records=pending.records, again=True)
                 for pending in late_checks]
        if stop.reason is None:
            queue = Lanes(self.lookups.groups)
            for item in items:
                queue.put_nowait(item)
            progress = Progress(total=len(items), pacer=pacer, clock=self.clock)
            phases.append(("trusted checks", progress))

            def describe() -> str:
                return (f"confirming with trusted resolvers: {progress.count()}, unverified: {len(results.unverified):,}, "
                        f"known names gone: {len(results.gone):,}, {progress.pace()}, {format_duration(progress.elapsed())}")

            await self._run_phase(queue, self._worker, describe, progress, display, stop, results, pacer, progress, display, wildcard_for,
                                  label="trusted checks", note=lambda: f"known names gone {len(results.gone):,}")
        # a stop before a name was tried again: it keeps the pool's failures
        for pending, item in zip(late_checks, items):
            if not item.done:
                self._unconfirmed(pending, results)

    def _unconfirmed(self, pending: PendingName, results: ResolverResult) -> None:
        # a name the trusted resolvers never got to answer: a positive becomes unverified, a known name keeps its failures
        exists = pending.dangling_target is not None or pending.answered
        if exists:
            results.unverified.append(ResolvedDomain(name=pending.name, source=pending.source, records=pending.records))
        for fail, count in pending.given_up.items():
            results.failed.append(FailedQuery(name=pending.name, source=pending.source, rtype=fail, fails=count))

    async def _prepare_pool(self, display, stop: RunStop, phases: list[tuple[str, Progress]]) -> None:
        # the canary checks on every resolver on the list (a phase of its own, with a status line and a timer), then the
        # ones that passed take turns for the rest of the run (until the referee finds one at fault, see HuginnLookup)
        path = self.config.resolvers_path
        if self.skipped_resolver_lines:
            display.info(f"Skipped {self.skipped_resolver_lines:,} lines in {path} that aren't an IP address")
        if self.excluded_resolvers:
            display.info(f"Left out {len(self.excluded_resolvers):,} resolvers in pool_exclude_networks (by default Cloudflare's ranges, "
                         f"where most pool resolvers caught lying were)")
        age = file_age_days(path)
        if age > self.config.resolver_list_stale_days:
            display.error(f"warning: {path} is {age:.0f} days old; public resolver lists go stale quickly, a fresh one finds more")

        pool = ResolverPool(self.pool_servers, self.config.per_resolver_rate,
                            ask=lambda server, name, rtype: self.engine.query(name, rtype, server=server, reason=OWN_CHECK),
                            report=display.info, warn=lambda message: display.error("warning: " + message),
                            canary_in_flight=self.config.canary_in_flight, timeouts_in_a_row=self.config.pool_timeouts_in_a_row,
                            low_share=self.config.pool_low_share, on_drop=self._on_drop,
                            unconfirmed_claims=self.config.pool_unconfirmed_claims, wanted=self.config.resolver_rate,
                            return_after=self.config.retry_cooldown)
        canary_queries = _QueryCount()
        progress = Progress(total=len(self.pool_servers), pacer=canary_queries, clock=self.clock)
        phases.append(("resolver checks", progress))
        passed = 0

        def on_checked(reason: str | None) -> None:
            nonlocal passed
            progress.done += 1
            canary_queries.lookups += 2
            passed += reason is None

        def describe() -> str:
            return (f"checking resolvers: {progress.count()}, passed: {passed:,}, "
                    f"{progress.lookups_per_second():.1f} lookups/s, {format_duration(progress.elapsed())}")

        display.start_phase("resolver checks", progress, describe, note=lambda: f"passed {passed:,}")
        reporter = asyncio.create_task(self._report_progress(display))
        checking = asyncio.create_task(pool.check_all(on_checked))
        stopped = asyncio.create_task(stop.event.wait())
        try:
            await asyncio.wait({checking, stopped}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (reporter, checking, stopped):
                task.cancel()
            await asyncio.gather(reporter, checking, stopped, return_exceptions=True)
            progress.finish()
        display.end_phase()
        if stop.reason is not None:
            return
        failed = f"; failed: {pool.describe_failures()}" if pool.failures else ""
        display.info(f"{pool.passed:,} of {len(self.pool_servers):,} resolvers passed the canary checks{failed}")
        if pool.passed == 0:
            raise RuntimeError(f"none of the {len(self.pool_servers):,} resolvers in {path} passed the canary checks; nothing was sent to the target")
        # what limits the run: the resolvers that passed, each at per_resolver_rate, together below the rate asked for.
        # (A share of failures says little: from a home connection most public lists lose well over half to the canaries)
        capacity = pool.passed * self.config.per_resolver_rate
        if capacity < self.config.resolver_rate:
            display.error(f"warning: the {pool.passed:,} resolvers that passed can carry at most {capacity:,} lookups/s "
                          f"({self.config.per_resolver_rate:,} each), less than resolver_rate ({self.config.resolver_rate:,}); "
                          f"a bigger or fresher list, or a higher per_resolver_rate, would help")
        self.engine.pool = pool
        # the trusted resolvers: probes and re-checks go through them, taking turns at trusted_rate
        # each with its own pacer, from trusted_rate down; their rate changes are printed like the run's
        self.trusted = TrustedResolvers(self.config.trusted_resolvers, self.config.trusted_rate, report=lambda message: display.event("rate", message),
                                        context=lambda: describe_moment(phases), clock=self.clock,
                                        min_rate=self.config.trusted_min_rate, pacer_settings=self.config.pacer_settings(),
                                        faults_in_a_row=self.config.trusted_faults_in_a_row, bench_seconds=self.config.trusted_bench_seconds,
                                        silent_seconds=self.config.resolver_timeout,
                                        event=lambda message: display.event("rate", message))

    async def _find_nameservers(self, names: Iterable[str], pacer: Pacer, display, phases: list[tuple[str, Progress]], stop: RunStop) -> None:
        # which domains of the scope have nameservers of their own: their names are asked there. The trusted resolvers say who they are
        zones = Zones(ask=partial(self.lookups.ask_about_zone, pacer), companies=self.config.dns_companies, public=self.on_the_internet)
        self.lookups.groups = Groups(zones, max_rate=self.config.nameserver_rate, start_rate=self.config.nameserver_start_rate, loss_share=self.config.nameserver_loss_share,
                                     slow_factor=self.config.nameserver_slow_factor, slow_seconds=self.config.nameserver_slow_seconds,
                                     silent_in_a_row=self.config.nameserver_silent_in_a_row, silent_seconds=self.config.nameserver_silent_seconds,
                                     forget_seconds=self.config.nameserver_forget_seconds, speed_up_step=self.config.pacer_speed_up_step, window_seconds=self.config.pacer_window_seconds,
                                     timeout=self.config.resolver_timeout, report=lambda message: display.event("rate", message), context=lambda: describe_moment(phases), clock=self.clock)
        reasons = {domain: next((name for name in names if at_or_below(name, [domain])), None) for domain in map(entry_domain, self.config.scope)}
        looking = {domain: asyncio.create_task(zones.find(domain, because_of)) for domain, because_of in reasons.items() if because_of is not None}    # None: not in this run
        if not looking:
            return
        stopped = asyncio.create_task(stop.event.wait())
        everything = asyncio.gather(*looking.values())
        try:
            await asyncio.wait({everything, stopped}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopped.cancel()
            everything.cancel()
            await asyncio.gather(stopped, everything, return_exceptions=True)
        if stop.reason is not None:
            return
        for domain, task in looking.items():
            zone = task.result()
            if zone is None:
                display.info(f"{domain}: through the resolvers, since nobody could say who its nameservers are")
            elif zone.addresses:
                display.info(f"{domain}: asked at its own nameservers ({', '.join(zone.nameservers)}), {self.config.nameserver_start_rate:g} per second at first and at most {self.config.nameserver_rate:g}")
            else:
                display.info(f"{domain}: through the resolvers ({zone.why})")

    # --- events: what happens during a run, for -v / -vv in the rich style ---

    def _event(self, kind: str, message: str, level: int = 1) -> None:
        # told to the run's display; nothing outside a run (e.g. a single _lookup in a test)
        if self.display is not None:
            self.display.event(kind, message, level)

    def _on_drop(self, server: str, why: str) -> None:
        # the pool dropped a resolver. Lies are told where they're found (HuginnClaims); for the rest: the first drop and
        # every 1,000th with -v, every single one with -vv
        if why == "lied":
            return
        if why == "unconfirmable":
            self._event("lie", f"dropped {server}: {self.config.pool_unconfirmed_claims} claims that names exist, none of which the trusted "
                               f"resolvers could confirm")
            return
        dropped = self.engine.pool.drops if self.engine.pool is not None else 0
        if dropped == 1:
            self._event("pool", f"first pool resolver dropped: {server} ({why}, and the trusted resolvers could answer)")
        elif dropped % 1_000 == 0:
            self._event("pool", f"{dropped:,} pool resolvers dropped so far")
        self._event("pool", f"dropped {server}: {why}, and the trusted resolvers could answer", level=2)

    def _parents_to_probe(self, sources: dict[str, NameSource]) -> set[str]:
        parents: set[str] = set()
        for name in sources:
            # a name with no labels is an exact host of the scope: the names next to it (below its parent) aren't in scope
            parsed_name = parse_domain(name, scope=self.config.scope, exclude=self.config.scope_exclude)
            if parsed_name is None or not parsed_name.labels:
                continue
            parents.add(name.split(".", 1)[1])
        # a probe asks for names below the parent, so those have to be in scope; the parent itself may not be (*.example.com)
        self._check_scope(f"*.{parent}" for parent in parents)
        return parents

    async def _run_probe_phase(self, to_probe: list[str], parents: set[str], status: str, label: str, phases: list[tuple[str, Progress]],
                               results: ResolverResult, pacer: Pacer, stop: RunStop, display, again: bool = False) -> list[PendingParent]:
        # probes to_probe (all parents, or the unknown ones again); parents is every parent of the run, for the merged wildcard count.
        # again: the re-probe, whose parents all failed before (not judged by the pacers). The same goes for a guess that nobody
        # answered for when it was asked itself: a deeper level can consist of little else (a broken corner of the zone), and
        # would look like a target that stopped answering
        failed_before = {failed.name for failed in results.failed}
        items = [PendingParent(name=parent, again=again or parent in failed_before) for parent in to_probe]
        queue = Lanes(self.lookups.groups)
        for item in items:
            queue.put_nowait(item)
        progress = Progress(total=len(items), pacer=pacer, clock=self.clock)
        phases.append((label, progress))

        def describe() -> str:
            merged = len(set(merge_wildcards(results.wildcards, parents - results.unknown_parents).values()))
            unknown = f"unknown parents: {len(results.unknown_parents):,}, " if results.unknown_parents else ""
            return (f"{status}: {progress.count()}, wildcards: {merged:,}, {unknown}"
                    f"{self.report.pool_status()}{progress.pace()}, {format_duration(progress.elapsed())}")

        await self._run_phase(queue, self._probe_worker, describe, progress, display, stop, results, pacer, progress, display,
                              label=label, note=lambda: f"wildcards {len(results.wildcards):,}")
        return items

    async def _run_phase(self, queue: Lanes, worker, describe, progress: Progress, display, stop: RunStop, *worker_args,
                         feeder=None, label: str = "", note=None) -> None:
        # feeder: a coroutine that fills the queue while the workers run (the name phase); without one, it's full already.
        # label and note: the phase's name and a short note (note() -> text) for the dashboard.
        # Every phase starts at the full rate, for the run's pacer and the trusted resolvers' (decision K4)
        progress.pacer.restart()
        if self.trusted is not None:
            self.trusted.restart()
        display.start_phase(label, progress, describe, note=note)
        reporter = asyncio.create_task(self._report_progress(display))
        try:
            await self._run_workers(queue, worker, stop, *worker_args, feeder=feeder)
        finally:
            reporter.cancel()
            progress.finish()
        self._tell_networks()       # what is left of the last minute
        # the final state of the phase stays on screen
        display.end_phase()

    async def _feed(self, queue: Lanes, sources: Mapping[str, NameSource]) -> None:
        # every queue is fed by itself, so a full one doesn't keep the others waiting
        await asyncio.gather(*[self._feed_lane(queue, group, names, sources) for group, names in (await queue.split(sources)).items()])

    async def _feed_lane(self, queue: Lanes, group: Group | None, names: Iterable[str], sources: Mapping[str, NameSource]) -> None:
        # hands out the names in order, a PendingName each, keeping twice the lookups in flight (at least FEED_AHEAD_MIN)
        # waiting in the queue; when that many wait, it looks again every FEED_INTERVAL. Retries go to the same queue, from
        # the workers, so it can hold a few more than that
        ahead = max(FEED_AHEAD_MIN, 2 * self._in_flight(group))
        lane = queue.lane(group)
        for name in names:
            while lane.qsize() >= ahead:
                await asyncio.sleep(FEED_INTERVAL)
            queue.put_nowait(PendingName(name=name, remaining_types=dict.fromkeys(self.rtypes, 0), records=[], given_up={}, source=sources[name]))

    def _in_flight(self, group: Group | None) -> int:
        # how many lookups may wait for an answer at once, through the resolvers or at one group of nameservers
        return self.config.lookups_in_flight(self.config.resolver_rate if group is None else self.config.nameserver_rate)

    async def _report_progress(self, display) -> None:
        # every progress_interval: the plain style's status line (the dashboard redraws itself)
        told = self.clock()
        while True:
            await asyncio.sleep(self.config.progress_interval)
            display.tick()
            if self.clock() - told >= NETWORKS_EVERY:
                told = self.clock()
                self._tell_networks()

    def _tell_networks(self) -> None:
        if self.engine.pool is not None and (text := self.engine.pool.networks_lately()) is not None:
            self._event("pool", f"pool: {text}")

    def _check_scope(self, names: Iterable[str]) -> None:
        # The last line of defence: with the scope entry as apex, no name outside the scope should get this far.
        # Reaching it means a bug upstream or a caller passing such names, and raising before the first query means nothing was sent.
        if self.config.scope is None:
            raise ValueError("the resolver needs a scope (config.scope), so no DNS traffic goes outside the target")
        outside = sorted(name for name in names if not in_scope(name, self.config.scope, self.config.scope_exclude))
        if outside:
            raise ValueError(f"refusing to resolve {len(outside)} names outside the scope {self.config.scope} (excluded: {self.config.scope_exclude}), for example {outside[:5]}")

    async def _worker(self, queue: Lane, results: ResolverResult, pacer: Pacer, progress: Progress, display,
                      wildcard_for: dict[str, WildcardParent] | None = None, held: list[PendingName] | None = None,
                      late_checks: list[PendingName] | None = None, awaiting: list | None = None) -> None:
        # one name at a time. A round can hand back a follow-up for the same name (its confirmation through the trusted
        # resolvers), which this worker does straight away, while it still knows which pool resolvers said what
        while True:
            item = await queue.get()
            try:
                while item is not None:
                    item = await self._name_round(item, queue, results, pacer, progress, wildcard_for, held, late_checks, awaiting)
            except Exception as e:
                self._finish(item, progress)    # the name is lost, but the count has to reach the total
                display.error(f"worker failed on {item.name}: {e!r}")
            finally:
                queue.task_done()

    async def _name_round(self, item: PendingName, queue: Lane, results: ResolverResult, pacer: Pacer, progress: Progress,
                          wildcard_for: dict[str, WildcardParent] | None, held: list[PendingName] | None,
                          late_checks: list[PendingName] | None, awaiting: list | None) -> PendingName | None:
        # one round of lookups for a name. Returns its confirmation to do right away, or None (done, or back in the queue)
        await self._wait_until(item.retry_at)
        rtypes = list(item.remaining_types)
        attempt = max(item.remaining_types.values())     # how many times this name failed so far: a retry goes to the next server
        unreachable = self.ignore_unreachable and self._below_a_silent_parent(item.name, results)
        # a type that is tried because another one was given up is no first try of this name: it failed before
        again = item.again or bool(item.given_up)
        result = await self.lookups.lookup(name=item.name, rtypes=rtypes, pacer=pacer, attempt=attempt, trusted=item.confirming, again=again,
                                    unreachable=unreachable, besides=item.second_opinion_on)
        item.vouched_by |= result.claimed_by
        item.only_trusted = item.only_trusted and result.straight_from_trusted
        if result.dangling_target is not None and not item.end_answered:
            # the rest of the types would get the same NXDOMAIN, so the name is done
            for record in result.records:
                if record not in item.records:
                    item.records.append(record)
            item.dangling_target = result.dangling_target
            return self._conclude(item, results, progress, wildcard_for, held, late_checks, awaiting)
        if result.nxdomain and not item.answered:
            return self._conclude_not_found(item, result, results, progress, wildcard_for, awaiting)
        if result.nxdomain or result.dangling_target is not None:
            # another type was answered before, so the name exists and its chain does end somewhere
            return self._conclude(item, results, progress, wildcard_for, held, late_checks, awaiting)
        for record in result.records:
            if record not in item.records:
                item.records.append(record)
        if result.answered_types:
            item.answered = True
            item.end_answered = item.end_answered or any(rtype != dns.rdatatype.RdataType.CNAME for rtype in result.answered_types)
        elif result.records:
            item.answered = True        # its own nameserver has a CNAME for it, so it exists, also when nobody knows where that ends
        for rtype in result.answered_types:
            del item.remaining_types[rtype]
        for rtype in result.failed_types:
            item.remaining_types[rtype] += 1
            if item.remaining_types[rtype] >= self.config.resolver_max_attempts or item.last_round:
                item.given_up[rtype] = item.remaining_types[rtype]
                del item.remaining_types[rtype]
        if rtypes[0] in item.given_up:
            item.last_round = True
        if item.remaining_types:
            if result.failed_types:
                item.retry_at = self._cooldown_until(max(item.remaining_types.values(), default=1))
            queue.put_nowait(item=item)
            return None
        return self._conclude(item, results, progress, wildcard_for, held, late_checks, awaiting)

    @staticmethod
    def _below_a_silent_parent(name: str, results: ResolverResult) -> bool:
        # a parent anywhere above it never answered its wildcard checks: nobody answers for that part of the zone, so another silence
        # there is nothing new
        return bool(results.unknown_parents) and any(above in results.unknown_parents for above in names_above(name))

    @staticmethod
    def _finish(item: PendingName, progress: Progress) -> None:
        item.done = True
        progress.done += 1

    def _conclude(self, item: PendingName, results: ResolverResult, progress: Progress, wildcard_for: dict[str, WildcardParent] | None,
                  held: list[PendingName] | None, late_checks: list[PendingName] | None, awaiting: list | None) -> PendingName | None:
        # the name's lookups are over. With a pool, what it said may need the trusted resolvers first: a name it says exists
        # is confirmed right away (unless it's an answer of a known wildcard, rejected either way); a known name it couldn't
        # answer for gets one more try at the end (late_checks). Everything else is placed now
        if self._needs_confirmation(item):
            exists = item.dangling_target is not None or item.answered
            if exists and not self._only_the_wildcards_answer(item, results, wildcard_for):
                return self._confirmation(item, pool_claim=True, claimed_by=item.vouched_by, awaiting=awaiting)
            if not exists and item.source in SAID_TO_EXIST and item.given_up and late_checks is not None:
                late_checks.append(item)
                self._finish(item, progress)
                return None
        self._finalize(item=item, results=results, wildcard_for=wildcard_for, held=held)
        self._finish(item, progress)
        return None

    def _conclude_not_found(self, item: PendingName, result: LookupResult, results: ResolverResult, progress: Progress,
                            wildcard_for: dict[str, WildcardParent] | None, awaiting: list | None) -> PendingName | None:
        # NXDOMAIN, with nothing answered before. With a pool, the trusted resolvers confirm it first for a known name (only
        # gone once they agree), and for a name right under a known wildcard: there a name can't be NXDOMAIN (it exists, or
        # the wildcard answers for it), so a pool resolver saying so may hide a name, e.g. by dropping a CNAME chain. Only
        # the trusted answer gives the verdict: a wildcard stops at names that exist, so NXDOMAIN can still be right
        if self._needs_confirmation(item):
            denied_by = {result.denied_by} if result.denied_by is not None else set()
            if item.source in SAID_TO_EXIST:
                return self._confirmation(item, pool_claim=False, claimed_by=denied_by, awaiting=awaiting)
            if result.denied_by is not None and under_known_wildcard(item.name, self._wildcards(results, wildcard_for)):
                confirmation = self._confirmation(item, pool_claim=False, claimed_by=denied_by, awaiting=awaiting)
                confirmation.wildcard_check = True
                return confirmation
        if (self.branches is not None and result.denied_by is not None and item.second_opinion_on is None and not item.confirming
                and self.branches.needs_double_check(item.name)):
            # everything below this name is skipped when it doesn't exist, so one pool resolver's word isn't enough: another one, from
            # another network, is asked right away (decision HF1). If that one says it exists, the trusted resolvers decide
            return PendingName(name=item.name, remaining_types=dict.fromkeys(self.rtypes, 0), records=[], given_up={}, source=item.source,
                               second_opinion_on=result.denied_by)
        self._not_found(item, results)
        self._finish(item, progress)
        return None

    def _needs_confirmation(self, item: PendingName) -> bool:
        # does what this name got need the trusted resolvers' confirmation? Yes with trusted resolvers, unless every round
        # of it went straight through them already: once the referee has dropped every pool resolver, lookups go through
        # the trusted resolvers (HuginnLookup), and what a zone's own nameserver says is certain too. Asking them again would only spend their capacity twice, and count as "the
        # pool said" what the pool never said. Per name, not "is the pool empty now": a name whose answer came from the
        # last pool resolver a moment before it was dropped still needs its check
        return self.trusted is not None and not item.confirming and not item.only_trusted

    def _confirmation(self, item: PendingName, pool_claim: bool, claimed_by: set[str], awaiting: list | None) -> PendingName:
        # the same name again, through the trusted resolvers, remembering what the pool claimed and who claimed it
        confirmation = PendingName(name=item.name, remaining_types=dict.fromkeys(self.rtypes, 0), records=[], given_up={},
                                   source=item.source, confirming=True, claimed_records=list(item.records),
                                   pool_claim=pool_claim, claimed_by=set(claimed_by), second_opinion_on=item.second_opinion_on)
        if awaiting is not None:
            awaiting.append((item, confirmation))
        return confirmation

    def _verdict(self, item: PendingName, exists: bool) -> None:
        # what the trusted resolvers say about a name the pool made a claim about
        if item.pool_claim is None:
            return
        self.claims.judge(item.name, item.pool_claim, item.claimed_by, exists, self.engine.pool, item.wildcard_check)
        item.pool_claim = None      # judged once: a held name is placed again after the re-probe
        if exists and item.second_opinion_on is not None:
            # the first resolver said it doesn't exist, and would have hidden everything below it
            self.claims.judge(item.name, False, {item.second_opinion_on}, exists, self.engine.pool)

    async def _probe_worker(self, queue: Lane, results: ResolverResult, pacer: Pacer, progress: Progress, display) -> None:
        while True:
            item = await queue.get()
            try:
                await self._wait_until(item.retry_at)
                unreachable = self.ignore_unreachable and self._below_a_silent_parent(item.name, results)
                probe_round = await self._probe_parent(item.name, pacer, attempt=item.failed_rounds, again=item.again, unreachable=unreachable)
                if probe_round.ips or probe_round.dangling_targets or probe_round.empty:
                    results.wildcards[item.name] = WildcardParent(name=item.name, ips=probe_round.ips, rejected=0,
                                                                  dangling_targets=probe_round.dangling_targets, empty=probe_round.empty)
                    answers = sorted(probe_round.ips) + [f"dangling CNAME to {target}" for target in sorted(probe_round.dangling_targets)]
                    answers += ["every name exists, with nothing there"] if probe_round.empty else []
                    self._event("wildcard", f"wildcard: *.{item.name} → {', '.join(answers)}", level=2)
                    item.finished = True
                elif probe_round.answered:
                    item.finished = True    # no wildcard
                else:
                    # every probe failed: try again later from the back of the queue, or give up at the limit
                    item.failed_rounds += 1
                    if item.failed_rounds >= self.config.resolver_max_attempts:
                        results.unknown_parents.add(item.name)
                        item.finished = True
                    else:
                        item.retry_at = self._cooldown_until(item.failed_rounds)
                        queue.put_nowait(item)
            except Exception as e:
                # a bug won't go away by waiting, so no retry: the parent is unknown
                results.unknown_parents.add(item.name)
                item.finished = True
                display.error(f"probe worker failed on {item.name}: {e!r}")
            finally:
                if item.finished:
                    progress.done += 1
                queue.task_done()

    def _cooldown_until(self, failures: int) -> float:
        # after the first failure retry_cooldown, after the second twice that, and so on. Only matters at the end of a
        # phase, where the failing names pile up: anywhere else the rest of the queue takes longer than this anyway
        return self.clock() + self.retry_cooldown * 2 ** (failures - 1)

    async def _wait_until(self, moment: float) -> None:
        # a worker that picks up a name still cooling down waits for it; the other workers carry on with the rest
        wait = moment - self.clock()
        if wait > 0:
            await asyncio.sleep(wait)

    async def _run_workers(self, queue: Lanes, worker, stop: RunStop, *args, feeder=None) -> None:
        tasks = []

        def start_workers(lane: Lane, group: Group | None) -> None:
            # as many workers as lookups may be in flight: resolver_workers, or worked out from the rate (see HuginnConfig)
            tasks.extend(asyncio.create_task(worker(lane, *args)) for _ in range(self._in_flight(group)))
        queue.start(start_workers)
        feeding = asyncio.create_task(feeder) if feeder is not None else None

        async def everything_done() -> None:
            # with a feeder, the queue can be empty for a moment while it still has names to hand out: done only once the
            # feeder has handed out the last one and the queue is empty
            if feeding is not None:
                await feeding
            await queue.join()

        # the phase ends when everything is done, or earlier when the run has to stop
        all_done = asyncio.create_task(everything_done())
        stopped = asyncio.create_task(stop.event.wait())
        await asyncio.wait({all_done, stopped}, return_when=asyncio.FIRST_COMPLETED)
        running = tasks + [all_done, stopped] + ([feeding] if feeding is not None else [])
        for task in running:
            task.cancel()
        # wait until the cancelled tasks have really stopped, so nothing is still running when the results are read
        await asyncio.gather(*running, return_exceptions=True)
        if all_done.done() and not all_done.cancelled():
            all_done.result()       # a bug in the feeder shows up instead of ending the phase quietly

    def _not_found(self, item: PendingName, results: ResolverResult) -> None:
        # NXDOMAIN, with nothing answered before. Generated and inferred names are simply dropped: also when the pool said
        # they exist and the trusted resolvers deny it (the pool resolver lied). A known or collected name is gone (with a pool, the
        # worker has had the trusted resolvers confirm that first)
        if item.confirming:
            self._verdict(item, exists=False)
        if item.source in SAID_TO_EXIST:
            results.gone.append(item.name)
        if self.branches is not None:
            self.branches.doesnt_exist(item.name)
            if item.source != NameSource.GENERATED:
                self.denied.add(item.name)

    @staticmethod
    def _ips(item: PendingName) -> set[str]:
        return {record.value for record in item.records if record.rtype in ADDRESS_TYPES}

    @staticmethod
    def _wildcards(results: ResolverResult, wildcard_for: dict[str, WildcardParent] | None) -> dict[str, WildcardParent]:
        # every wildcard parent with the merged entry it belongs to, once that is known
        return results.wildcards if wildcard_for is None else wildcard_for

    @staticmethod
    def _nothing_there(item: PendingName) -> bool:
        # it exists, says DNS, and no record came with that
        return item.answered and not item.records and item.dangling_target is None

    def _only_the_wildcards_answer(self, item: PendingName, results: ResolverResult, wildcard_for: dict[str, WildcardParent] | None) -> bool:
        return known_wildcard_answer(item.name, item.source, self._ips(item), item.dangling_target, self._wildcards(results, wildcard_for), results.unknown_parents, empty=self._nothing_there(item) and not item.given_up)

    def _finalize(self, item: PendingName, results: ResolverResult, wildcard_for: dict[str, WildcardParent] | None = None,
                  held: list[PendingName] | None = None) -> None:
        # wildcard_for maps every wildcard parent to the merged entry it belongs to; without it, results.wildcards is used as is.
        # held collects names whose parent is unknown, to be decided after the re-probe; without it, they go to unverified
        exists = item.dangling_target is not None or item.answered
        if exists and self.branches is not None and (parent := self.branches.proved_wrong(item.name)) is not None:
            # it exists, so its parent does too, whatever the one resolver said that denied it: the parent is asked once more, and
            # checked for a wildcard before anything is decided about this name (it is held until the re-probe, like any name
            # below an unknown parent)
            if self.config.wildcard_detection:
                results.unknown_parents.add(parent)
            self.denied_by_mistake.append(parent)
        if item.confirming and not exists:
            # the trusted resolvers never answered: a known name keeps their failures, a positive from the pool stays
            # unverified. A name the pool said doesn't exist (a wildcard check) is failed, not unverified: unverified is
            # for names something said exist (decision K6)
            pool_said_gone = item.pool_claim is False
            if item.pool_claim is not None:
                self.claims.nobody_answered(item.name, item.pool_claim, item.claimed_by, self.engine.pool, item.wildcard_check)
                item.pool_claim = None
            if item.source in SAID_TO_EXIST or pool_said_gone:
                for fail, count in item.given_up.items():
                    results.failed.append(FailedQuery(name=item.name, source=item.source, rtype=fail, fails=count))
            else:
                results.unverified.append(ResolvedDomain(name=item.name, source=item.source, records=item.claimed_records))
            return
        if item.confirming:
            self._verdict(item, exists=True)
        unverified = None       # why there is no telling whether it exists
        no_address = item.answered and not self._ips(item) and item.dangling_target is None
        address_unknown = no_address and any(rtype in item.given_up for rtype in ADDRESS_TYPES)
        if item.source != NameSource.INPUT and (not no_address or address_unknown or self._nothing_there(item)):
            parent = item.name.partition(".")[2]
            if parent in results.unknown_parents:
                if held is not None:
                    held.append(item)
                    return
                unverified = "its parent's wildcard check never answered"
            elif self._only_the_wildcards_answer(item, results, wildcard_for):
                if item.source == NameSource.GENERATED:
                    # compared against the merged entry, counted on the name's own parent (added up in collapse_wildcards)
                    results.wildcards[parent].rejected += 1
                    return
                unverified = "it only got the wildcard's answer"
            elif address_unknown and wildcard_could_answer(item.name, item.given_up, self._wildcards(results, wildcard_for), empty=self._nothing_there(item)):
                unverified = "the lookup that would tell it from the wildcard got no answer"
        if unverified is not None:
            # a dangling name too: its records hold the chain
            results.unverified.append(ResolvedDomain(name=item.name, source=item.source, records=item.records))
            self._event("found", f"unverified: {item.name} ({unverified})")
        elif item.dangling_target is not None:
            results.dangling.append(DanglingDomain(name=item.name, source=item.source, records=item.records, target=item.dangling_target))
            self._event("dangling", f"dangling: {item.name} → {item.dangling_target} (doesn't exist)")
        elif self._ips(item):
            results.resolved.append(ResolvedDomain(name=item.name, source=item.source, records=item.records))
            self._event("found", f"resolved: {item.name} → {', '.join(sorted(self._ips(item)))}")
        elif item.answered:
            results.exist_without_ip.append(ResolvedDomain(name=item.name, source=item.source, records=item.records))
            self._event("found", f"exists without IP: {item.name}")
        for fail, count in item.given_up.items():
            results.failed.append(FailedQuery(name=item.name, source=item.source, rtype=fail, fails=count))

    async def _probe_parent(self, parent: str, pacer: Pacer | None = None, attempt: int = 0, again: bool = False, unreachable: bool = False) -> ProbeRound:
        # one round of fresh random names. With a resolver pool they go through the trusted resolvers: a lying resolver could
        # otherwise fake a wildcard
        async def lookup(name: str, rtypes: list[dns.rdatatype.RdataType]) -> LookupResult:
            return await self.lookups.lookup(name, rtypes, pacer, attempt=attempt, trusted=True, again=again, unreachable=unreachable)
        return await probe(self._create_wildcard_probe_names(parent), self.rtypes, lookup)

    def _create_wildcard_probe_names(self, parent: str) -> list[str]:
        return probe_names(parent, self.config.wildcard_probes, self.config.wildcard_probe_length)
