# What a run of Muninn shows: how far it is, the dashboard's panels, and the report at the end. visit: the run's work so far
# (Muninn.Visit), which is only read here.
from Muninn.MuninnConfig import MuninnConfig
from Muninn.MuninnIO import summary
from Muninn.MuninnResults import INTERRUPTED, STALLED, MuninnResult, Site
from common.console import format_duration
from common.display import PanelData, Section, rate_text
from common.text import plain

SHOWN = 40          # sites in the report, without -v; web.json has them all


def line(visit) -> str:
    return f"{visit.done:,} of {visit.total:,} asked, {summary(visit.sites)['answered']:,} answered, {visit.client.requests:,} requests"


def panels(visit) -> list[PanelData]:
    counts, elapsed = summary(visit.sites), max(visit.elapsed(), 0.001)
    return [PanelData("answers", [(kind, f"{counts[kind]:,}") for kind in ("2xx", "3xx", "4xx", "5xx", "silent")]),
            PanelData("sent", [("requests", f"{visit.client.requests:,}"), ("not sent, from a copy", f"{visit.gna.reused:,}"), ("per second", rate_text(visit.client.requests / elapsed)), ("at most", rate_text(visit.client.at_most)),
                               ("servers", f"{visit.asker.servers.count:,}")]),
            PanelData("seen", [("different pages", f"{different_pages(visit.sites):,}"), ("a firewall's refusal", f"{sum(site.firewall is not None for site in visit.sites):,}")])]


def note(site: Site) -> str:
    # what is worth saying about a site next to its status and its title
    notes = [f"→ {site.redirect or site.final_url}"] if site.redirect or site.hops else []
    notes += [f"refused by {site.firewall}"] if site.firewall else []
    notes += [f"certificate: {site.tls_error}"] if site.tls_error else []
    return plain(", ".join(notes))


def different_pages(sites) -> int:
    return len({site.page for site in sites} - {None})


def report(display, result: MuninnResult, visit, elapsed: float, config: MuninnConfig) -> None:
    how = {None: "done in", STALLED: "stalled after", INTERRUPTED: "stopped after"}[result.stop_reason]
    counts = summary(result.sites)
    headline = f"{how} {format_duration(elapsed)}: {len(result.input.hosts):,} names, {len({site.name for site in result.sites if site.status is not None}):,} with a website"
    answered = sorted((site for site in result.sites if site.status is not None), key=lambda site: (site.status, site.name, site.url))
    shown = answered if config.verbose else answered[:SHOWN]
    rows = [(site.status, site.url, site.title or "", note(site)) for site in shown]
    lines = [headline] + [f"{status} {url} {title} {note}".rstrip() for status, url, title, note in rows]
    if len(answered) > len(shown):
        lines.append(f"and {len(answered) - len(shown):,} more (-v shows them all)")
        rows.append(("", f"and {len(answered) - len(shown):,} more (-v shows them all)", "", ""))
    sections = [Section("Sites", rows, header=("status", "address", "title", ""))] if rows else []
    known = {host.name for host in result.input.hosts}
    new = sum(name.name not in known for name in result.certificate_names)
    sections.append(Section("Answers", [(kind, f"{counts[kind]:,}") for kind in ("2xx", "3xx", "4xx", "5xx", "silent")]))
    sections.append(Section("Run", [("requests", f"{visit.client.requests:,}"), ("answers from a copy", f"{visit.gna.reused:,}"), ("servers", f"{visit.asker.servers.count:,}"), ("different pages", f"{different_pages(result.sites):,}"),
                                    ("names on certificates", f"{len(result.certificate_names):,}, {new:,} of them not in the input"), ("outside the scope", f"{result.out_of_scope:,}")]))
    display.report(headline, lines, sections)
    if config.output_path is not None:
        display.info(f"Written to {config.output_path}" + (f"; the pages are in {visit.gna.copies.folder}" if result.copies_file and config.keep_pages else ""))
