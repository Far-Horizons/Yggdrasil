# How a run of Huginn is told: how far each phase is, what the dashboard's panels show, and the report at the end. Only words and
# numbers: everything here reads what the run, its lookups and its claims counted, and changes nothing.
from Huginn.HuginnClaims import Claims
from Huginn.HuginnConfig import HuginnConfig
from Huginn.HuginnGroups import Group
from Huginn.HuginnLookup import Lookups
from Huginn.HuginnPacer import Pacer
from Huginn.HuginnResolverPool import network_block
from Huginn.HuginnResults import ResolverResult
from collections import Counter
from common.console import format_duration
from common.display import PanelData, Section, rate_text
from common.scope_hints import short_scope
import pathlib
import time

GROUPS_SHOWN = 6        # in the dashboard's panel; the report at the end has them all


class Progress:
    """How far one phase (probing parents, or resolving names) is, for the status line."""

    def __init__(self, total: int, pacer, clock=time.monotonic):
        # pacer: anything with `lookups` and `unanswered` counts (the run's Pacer; for the canary checks a plain counter)
        self.total = total
        self.done = 0       # parents probed, or names finished (found, gone, or given up)
        self.pacer = pacer
        self.clock = clock
        self.started = clock()      # each phase has its own timer
        self.ended: float | None = None
        self.last_time = self.started
        self.last_lookups = pacer.lookups
        self.last_unanswered = pacer.unanswered

    def count(self) -> str:
        # e.g. "795/1,590 (50%)". Rounded down, so 100% only shows when everything is done; an empty phase is complete
        percent = self.done * 100 // self.total if self.total else 100
        return f"{self.done:,}/{self.total:,} ({percent}%)"

    def finish(self) -> None:
        self.ended = self.clock()

    def elapsed(self) -> float:
        # seconds since the phase started; frozen once it has finished
        end = self.ended if self.ended is not None else self.clock()
        return end - self.started

    def lookups_per_second(self) -> float:
        # measured since the previous status line, so it shows what is happening now, not an average of the whole run
        now = self.clock()
        elapsed = now - self.last_time
        rate = (self.pacer.lookups - self.last_lookups) / elapsed if elapsed > 0 else 0.0
        self.last_time = now
        self.last_lookups = self.pacer.lookups
        return rate

    def pace(self) -> str:
        # for the status lines of the paced phases, e.g. "48.2 lookups/s, no answer: 12%": both since the previous status
        # line, so they show what is happening now. "-" when no lookup finished in that time
        lookups = self.pacer.lookups - self.last_lookups
        unanswered = self.pacer.unanswered - self.last_unanswered
        self.last_unanswered = self.pacer.unanswered
        share = f"{unanswered / lookups:.0%}" if lookups else "-"
        return f"{self.lookups_per_second():.1f} lookups/s, no answer: {share}"


def describe_moment(phases: list[tuple[str, Progress]]) -> str:
    # where a run is, for the pacer's messages: the phase running now, how long it has run and how far it is,
    # e.g. "resolving 2m31s, 1,204/13,230"; empty before the first phase
    if not phases:
        return ""
    label, progress = phases[-1]
    return f"{label} {format_duration(progress.elapsed())}, {progress.done:,}/{progress.total:,}"


def describe_liar_networks(lies: list, top: int = 5) -> str:
    # e.g. "162.159.0.0/16: 812, 172.64.0.0/16: 400, 104.16.0.0/16: 12 (and 31 more networks)": distinct lying resolvers
    # per network block, the biggest first (decision P1: to see whether the liars come from one provider)
    blocks = Counter(network_block(server) for server in {lie.server for lie in lies})
    biggest = blocks.most_common(top)
    text = ", ".join(f"{block}: {count:,}" for block, count in biggest)
    if len(blocks) > top:
        text += f" (and {len(blocks) - top:,} more networks)"
    return text


def describe_phase_times(phases: list[tuple[str, Progress]]) -> str:
    # e.g. "8m31s wildcard probing, 26m23s resolving"; a phase that didn't run isn't in the list
    return ", ".join(f"{format_duration(progress.elapsed())} {label}" for label, progress in phases)


