# Running Vor: `vor --scope DOMAIN ...`.
# The run: from the scope to the domains to ask about, ask every source about them, and write and show the names that came back
# with who knows them. Whether a name exists isn't asked here: that is Huginn's work. What it shows goes through a display
# (common.display).
from Bifrost.BifrostGate import HTTP, Gate
from Bifrost.BifrostNetworkCheck import NetworkUnusable, require_network
from Vor import VorCLI
from Vor.VorAsking import Asker
from Vor.VorConfig import VorConfig
from Vor.VorIO import read_previous, write_result
from Vor.VorKeys import load_keys, readable_by_others
from Vor.VorNames import Names
from Vor.VorQuestions import more_in_scope, questions_for
from Vor.VorResults import CUT_OFF, FAILED, INTERRUPTED, PARTIAL, SKIPPED, STALLED, SourceReport, VorResult
from Vor.VorSource import REQUIRED_KEY
from Vor.VorSources import ALL
from common import exit_codes
from common.console import format_duration
from common.display import EVENTS, PanelData, Section, make_display, messages, rate_text
from common.exit_codes import WrongInput, require_files, settings_or_exit, usage_error
from common.instructions import STOP, Instructions
from common.scope import exact_hosts
from common.scope_hints import half_closed, short_scope
from common.stopping import StopSwitch
import pathlib
import sys
import time

# what the sources are asked through instead of the network: None is the real network. Only tests set it (to an httpx.MockTransport)
HTTP_STAND_IN = None
EXIT_CODES = {None: exit_codes.DONE, STALLED: exit_codes.STALLED, INTERRUPTED: exit_codes.STOPPED}


class Progress:
    """How far the asking is, for the display: one step is one source's answer about one domain."""

    def __init__(self, total: int, clock=time.monotonic):
        self.total, self.done, self.clock, self.started = total, 0, clock, clock()

    def step(self, n: int) -> None:
        self.done += n

    def elapsed(self) -> float:
        return self.clock() - self.started


def run(config: VorConfig, previous_path: str | pathlib.Path | None = None, rules=None) -> VorResult:
    # rules: what the target allows (VorCLI.build_rules); without them, the scope in the config is what counts
    display = make_display(config.output, config.verbose, config.silent)
    # the record of what was sent goes next to the results, whichever of the two files there is
    gate = Gate.for_run("Vor", config, config.output_path or config.names_path, rules, warn=display.error)
    # Ctrl-C, kill, or the program that runs this: stop, and keep what was found
    stop = StopSwitch()
    restore_signals = stop.catch_signals()
    if config.output == EVENTS:
        Instructions({STOP: stop.ask}, problem=display.error)
    try:
        return _run(config, previous_path, display, stop, gate)
    finally:
        restore_signals()
        gate.close()
        display.close()


def _run(config: VorConfig, previous_path, display, stop: StopSwitch, gate: Gate) -> VorResult:
    started = time.monotonic()
    try:
        keys = load_keys(config.keys_path, tuple(ALL))
    except ValueError as error:
        raise WrongInput(error) from None
    if keys and readable_by_others(config.keys_path):
        display.info(f"{config.keys_path} can be read by other users of this computer: chmod 600 {config.keys_path}")
    previous = read_previous(previous_path)
    sources = [ALL[name] for name in config.sources]
    reports = [SourceReport(source.name, source.knows_from) for source in sources]
    usable = [source for source in sources if source.key != REQUIRED_KEY or source.name in keys]
    if not usable:
        raise WrongInput(f"every chosen source ({', '.join(config.sources)}) needs a key, and there is none in {config.keys_path}")

    questions, names = questions_for(config.scope, config.scope_exclude), Names(config.scope, config.scope_exclude)
    scope, exclude = list(config.scope), list(config.scope_exclude or [])
    if previous.scope is not None:
        over = [domain for domain in questions if more_in_scope(domain, (previous.scope, previous.scope_exclude), (scope, exclude))]
        going_on = [domain for domain in over if any(places.pop(domain, None) is not None for places in list(previous.continue_from.values()))]
        if going_on:
            display.info(f"More of {', '.join(going_on)} is in scope than last time, so the sources start from the beginning there")
    for hint in half_closed(config.scope, config.scope_exclude):
        display.info(hint)
    hosts = len(exact_hosts(config.scope, config.scope_exclude))
    if hosts:
        display.info(f"Not asked about: {hosts} exact host{'s' if hosts != 1 else ''} of the scope, which {'are' if hosts != 1 else 'is'} known already")
    if not questions:
        display.info("The scope has no wildcard entry (*.example.com), so there is nothing to ask")
        reports = []

    if questions:
        display.set_title(f"Vor · {short_scope(config.scope)} · {len(usable)} sources")
        display.set_panels(lambda: _panels(names, reports, config))
        if config.network_check:
            stop.run(require_network({HTTP}, config.resolvers, display, gate))
        progress = Progress(len(sources) * len(questions))

        asker = Asker(gate, config, keys, names, previous, lambda text, level=1: display.event("source", text, level), progress.step, HTTP_STAND_IN)
        display.start_phase("asking the sources", progress, lambda: _line(names, reports))
        try:
            stop.run(asker.ask_all(sources, reports, questions), heartbeat=display.heartbeat)
        finally:
            display.end_phase()

    asked = [report for report in reports if report.outcome != SKIPPED]
    stop_reason = None
    if any(report.outcome == CUT_OFF for report in asked):
        stop_reason = INTERRUPTED
        display.error("interrupted: stopped before every source was done; saving what was found")
    elif asked and all(report.outcome == FAILED for report in asked):
        stop_reason = STALLED
        display.error("stalled: none of the sources gave an answer")
    for report in reports:
        if report.outcome in (PARTIAL, FAILED):
            display.error(f"{report.source}: {'not everything' if report.outcome == PARTIAL else 'nothing'}: {report.message}")
        elif report.outcome == SKIPPED:
            display.info(f"{report.source}: not asked: {report.message}")

    result = VorResult(questions=questions, sources=reports, names=names.sightings(), outside_scope=len(names.outside), invalid=len(names.invalid),
                       continue_from=previous.continue_from, last_asked={source: when for source, when in previous.last_asked.items() if when}, scope=scope, scope_exclude=exclude, stop_reason=stop_reason)
    write_result(result, config.output_path, config.names_path)
    _report(display, result, time.monotonic() - started, config)
    return result


