# What a run of Vor shows: how far it is, the dashboard's panels, and the report at the end. It only reads what the run found.
from Vor.VorConfig import VorConfig
from Vor.VorNames import Names
from Vor.VorResults import CUT_OFF, INTERRUPTED, STALLED, SourceReport, VorResult
from common.console import format_duration
from common.display import PanelData, Section, rate_text


def known_by(names: dict, source: str) -> int:
    # names: name -> its sightings, as they are being collected (keyed by source and wildcard) or in the result (a list)
    return sum(any(sighting.source == source for sighting in (list(seen.values()) if isinstance(seen, dict) else seen)) for seen in list(names.values()))


def line(names: Names, reports: list[SourceReport]) -> str:
    busy = sum(report.outcome == CUT_OFF for report in reports)
    return f"{len(names.found):,} names from {len(reports) - busy} of {len(reports)} sources, {sum(report.requests for report in reports):,} requests"


def panels(names: Names, reports: list[SourceReport], config: VorConfig) -> list[PanelData]:
    found = [(report.source, f"{known_by(names.found, report.source):,}") for report in reports]
    sent = [(report.source, f"{report.requests:,}") for report in reports] + [("each at most", f"{rate_text(config.source_rate)}/s")]
    seen = [("in scope", f"{len(names.found):,}"), ("outside the scope", f"{len(names.outside):,}"), ("not a host's name", f"{len(names.invalid):,}")]
    return [PanelData("names", seen), PanelData("per source", found), PanelData("requests", sent)]


def report(display, result: VorResult, elapsed: float, config: VorConfig) -> None:
    how = {None: "done in", STALLED: "stalled after", INTERRUPTED: "stopped after"}[result.stop_reason]
    alone = sum(len({sighting.source for sighting in seen}) == 1 for seen in result.names.values())
    headline = f"{how} {format_duration(elapsed)}: {len(result.names):,} names below {', '.join(result.questions) or 'nothing'}"
    rows = [(report.source, report.outcome, f"{known_by(result.names, report.source):,}", f"{report.requests:,}", report.message) for report in result.sources]
    lines = [headline] + [f"{source}: {outcome}, {names} names in {requests} requests" for source, outcome, names, requests, _ in rows]
    sections = [Section("Sources", rows, header=("source", "outcome", "names", "requests", ""))] if rows else []
    sections.append(Section("Names", [("in scope", f"{len(result.names):,}"), ("known by one source only", f"{alone:,}"),
                                      ("outside the scope, left out", f"{result.outside_scope:,}"), ("not a host's name, left out", f"{result.invalid:,}")]))
    display.report(headline, lines, sections)
    for what, path in (("Names and who knows them", config.output_path), ("The plain list", config.names_path)):
        if path is not None:
            display.info(f"{what} written to {path}")
