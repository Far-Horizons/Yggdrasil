# What a run of Eidolon shows: how far it is, the dashboard's panels, and the report at the end. It only reads what the run found.
from Eidolon.EidolonConfig import EidolonConfig
from Eidolon.EidolonGroups import alike
from Eidolon.EidolonIO import summary
from Eidolon.EidolonResults import INTERRUPTED, STALLED, EidolonResult, Look
from common.console import format_duration
from common.display import PanelData, Section, rate_text
from common.text import plain

SHOWN = 40          # of the visited places; -v shows them all


def line(run) -> str:
    elapsed = max(run.elapsed(), 0.001)
    return f"{run.done:,} of {run.total:,} websites, {run.client.requests:,} requests, {rate_text(run.client.requests / elapsed)} (at most {rate_text(run.client.at_most)})"


def panels(run) -> list[PanelData]:
    elapsed, looks = max(run.elapsed(), 0.001), run.visited
    return [PanelData("websites", [("with a picture", f"{sum(look.picture is not None for look in looks):,}"), ("without", f"{sum(look.picture is None for look in looks):,}"),
                                   ("may be incomplete", f"{sum(bool(look.marks) for look in looks):,}"), ("nothing changed", f"{len(run.known):,}")]),
            PanelData("sent", [("requests", f"{run.client.requests:,}"), ("not sent, from a copy", f"{run.gna.reused:,}"), ("per second", rate_text(run.client.requests / elapsed)), ("at most", rate_text(run.client.at_most))]),
            PanelData("refused", [("wanted to send data", f"{sum(one.why == 'sends data' for look in looks for one in look.missing):,}"), ("statistics", f"{sum(look.pings for look in looks):,}"),
                                  ("not allowed", f"{sum(one.why == 'not allowed' for look in looks for one in look.missing):,}")])]


def note(look: Look) -> str:
    notes = [] if look.status is not None else [look.error or "no page"]
    notes += [f"no picture: {look.error}"] if look.status is not None and look.picture is None else []
    notes += [f"→ {look.final_url}"] if look.final_url and look.final_url != look.url else []
    notes += look.marks + ([] if look.finished or look.status is None else ["not finished"])
    return plain(", ".join(notes))


def report(display, result: EidolonResult, run, elapsed: float, config: EidolonConfig, sheet) -> None:
    how = {None: "done in", STALLED: "stalled after", INTERRUPTED: "stopped after"}[result.stop_reason]
    counts = summary(result)
    pictured = [look for look in result.looks if look.picture is not None]
    groups = [group for group in alike(pictured, config.same_look) if len(group) > 1]
    headline = f"{how} {format_duration(elapsed)}: {counts['places']:,} websites, {counts['pictures']:,} with a picture"
    visited = sorted((look for look in result.looks if look.visited), key=lambda look: (look.name, look.url))
    shown = visited if config.verbose else visited[:SHOWN]
    rows = [(look.status if look.status is not None else "-", plain(look.url), plain(look.seen.get("title") or ""), note(look)) for look in shown]
    lines = [headline] + [f"{status} {url} {title} {said}".rstrip() for status, url, title, said in rows]
    if len(visited) > len(shown):
        lines.append(f"and {len(visited) - len(shown):,} more (-v shows them all)")
        rows.append(("", f"and {len(visited) - len(shown):,} more (-v shows them all)", "", ""))
    compared = f"{len(groups):,}, the largest {len(groups[0]):,}" if groups else "0" if result.model is not None else "not compared"
    lines.append(f"nothing changed: {len(run.known):,}; groups that look alike: {compared}")
    sections = [Section("Visited", rows, header=("status", "address", "title", ""))] if rows else []
    sections.append(Section("Run", [("requests", f"{run.client.requests:,}"), ("files from a copy", f"{run.gna.reused:,}"), ("visited", f"{counts['visited']:,}"), ("nothing changed", f"{len(run.known):,}"), ("may be incomplete", f"{counts['incomplete']:,}"),
                                    ("groups that look alike", compared),
                                    ("outside the scope", f"{result.out_of_scope:,}"), ("browsers started", f"{run.browsers:,}")]))
    display.report(headline, lines, sections)
    if config.output_path is not None:
        display.info(f"Written to {config.output_path}. To look through the pictures, open {sheet} in a browser")
