# What a run of Kuebiko shows: how far it is, the dashboard's panels, and the report at the end. looking: the run's work so far
# (Kuebiko.Looking), which is only read here.
from Kuebiko.KuebikoConfig import KuebikoConfig
from Kuebiko.KuebikoIO import summary
from Kuebiko.KuebikoResults import KuebikoResult, Product, Site
from collections import Counter
from common.console import format_duration
from common.display import PanelData, Section
from common.text import plain

SHOWN = 40              # rows of each table in the report, without -v; technologies.json has everything


def line(looking) -> str:
    return f"{looking.done:,} of {looking.total:,} sites looked at, {sum(bool(site.products) for site in looking.done_sites):,} with something recognised"


def panels(looking) -> list[PanelData]:
    return [PanelData("most seen", [(name, f"{count:,}") for name, count in most_seen(looking.done_sites)[:6]]),
            PanelData("signatures", [("products", f"{len(looking.catalogue.about):,}"), ("signatures", f"{len(looking.catalogue.signatures):,}")])]


def in_words(products: list[Product], hidden_too: bool = False) -> str:
    return ", ".join(" ".join((product.name, "/".join(product.versions))).strip() for product in products if product.shown or hidden_too)


def most_seen(sites: list[Site], hidden_too: bool = False) -> list[tuple[str, int]]:
    counts = Counter(product.name for site in sites for product in site.products if product.shown or hidden_too)
    return sorted(counts.items(), key=lambda one: (-one[1], one[0].lower()))


def versions_of(sites: list[Site], name: str) -> str:
    return ", ".join(sorted({version for site in sites for product in site.products if product.name == name for version in product.versions}))


def report(display, result: KuebikoResult, elapsed: float, config: KuebikoConfig) -> None:
    everything, counts = config.verbose > 0, summary(result)
    headline = (f"{'done in' if result.complete else 'stopped after'} {format_duration(elapsed)}: {counts['sites']:,} sites, {counts['recognised']:,} with something recognised, "
                f"{counts['products']:,} different products, {counts['with_version']:,} with a version")
    software = [(name, versions_of(result.sites, name), f"{count:,}") for name, count in most_seen(result.sites, everything)]
    sites = [(site.url, in_words(site.products, everything) or "-", "; ".join(site.notes)) for site in sorted(result.sites, key=lambda site: (site.name, site.url))]
    lines, sections = [headline], []
    for title, header, rows in (("Software", ("product", "versions", "sites"), software), ("Sites", ("address", "software", ""), [tuple(plain(cell) for cell in row) for row in sites])):
        shown = rows if everything else rows[:SHOWN]
        if len(shown) < len(rows):
            shown = shown + [(f"and {len(rows) - len(shown):,} more (-v shows them all)", "", "")]
        lines += ["  ".join(cell for cell in row if cell) for row in shown]
        sections += [Section(title, shown, header=header)] if shown else []
    display.report(headline, lines, sections)
    if config.output_path is not None:
        display.info(f"Written to {config.output_path}")