def failed_names(results: ResolverResult) -> int:
    # failed holds one entry per record type that was given up, so count names, not entries
    return len({failed.name for failed in results.failed})


class RunReport:
    """listed: how many resolvers are on the list; None without one. excluded: how many more were left out (pool_exclude_networks)."""

    def __init__(self, config: HuginnConfig, lookups: Lookups, claims: Claims, listed: int | None, excluded: int):
        self.config, self.lookups, self.claims, self.listed, self.excluded = config, lookups, claims, listed, excluded

    # --- while it runs ---

    def title(self, names: int) -> str:
        # e.g. "Huginn · worm355.messwithdns.com · 13,230 names · 200/s · resolvers.txt (12,123 resolvers)"
        title = f"Huginn · {short_scope(self.config.scope)} · {names:,} names · {self.config.resolver_rate:,}/s"
        if self.listed is not None:
            title += f" · {pathlib.Path(self.config.resolvers_path).name} ({self.listed:,} resolvers)"
        return title

    def panels(self, pacer: Pacer, results: ResolverResult) -> list[PanelData]:
        # what's happening now, the trusted resolvers, and what has been found so far
        recent = pacer.recent    # rolling: the last pacer_window lookups (pacer.window empties at every decision, so it jumps)
        share = recent.count(False) / len(recent) if recent else 0.0
        colour = "green" if share < pacer.speed_up_share + 0.001 else "yellow" if share < pacer.slow_down_share else "red"
        # the actual rate first, then the most the pacer allows (decision Q4): during the first Canterbury run the panel said
        # 300/s while far fewer lookups started
        now = [("rate", f"{rate_text(pacer.actual_rate())}/s of {rate_text(pacer.rate)}/s"),
               ("history", " → ".join(rate_text(rate) for rate in pacer.rate_history[-6:])),
               ("no answer", f"{share:.0%} of the last {len(recent):,}" if recent else "-", colour)]
        pool = self.lookups.engine.pool
        if pool is not None:
            now.append(("pool", f"{len(pool.active):,} in use · {pool.dropped():,} dropped · {pool.liars:,} liars"))
        panels = [PanelData("now", now)]
        if self.lookups.trusted is not None:
            rows = []
            for server, state in self.lookups.trusted.states.items():
                trusted_pacer = self.lookups.trusted.pacers[server]
                rate = trusted_pacer.rate
                unanswered = f"{state.unanswered / state.asked:.0%}" if state.asked else "-"
                aside = self.lookups.trusted.standings[server].aside_until is not None
                rows.append((server, f"{rate_text(trusted_pacer.actual_rate())}/s of {rate_text(rate)}/s · {unanswered} unanswered" + (" · set aside" if aside else ""),
                             "red" if aside else "" if rate >= self.config.trusted_rate else "yellow"))
            panels.append(PanelData("trusted resolvers", rows, border="magenta"))
        if groups := self._groups():
            panels.append(PanelData("own nameservers", [self._group_now(group) for group in groups[:GROUPS_SHOWN]], border="blue"))
        found = [("wildcards", f"{len(results.wildcards):,}"), ("resolved", f"{len(results.resolved):,}"),
                 ("without IP", f"{len(results.exist_without_ip):,}"),
                 ("dangling", f"{len(results.dangling):,}", "bold red" if results.dangling else ""),
                 ("failed", f"{failed_names(results):,}")]
        if results.unverified:
            found.append(("unverified", f"{len(results.unverified):,}"))
        panels.append(PanelData("found", found, border="green"))
        return panels

    def _groups(self) -> list[Group]:
        # the target's own nameservers that got a question, the busiest first
        groups = self.lookups.groups.groups if self.lookups.groups is not None else []
        return sorted((group for group in groups if group.asked), key=lambda group: -group.asked)

    @staticmethod
    def _group_now(group: Group) -> tuple[str, str, str]:
        # e.g. "8451.com", "184/s of 185/s · 12 of 90,000 unanswered". Yellow: slowed down by trouble; red: back at the resolvers
        rate = f"{rate_text(group.pacer.actual_rate())}/s of {rate_text(group.pacer.rate)}/s"
        if not group.directly:
            return group.name, f"{rate} · through the resolvers: {group.why}", "red"
        history = group.pacer.rate_history
        slowed = len(history) > 1 and history[-1] < history[-2]
        return group.name, f"{rate} · {group.unanswered:,} of {group.asked:,} unanswered", "yellow" if slowed else ""

    def pool_status(self) -> str:
        # for the status lines: how many resolvers are taking turns, and how many the referee has dropped
        pool = self.lookups.engine.pool
        if pool is None:
            return ""
        return f"resolvers: {len(pool.active):,} in use, {pool.dropped():,} dropped, "

    # --- at the end ---

    def at_the_end(self, results: ResolverResult, phases: list[tuple[str, Progress]], names: int, names_checked: int, took_in_all: str,
                   skipped: int = 0, skipped_below: int = 0) -> tuple[str, list[str], list[Section]]:
        """The headline, the lines (the plain style) and the sections (the dashboard's tables), from the same numbers."""
        rejected = sum(wildcard.rejected for wildcard in results.wildcards.values())
        took = f"{took_in_all} ({describe_phase_times(phases)})"
        wildcards = f"{len(results.wildcards):,} wildcards ({rejected:,} names rejected)"
        dangling_wildcards = sum(1 for wildcard in results.wildcards.values() if wildcard.dangling_targets)
        if dangling_wildcards:          # only mentioned when there is something to report
            wildcards += f"; {dangling_wildcards:,} dangling wildcards"
        if empty_wildcards := sum(wildcard.empty for wildcard in results.wildcards.values()):
            wildcards += f"; {empty_wildcards:,} empty wildcards (every name seems to exist)"
        if results.unknown_parents:     # only mentioned when there is something to report
            wildcards += f"; {len(results.unknown_parents):,} parents unknown ({len(results.unverified):,} names unverified)"
        elif results.unverified:
            wildcards += f"; {len(results.unverified):,} names unverified"
        if results.gone:
            wildcards += f"; {len(results.gone):,} known names gone"
        lines = []
        if self.lookups.engine.pool is not None:
            lines += self.lookups.engine.pool.describe_usage()
            if self.lookups.refereed:
                lines.append(self._referee())
            if self.claims.confirmations or self.claims.wildcard_checks:
                lines.append(self._confirmations())
            if self.claims.wildcard_checks:
                lines.append(self._wildcard_checks())
            if self.claims.lies:
                lines.append(f"liars by network: {describe_liar_networks(self.claims.lies)}")
            if pool_line := self._unconfirmable():
                lines.append(pool_line)
        if self.lookups.trusted is not None:
            lines.append(f"trusted resolvers: {self.lookups.trusted.describe_each()}")
        for group in self._groups():
            lines.append(f"own nameservers of {group.name}: {group.asked:,} questions, {group.unanswered:,} unanswered, at most {rate_text(max(group.pacer.rate_history))}/s"
                         + ("" if group.directly else f"; then through the resolvers, since {group.why}"))
        if skipped:     # never asked: guesses below other guesses that don't exist (HuginnBranches)
            lines.append(f"skipped: {skipped:,} names below {skipped_below:,} that don't exist")
        if results.stop_reason is None:
            headline = f"done in {took_in_all}: {len(results.resolved):,} of {names:,} names resolved, {len(results.exist_without_ip):,} without IP, {len(results.dangling):,} dangling"
            lines.append(f"done in {took}: {len(results.resolved):,} of {names:,} names resolved, "
                         f"{len(results.exist_without_ip):,} without IP, {len(results.dangling):,} dangling, {failed_names(results):,} failed; {wildcards}")
        else:
            headline = f"stopped ({results.stop_reason.value}) after {took_in_all}: {results.unchecked:,} of {names:,} names not checked"
            lines.append(f"stopped ({results.stop_reason.value}) after {took}: {names_checked:,} of {names:,} names checked, "
                         f"{results.unchecked:,} not checked; {len(results.resolved):,} resolved, {len(results.exist_without_ip):,} without IP, "
                         f"{len(results.dangling):,} dangling, {failed_names(results):,} failed; {wildcards}")
        return headline, lines, self._sections(results, phases, took_in_all, rejected, skipped, skipped_below)

    def _sections(self, results: ResolverResult, phases: list[tuple[str, Progress]], took: str, rejected: int,
                  skipped: int = 0, skipped_below: int = 0) -> list[Section]:
        dangling_wildcards = sum(1 for wildcard in results.wildcards.values() if wildcard.dangling_targets)
        empty_wildcards = sum(wildcard.empty for wildcard in results.wildcards.values())
        found = [("resolved", f"{len(results.resolved):,}", ""), ("without IP", f"{len(results.exist_without_ip):,}", ""),
                 ("dangling", f"{len(results.dangling):,}", "takeover candidates" if results.dangling else ""),
                 ("failed", f"{failed_names(results):,}", ""), ("unverified", f"{len(results.unverified):,}", ""),
                 ("known names gone", f"{len(results.gone):,}", ""),
                 ("wildcards", f"{len(results.wildcards):,}", f"{rejected:,} names rejected" + (f" · {dangling_wildcards:,} dangling" if dangling_wildcards else "")
                  + (f" · {empty_wildcards:,} where every name seems to exist" if empty_wildcards else ""))]
        if results.unknown_parents:
            found.append(("parents unknown", f"{len(results.unknown_parents):,}", ""))
        if skipped:
            found.append(("skipped", f"{skipped:,}", f"below {skipped_below:,} names that don't exist"))
        if results.unchecked:
            found.append(("not checked", f"{results.unchecked:,}", "the run stopped first"))
        sections = [Section("Results", found)]
        pool = self.lookups.engine.pool
        if pool is not None:
            answered = sum(pool.faults.values())
            listed = self.listed if self.listed is not None else pool.passed
            rows = [("passed the canaries", f"{pool.passed:,}", f"of {listed:,}" + (f" (and {self.excluded:,} left out: pool_exclude_networks)" if self.excluded else "")),
                    ("dropped at fault", f"{pool.dropped() - pool.liars - pool.unconfirmable:,}",
                     f"after failures the trusted resolvers could answer: {pool.describe_faults()}" if pool.faults else ""),
                    ("dropped for lying", f"{pool.liars:,}", ""),
                    ("dropped as unconfirmable", f"{pool.unconfirmable:,}",
                     f"{self.config.pool_unconfirmed_claims} claims nobody could confirm" if pool.unconfirmable else ""),
                    ("left at the end", f"{len(pool.active):,}", f"after dropped ones came back {pool.returned:,} times" if pool.returned else "")]
            if self.lookups.refereed:
                rows.append(("referee", f"{self.lookups.refereed:,}", f"{answered:,} answered there · {self.lookups.refereed - answered:,} failed there too"))
            if self.claims.confirmations:
                rows.append(("confirmed", f"{sum(self.claims.confirmations.values()):,}",
                             f"{self.claims.confirmations['agreed']:,} agreed · {self.claims.confirmations['contradicted']:,} contradicted"))
            if self.claims.wildcard_checks:
                rows.append(("under known wildcards", f"{sum(self.claims.wildcard_checks.values()):,}",
                             f"{self.claims.wildcard_checks['contradicted']:,} contradicted"))
            if pool.reasons_given:
                rows.append(("reasons given", "", pool.describe_reasons()))
            if self.claims.lies:
                rows.append(("liars by network", "", describe_liar_networks(self.claims.lies)))
            if self.claims.discarded:
                rows.append(("claims discarded", f"{self.claims.discarded:,}", "unverified names only dropped resolvers vouched for"))
            sections.append(Section("Resolver pool", rows))
        if self.lookups.trusted is not None:
            rows = []
            for server, state in self.lookups.trusted.states.items():
                unanswered = f"{state.unanswered / state.asked:.0%}" if state.asked else "-"
                # the failures by kind: a timeout ("no answer") is a resolver that's slow or dropping queries, a server
                # failure one that got no good answer from the target (or failed to validate it)
                failures = self.lookups.trusted.describe_failure_kinds(server) or "-"
                if times := self.lookups.trusted.standings[server].times_aside:
                    failures += f" · set aside {times:,} times"
                rows.append((server, f"{state.asked:,}", unanswered, f"{rate_text(self.lookups.trusted.average_rate(server))}/s", failures))
            sections.append(Section("Trusted resolvers", rows, header=("", "lookups", "unanswered", "average", "failures")))
        if groups := self._groups():
            rows = [(group.name, f"{group.asked:,}", f"{group.unanswered:,}", f"{rate_text(max(group.pacer.rate_history))}/s", "" if group.directly else f"then through the resolvers: {group.why}")
                    for group in groups]
            sections.append(Section("Own nameservers", rows, header=("", "questions", "unanswered", "at most", "")))
        sections.append(Section("Time", [(label, format_duration(progress.elapsed())) for label, progress in phases] + [("total", took)]))
        return sections

    def _referee(self) -> str:
        # e.g. "referee: 4,100 pool failures asked again through the trusted resolvers: 4,050 answered there (the pool
        # resolver's fault: 3,500 refused, 550 no answer; 3,600 resolvers dropped), 50 failed there too"
        pool = self.lookups.engine.pool
        answered = sum(pool.faults.values())
        fault = f" (the pool resolver's fault: {pool.describe_faults()}; {pool.drops:,} resolvers dropped{f', of which {pool.returned:,} came back' if pool.returned else ''})" if answered else ""
        return (f"referee: {self.lookups.refereed:,} pool failures asked again through the trusted resolvers: "
                f"{answered:,} answered there{fault}, {self.lookups.refereed - answered:,} failed there too")

    def _confirmations(self) -> str:
        # e.g. "confirmed: 119 names the pool said exist or are gone, asked through the trusted resolvers: 72 agreed,
        # 47 contradicted (45 resolvers dropped for lying)"; ", 2 unanswered" when the trusted resolvers never answered some.
        # The resolvers dropped for lying are all of them, the wildcard checks' catches included
        agreed, contradicted, unanswered = (self.claims.confirmations[key] for key in ("agreed", "contradicted", "unanswered"))
        line = (f"confirmed: {agreed + contradicted + unanswered:,} names the pool said exist or are gone, asked through the trusted "
                f"resolvers: {agreed:,} agreed, {contradicted:,} contradicted ({self.lookups.engine.pool.liars:,} resolvers dropped for lying)")
        if unanswered:
            line += f", {unanswered:,} unanswered"
        return line

    def _unconfirmable(self) -> str:
        # e.g. "unconfirmable: 310 resolvers dropped for 3 claims each that nobody could confirm; 1,180 unverified names
        # discarded (only dropped resolvers vouched for them)". Empty when there was nothing of the kind
        pool = self.lookups.engine.pool
        if not pool.unconfirmable and not self.claims.discarded:
            return ""
        return (f"unconfirmable: {pool.unconfirmable:,} resolvers dropped for {self.config.pool_unconfirmed_claims} claims each that nobody "
                f"could confirm; {self.claims.discarded:,} unverified names discarded (only dropped resolvers vouched for them)")

    def _wildcard_checks(self) -> str:
        # e.g. "under known wildcards: 3 pool NXDOMAINs asked again through the trusted resolvers: 0 agreed, 3 contradicted"
        agreed, contradicted, unanswered = (self.claims.wildcard_checks[key] for key in ("agreed", "contradicted", "unanswered"))
        line = (f"under known wildcards: {agreed + contradicted + unanswered:,} pool NXDOMAINs asked again through the trusted "
                f"resolvers: {agreed:,} agreed, {contradicted:,} contradicted")
        if unanswered:
            line += f", {unanswered:,} unanswered"
        return line
