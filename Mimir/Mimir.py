# Running Mimir: `mimir import --target NAME FILE...` and `mimir rebuild` write the store; `mimir runs`, `names`, `history` and
# `findings` read it. The answers go to stdout, one per line, and everything about them (counts, notes) to stderr.
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallIO import load_target
from Heimdall.HeimdallTarget import Target
from Mimir import MimirCLI
from Mimir.MimirConfig import MimirConfig
from Mimir.MimirImport import Imported, import_file, import_in_place, rebuild
from Mimir.MimirQuery import MimirQuery
from Mimir.MimirSchema import only_writer, open_db
import contextlib
import json
import os
import pathlib
import sqlite3
import sys

STATUS_WORDS = (("resolved", "resolved"), ("no_ip", "without IP"), ("dangling", "dangling"), ("gone", "gone"),
                ("unverified", "unverified"), ("failed", "failed"),
                # Charon's verdicts, for a takeover.json
                ("claimable", "claimable"), ("edge_case", "edge case"), ("needs_review", "needs review"), ("not_claimable", "not claimable"),
                ("changes", "changes"),       # Argus's report
                ("collected", "names from outside sources"),      # Vor's
                ("websites", "answered"), ("silent", "silent"),         # Muninn's
                ("looked_at", "sites looked at"), ("products", "products"))        # Kuebiko's


def describe(imported: Imported, source: str) -> str:
    # e.g. "imported resolved.json as run 20261219-033513-resolved (resolved, version 1): 87 resolved, 14 without IP, ..."
    counts = ", ".join(f"{imported.counts[status]:,} {word}" for status, word in STATUS_WORDS if imported.counts.get(status))
    return (f"imported {source} as run {imported.folder.name} ({imported.format}, version {imported.format_version})"
            f"{': ' + counts if counts else ''}")


def own_target(target_arg: str) -> Target:
    # the target to import for. Its folder has to be one of Heimdall's targets: the run folders go there, and a rebuild
    # looks nowhere else, so the history of a target kept elsewhere would be gone after one
    heimdall = HeimdallConfig.from_json()
    target = load_target(target_arg, heimdall)
    if pathlib.Path(target.path).resolve().parent.parent != pathlib.Path(heimdall.targets_path).resolve():
        raise ValueError(f"{target.path} lies outside {heimdall.targets_path}, the only place `mimir rebuild` looks for run folders; "
                         f"move the target's folder there first")
    return target


def run_import(args, config: MimirConfig) -> None:
    target = own_target(args.target)
    with only_writer(config.db_path), contextlib.closing(open_db(config.db_path)) as conn:
        for path in args.files:
            # one file at a time, each in its own transaction: a refused file stops here, the ones before it stay imported
            imported = import_in_place(conn, target, path) if args.in_place else import_file(conn, target, path)
            print(describe(imported, path))
            for note in imported.notes:
                print(f"note: {note}", file=sys.stderr)


def run_rebuild(args, config: MimirConfig) -> None:
    with only_writer(config.db_path):
        rebuilt = rebuild(config.db_path, HeimdallConfig.from_json().targets_path)
    for target_name, imported in rebuilt.imported:
        print(describe(imported, f"{target_name}'s {imported.format}.json"))
        for note in imported.notes:
            print(f"note: {imported.folder.name}: {note}", file=sys.stderr)
    for note in rebuilt.notes:
        print(f"note: {note}", file=sys.stderr)
    print(f"rebuilt {config.db_path} from {counted(len(rebuilt.imported), 'run')}")


def counted(n: int, what: str) -> str:
    return f"{n:,} {what}{'' if n == 1 else 's'}"


def printable(text: str) -> str:
    # a page's title or redirect is the target's own text: it could hold codes that change the terminal
    return "".join(letter if letter.isprintable() else "\N{REPLACEMENT CHARACTER}" for letter in text)


def print_table(header: tuple, rows: list[tuple], what: str) -> None:
    # the rows as aligned columns on stdout, "-" for nothing; the header and how many there are on stderr, so what's
    # piped on is only the rows
    texts = [["-" if cell is None else printable(str(cell)) for cell in row] for row in rows]
    widths = [max(len(cell) for cell in column) for column in zip(header, *texts)]

    def line(cells) -> str:
        return "  ".join(cell.ljust(width) for cell, width in zip(cells, widths)).rstrip()
    if texts:
        print(line(header), file=sys.stderr)
    for cells in texts:
        print(line(cells))
    print(counted(len(rows), what), file=sys.stderr)


def run_runs(args, config: MimirConfig) -> None:
    with MimirQuery(config.db_path) as store:
        rows = []
        for run in store.runs(args.target):
            state = [f"stopped ({run.stop_reason or 'no reason given'})"] if run.complete is False else []
            state += [f"read {run.input_folder}"] if run.input_folder else []
            rows.append((run.time, run.folder, f"{run.format} v{run.format_version}", ", ".join(state)))
    print_table(("time", "run", "format", ""), rows, "run")


def run_names(args, config: MimirConfig) -> None:
    with MimirQuery(config.db_path) as store:
        names = store.latest(args.target, status=args.status)
    print_table(("name", "status", "checked", "first seen", "last seen", "dangles at"),
                [(n.name, n.status, n.time, n.first_seen, n.last_seen, n.dangling_target or "") for n in names], "name")