# --- what the display shows ---

def _known_by(names: dict, source: str) -> int:
    # names: name -> its sightings, as they are being collected (keyed by source and wildcard) or in the result (a list)
    return sum(any(sighting.source == source for sighting in (list(seen.values()) if isinstance(seen, dict) else seen)) for seen in list(names.values()))


def _line(names: Names, reports: list[SourceReport]) -> str:
    busy = sum(report.outcome == CUT_OFF for report in reports)
    return f"{len(names.found):,} names from {len(reports) - busy} of {len(reports)} sources, {sum(report.requests for report in reports):,} requests"


def _panels(names: Names, reports: list[SourceReport], config: VorConfig) -> list[PanelData]:
    found = [(report.source, f"{_known_by(names.found, report.source):,}") for report in reports]
    sent = [(report.source, f"{report.requests:,}") for report in reports] + [("each at most", f"{rate_text(config.source_rate)}/s")]
    seen = [("in scope", f"{len(names.found):,}"), ("outside the scope", f"{len(names.outside):,}"), ("not a host's name", f"{len(names.invalid):,}")]
    return [PanelData("names", seen), PanelData("per source", found), PanelData("requests", sent)]


def _report(display, result: VorResult, elapsed: float, config: VorConfig) -> None:
    how = {None: "done in", STALLED: "stalled after", INTERRUPTED: "stopped after"}[result.stop_reason]
    alone = sum(len({sighting.source for sighting in seen}) == 1 for seen in result.names.values())
    headline = f"{how} {format_duration(elapsed)}: {len(result.names):,} names below {', '.join(result.questions) or 'nothing'}"
    rows = [(report.source, report.outcome, f"{_known_by(result.names, report.source):,}", f"{report.requests:,}", report.message) for report in result.sources]
    lines = [headline] + [f"{source}: {outcome}, {names} names in {requests} requests" for source, outcome, names, requests, _ in rows]
    sections = [Section("Sources", rows, header=("source", "outcome", "names", "requests", ""))] if rows else []
    sections.append(Section("Names", [("in scope", f"{len(result.names):,}"), ("known by one source only", f"{alone:,}"),
                                      ("outside the scope, left out", f"{result.outside_scope:,}"), ("not a host's name, left out", f"{result.invalid:,}")]))
    display.report(headline, lines, sections)
    for what, path in (("Names and who knows them", config.output_path), ("The plain list", config.names_path)):
        if path is not None:
            display.info(f"{what} written to {path}")


def main() -> None:
    args = VorCLI.parse_args()
    config = settings_or_exit("vor", lambda: VorCLI.build_config(args))
    rules = settings_or_exit("vor", lambda: VorCLI.build_rules(args, config))
    require_files("vor", args.previous_path)
    try:
        result = run(config, args.previous_path, rules)
    except WrongInput as error:
        usage_error("vor", error)
    except NetworkUnusable as error:
        messages(config).error(f"vor: error: {error}")
        sys.exit(exit_codes.NETWORK)
    sys.exit(EXIT_CODES[result.stop_reason])


if __name__ == "__main__":
    # `python -m Vor.Vor`; the usual ways in are `vor` and `python -m Vor` (__main__.py)
    main()
