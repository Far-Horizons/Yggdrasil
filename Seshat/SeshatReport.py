# What a run of Seshat shows: how far it is, the dashboard's panels, and the report at the end. run: the run's work so far (Seshat.Run), which is
# only read here.
from Seshat.SeshatConfig import SeshatConfig
from Seshat.SeshatIO import summary
from Seshat.SeshatResults import ADDRESS, CALL, FORM, NAME, WANTED, Mention, SeshatResult
from collections import Counter
from common.console import format_duration
from common.display import PanelData, Section
from common.text import plain

SHOWN = 30              # rows of each table in the report, without -v; mentions.json has everything


def line(run) -> str:
    return f"{run.done:,} of {run.total:,} texts read, {run.mentions:,} mentions"


def panels(run) -> list[PanelData]:
    return [PanelData("how it was mentioned", [(how, f"{count:,}") for how, count in run.found_as.most_common(6)]),
            PanelData("texts", [("to read", f"{run.total:,}"), ("not read as they should", f"{run.not_whole:,}"), ("at once", f"{run.at_once}")])]


def about(mention: Mention) -> str:
    # "POST user, password"
    return " ".join(part for part in (mention.method or "", ", ".join(mention.parameters)) if part)


def rows_of(result: SeshatResult, wanted) -> list[tuple[str, str, str]]:
    """Each different one once, with how many texts mention it; what is in scope first."""
    counts = Counter((not mention.in_scope, mention.value, about(mention)) for reading in result.readings for mention in {one for one in reading.mentions if wanted(one)})
    return [(value, said, f"{count:,}") for (_, value, said), count in sorted(counts.items())]


def report(display, result: SeshatResult, elapsed: float, config: SeshatConfig) -> None:
    everything, counts = config.verbose > 0, summary(result)
    headline = (f"{'done in' if result.complete else 'stopped after'} {format_duration(elapsed)}: {counts['texts']:,} texts from {counts['copies']:,} copies mention {counts['addresses']:,} addresses ({counts['in_scope']:,} in scope), "
                f"{counts['forms']:,} forms and {counts['names']:,} names")
    tables = (("Forms", ("goes to", "method and fields", "texts"), rows_of(result, lambda one: one.what == FORM and one.in_scope is not False)),
              ("Asked for by scripts", ("address", "method and parameters", "texts"), rows_of(result, lambda one: one.what == ADDRESS and one.found_as in (CALL, WANTED) and one.in_scope is not False)),
              ("Names in scope", ("name", "", "texts"), rows_of(result, lambda one: one.what == NAME and one.in_scope is not False)),
              ("Not read as they should", ("text", "why", ""), [(reading.url, "; ".join(reading.notes), "") for reading in result.readings if reading.notes]))
    lines, sections = [headline], []
    for title, header, rows in tables:
        rows = [tuple(plain(cell) for cell in row) for row in rows]
        shown = rows if everything else rows[:SHOWN]
        if len(shown) < len(rows):
            shown = shown + [(f"and {len(rows) - len(shown):,} more (-v shows them all)", "", "")]
        lines += ["  ".join(cell for cell in row if cell) for row in shown]
        sections += [Section(title, shown, header=header)] if shown else []
    display.report(headline, lines, sections)
    if config.output_path is not None:
        display.info(f"Written to {config.output_path}")