def run_history(args, config: MimirConfig) -> None:
    with MimirQuery(config.db_path) as store:
        sightings = store.history(args.target, args.host)
    if not sightings:
        print(f"no run of {args.target} ever checked {args.host}; that doesn't mean it doesn't exist", file=sys.stderr)
        return
    for sighting in sightings:
        dangles = f" (dangles at {sighting.dangling_target})" if sighting.dangling_target else ""
        unanswered = f" (no answer for {', '.join(sighting.failed_types)})" if sighting.failed_types else ""
        print(f"{sighting.time}  {sighting.status}{dangles}{unanswered}")
        for owner, rtype, value in sighting.records:
            print(f"    {owner}  {rtype}  {value}")
    print(f"checked by {counted(len(sightings), 'run')}", file=sys.stderr)


def run_findings(args, config: MimirConfig) -> None:
    with MimirQuery(config.db_path) as store:
        findings = store.findings(args.target, verdict=args.verdict)
    for f in findings:
        print(f"{f.verdict or 'not judged'}  {f.score if f.score is not None else '-'}  {f.name} -> {f.target}  ({f.kind}, {f.time})")
        if f.details.get("next_step"):
            print(f"    {f.details['next_step']}")
    print(counted(len(findings), "finding"), file=sys.stderr)


def run_changes(args, config: MimirConfig) -> None:
    with MimirQuery(config.db_path) as store:
        changes = store.changes(args.target)
    # a change to software says which (Argus's kinds about it have a product)
    print_table(("reported", "what", "name", "software"), [(change.reported, change.kind.replace("_", " "), change.name, " ".join((change.details["product"], "/".join(change.details["versions"]))).strip() if "product" in change.details else "")
                                                           for change in changes], "change")


def run_collected(args, config: MimirConfig) -> None:
    with MimirQuery(config.db_path) as store:
        found = store.collected(args.target)
        # by the last run that could tell: a later one without an answer doesn't change what is known
        state = {one.name: one.status for one in store.latest(args.target)} | {name: seen[-1].status for name, seen in store.timeline(args.target).sightings.items()}
    rows = []
    for name, said in found.items():
        exists = state.get(name)
        if args.missing and exists != "gone":
            continue
        rows.append((name, exists or "not checked", ", ".join(sorted({one.source for one in said})), "only *." if all(one.wildcard for one in said) else "",
                     max((one.valid_until for one in said if one.valid_until and not one.wildcard), default=None)))
    print_table(("name", "in DNS", "known by", "", "certificate until"), rows, "name")


def run_sites(args, config: MimirConfig) -> None:
    with MimirQuery(config.db_path) as store:
        sites = [site for site in store.sites(args.target) if args.all or site.status is not None]
    print_table(("status", "address", "title", "", "checked"), [(site.status, site.url, site.title, f"-> {site.redirect or site.final_url}" if site.redirect or site.final_url not in (None, site.url) else "", site.time)
                                                                for site in sites], "website")


def run_technologies(args, config: MimirConfig) -> None:
    with MimirQuery(config.db_path) as store:
        found = [(target, site) for target in ([args.target] if args.target else store.targets()) for site in store.software(target)]
    rows = [(product.name, ", ".join(product.versions) or None, site.url, *(() if args.target else (target,)), f"{product.certainty}%", site.time)
            for target, site in found for product in site.products
            if (product.shown or args.all) and (args.product is None or args.product.lower() in product.name.lower())]
    rows.sort(key=lambda row: row[0].lower())       # and within a product as they came: by target and address
    print_table(("product", "version", "address", *(() if args.target else ("target",)), "certainty", "checked"), rows, "find")


def run_export(args, config: MimirConfig) -> None:
    with MimirQuery(config.db_path) as store:
        known = store.last_known(args.target)
    pathlib.Path(args.output).write_text(json.dumps(known, indent=2, ensure_ascii=False) + "\n")
    existing = sum(len(known[key]) for key in ("resolved", "exist_without_ip", "dangling"))
    print(f"wrote what the store last knew of {args.target} to {args.output}: {counted(existing, 'existing name')}", file=sys.stderr)


COMMANDS = {"import": run_import, "rebuild": run_rebuild, "runs": run_runs, "names": run_names, "history": run_history,
            "findings": run_findings, "changes": run_changes, "collected": run_collected, "sites": run_sites, "technologies": run_technologies, "export": run_export}


def main() -> None:
    args = MimirCLI.parse_args()
    try:
        # a refused file is a message, not a traceback: the checks exist to say what's wrong with it
        COMMANDS[args.command](args, MimirCLI.build_config(args))
        code = 0
        sys.stdout.flush()
    except (ValueError, FileNotFoundError, sqlite3.OperationalError) as error:     # the last: e.g. "database is locked"
        print(f"mimir: error: {error}", file=sys.stderr)
        code = 2
    except BrokenPipeError:
        # the reader stopped reading (`mimir names acme | head`): not a mistake. stdout goes nowhere from here, so
        # Python doesn't run into the closed pipe once more when it exits
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        code = 0
    sys.exit(code)


if __name__ == "__main__":
    # `python -m Mimir.Mimir`; the usual ways in are `mimir` and `python -m Mimir` (__main__.py)
    main()
