# Running Argus: `argus NAME`. Reads the target's runs from the store, compares them, and writes and shows what changed.
#
# What was reported before is in the store too: every report that Skuld brings in says which runs it covered. A report made
# by hand isn't brought in, so looking doesn't count as being told: the same changes still come as news later.
from Argus import ArgusCLI
from Argus.ArgusCompare import compare, existing_names
from Argus.ArgusConfig import ArgusConfig
from Argus.ArgusIO import write_report
from Argus.ArgusReport import headline, internal_rows, mention_rows, rows_of, software_rows
from Argus.ArgusResults import Report
from Heimdall.HeimdallIO import load_target
from Heimdall.HeimdallTarget import Target
from Mimir.MimirConfig import MimirConfig
from Mimir.MimirQuery import MimirQuery
from common.display import EVENTS, Section, make_display
from common.exit_codes import STOPPED, WrongInput, settings_or_exit, usage_error
import sys


def run(config: ArgusConfig, target: Target, since: str | None = None) -> Report:
    # since: compare with what was known then, instead of with the last report
    display = make_display(config.output, config.verbose, config.silent)
    try:
        report = make_report(config, target, since)
        write_report(report, config.output_path)
        show(display, report, config)
        return report
    finally:
        display.close()


def make_report(config: ArgusConfig, target: Target, since: str | None) -> Report:
    try:
        with MimirQuery(MimirConfig.from_json().db_path) as store:
            timeline = store.timeline(target.name)
            covered = store.reported_runs(target.name) if since is None else {run.folder for run in timeline.runs if run.time <= since}
    except ValueError as error:     # no store, nothing of this target in it, or another version of it
        raise WrongInput(error) from None
    first = since is None and not covered
    changes = compare(timeline, covered, config, target.scope, target.scope_exclude, first, series=since is None)
    return Report(target=target.name, changes=changes, runs=[run.folder for run in timeline.runs if run.folder not in covered], first=first,
                  asked_since=since, names=existing_names(timeline, target.scope, target.scope_exclude))


def show(display, report: Report, config: ArgusConfig) -> None:
    rows = rows_of(report.changes, every_address=config.verbose > 0)
    sections = [Section("Changes", rows, header=("what", "name", ""))] if rows else []
    software = software_rows(report.changes, every_place=config.verbose > 0)
    if software:
        sections.append(Section("Software", software, header=("what", "software", "where")))
    mentions = mention_rows(report.changes, every_one=config.verbose > 0)
    if mentions:
        sections.append(Section("Mentioned on websites", mentions, header=("website", "what", "")))
    internal = internal_rows(report.changes, every_name=config.verbose > 0)
    if internal:
        sections.append(Section("Likely internal: on a valid certificate, not in public DNS", internal, header=("below", "names", "")))
    display.report(headline(report), [headline(report)] + [f"{kind}: {name} {what}".rstrip() for kind, name, what in rows]
                   + [f"software, {kind}: {software} at {where}" for kind, software, where in software]
                   + [f"{site}, {what}: {which}" for site, what, which in mentions]
                   + [f"likely internal below {parent}: {names}" for parent, _, names in internal], sections)
    if config.output_path is not None:
        display.info(f"Report written to {config.output_path}")
    if report.changes and report.asked_since is None and config.output != EVENTS:
        display.info("Looking doesn't count as being told: these stay news until a report is kept in the store, as Skuld does")


def main() -> None:
    args = ArgusCLI.parse_args()
    config = settings_or_exit("argus", lambda: ArgusCLI.build_config(args))
    since = settings_or_exit("argus", lambda: ArgusCLI.parse_since(args.since))
    target = settings_or_exit("argus", lambda: load_target(args.target))
    try:
        run(config, target, since)
    except WrongInput as error:
        usage_error("argus", error)
    except KeyboardInterrupt:
        sys.exit(STOPPED)       # nothing to save: a report takes seconds, and the next one covers the same


if __name__ == "__main__":
    # `python -m Argus.Argus`; the usual ways in are `argus` and `python -m Argus` (__main__.py)
    main()
