# Importing a module's output file: checked, copied into its run folder, and written as rows in one transaction, so a
# file is in the database completely or not at all (decisions ST3, ST4, ST8).
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from Heimdall.HeimdallTarget import Target
from Mimir.MimirIO import (RUN_FILE, UNFINISHED, OutputFile, describe_run, folder_name, free_name, keep, keep_pages, kept_run, make_run_folder, read_output,
                           remove_run_folder, timestamp, utc_now)
from Mimir.MimirSchema import is_database, open_db
from common.scope import in_scope
import json
import pathlib
import sqlite3

# the parts of a finding that are columns of their own; the rest goes into `details` (decision ST4)
FINDING_COLUMNS = ("name", "kind", "target", "verdict", "score", "verdict_from")

# the format each of these reads: its run points at the run that wrote the file
READS = {"takeover": "resolved", "technologies": "web"}

# what a file missing part of its shape runs into, wherever that shows: reading it, or a rule of the database itself
SHAPE_ERRORS = (KeyError, TypeError, AttributeError, sqlite3.IntegrityError)

# a name's one status in a run, from the lists of resolved.json in this order: a name that resolved (or exists without
# an address, or dangles) can also be in `failed` for another record type, and keeps the stronger status; its failed
# record types go into `failures` either way
STATUS_LISTS = (("resolved", "resolved"), ("exist_without_ip", "no_ip"), ("dangling", "dangling"), ("unverified", "unverified"))


@dataclass
class Imported:
    run_id: int
    folder: pathlib.Path
    format: str
    format_version: int
    counts: dict[str, int]      # resolved: names per status; takeover: findings per verdict; changes, collected: how many
    notes: list[str] = field(default_factory=list)      # what the user should know, e.g. a link that couldn't be made


def runs_dir(target: Target) -> pathlib.Path:
    # the run folders live in the target's own folder, next to its target.toml (Heimdall's decision R4)
    return pathlib.Path(target.path).parent / "runs"


def import_file(conn: sqlite3.Connection, target: Target, path: str | pathlib.Path, now: datetime | None = None) -> Imported:
    # a new file: checked, copied into a run folder of its own, and written as rows
    output = read_output(path)
    already = run_with_content(conn, target.name, output.sha256)
    if already is not None:
        raise ValueError(f"{output.path} was already imported for {target.name}, as run {already}")
    outside = outside_scope(output, target)

    now = now or utc_now()
    folder = make_run_folder(runs_dir(target), folder_name(output.generated_at, output.format, now))
    try:
        keep(output, folder, timestamp(now), outside)
        missing = keep_pages(output, folder)
        imported = write_run(conn, target.name, output, folder, timestamp(now), str(output.path.resolve()), outside)
        imported.notes += [missing] if missing else []
        return imported
    except BaseException:
        remove_run_folder(folder)       # rows and folder together, or neither
        raise


def import_in_place(conn: sqlite3.Connection, target: Target, path: str | pathlib.Path, now: datetime | None = None) -> Imported:
    # a file a module wrote straight into the target's runs folder, in a folder that starts with a dot (Skuld's decision OR7):
    # the same checks and the same rows as import_file, but nothing is copied: the folder gets its real name.
    # Whatever goes wrong, the module's file stays where it is
    output = read_output(path)
    working = output.path.resolve().parent
    if working.parent != runs_dir(target).resolve() or not working.name.startswith(UNFINISHED) or output.path.name != f"{output.format}.json":
        raise ValueError(f"{output.path} isn't in place: that takes {runs_dir(target)}/{UNFINISHED}<name>/{output.format}.json")
    already = run_with_content(conn, target.name, output.sha256)
    if already is not None and not (working.parent / already).exists():
        # an import that was killed between its rows and the folder's name: only the name is missing
        working.rename(working.parent / already)
        run_id = conn.execute("SELECT runs.id FROM runs JOIN targets ON targets.id = runs.target_id WHERE targets.name = ? AND runs.folder = ?", (target.name, already)).fetchone()["id"]
        return Imported(run_id=run_id, folder=working.parent / already, format=output.format, format_version=output.format_version, counts={}, notes=["it was in the store already: an earlier import was cut off at the very end"])
    if already is not None:
        raise ValueError(f"{output.path} was already imported for {target.name}, as run {already}")
    outside = outside_scope(output, target)

    now = now or utc_now()
    folder = free_name(working.parent, folder_name(output.generated_at, output.format, now))
    source_path = str(folder / output.path.name)        # it was never anywhere else
    try:
        describe_run(output, working, timestamp(now), source_path, outside)
        # the name last: killed in between, the folder still starts with a dot, so whoever cleans up (Skuld) finds it and
        # imports it again. A folder with its real name and no rows would never be looked at
        imported = write_run(conn, target.name, output, folder, timestamp(now), source_path, outside)
    except BaseException:
        (working / RUN_FILE).unlink(missing_ok=True)
        raise
    working.rename(folder)
    return imported


def run_with_content(conn: sqlite3.Connection, target_name: str, sha256: str) -> str | None:
    # the run folder this content was already imported as for this target, if it was
    row = conn.execute("SELECT runs.folder FROM runs JOIN targets ON targets.id = runs.target_id "
                       "WHERE targets.name = ? AND runs.sha256 = ?", (target_name, sha256)).fetchone()
    return row["folder"] if row is not None else None


def write_run(conn: sqlite3.Connection, target_name: str, output: OutputFile, folder: pathlib.Path, imported_at: str,
              source_path: str, left_out: list[str] = ()) -> Imported:
    # one kept file as rows, in one transaction. An import and a rebuild both end here, so they can't differ
    try:
        with conn:      # one transaction: committed at the end of the block, rolled back on any error in it
            target_id = target_row(conn, target_name)
            input_run_id, notes = input_run(conn, target_id, output)
            run_id = conn.execute(
                "INSERT INTO runs (target_id, folder, format, format_version, generated_at, imported_at, source_path, sha256, "
                "complete, stop_reason, wildcards_checked, signatures, input_run_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (target_id, folder.name, output.format, output.format_version, output.generated_at, imported_at, source_path,
                 output.sha256, as_flag(output.data.get("complete")), output.data.get("stop_reason"),
                 as_flag(output.data.get("wildcards_checked")), output.data.get("signatures"), input_run_id)).lastrowid
            counts = IMPORTERS[output.format](conn, run_id, target_id, without(output, left_out))
    except SHAPE_ERRORS as error:
        raise wrong_shape(output, error) from None
    if left_out:
        notes.append(f"left out {len(left_out)} names that aren't in {target_name}'s scope: {some_of(left_out)}")
    return Imported(run_id=run_id, folder=folder, format=output.format, format_version=output.format_version, counts=counts, notes=notes)


def wrong_shape(output: OutputFile, error: Exception) -> ValueError:
    return ValueError(f"{output.path} isn't shaped like a {output.format} file ({type(error).__name__}: {error})")


def input_run(conn: sqlite3.Connection, target_id: int, output: OutputFile) -> tuple[int | None, list[str]]:
    # decision MP4: a takeover run points at the resolved run it read, and a technologies run at the web run, found by when that file was written. No link when
    # that run isn't there, or when two were written in the same second: a missing link is better than a wrong one
    if output.format not in READS:
        return None, []
    reads = READS[output.format]
    if output.data["input"].get("from_store"):
        # it read what the store last knew, not a run: there is nothing to link to
        return None, ["based on what the store last knew, not on a fresh resolved.json"]
    read_at = output.data["input"].get("generated_at")
    found = conn.execute("SELECT id FROM runs WHERE target_id = ? AND format = ? AND generated_at = ?",
                         (target_id, reads, read_at)).fetchall()
    if len(found) == 1:
        return found[0]["id"], []
    if found:
        return None, [f"not linked to the {reads}.json it read: {len(found)} runs were written at {read_at}"]
    return None, [f"not linked to the {reads}.json it read (written {read_at}): that one isn't imported. "
                  f"If you still have it, import it and run `mimir rebuild`"]


def outside_scope(output: OutputFile, target: Target) -> list[str]:
    # The names the file is about that aren't in the target's scope. They are left out, with a note (the logic review's decision
    # RV6): an exclusion that was added while a run went on would otherwise cost the whole run. When nothing is in scope it is
    # the wrong target, so then the file is refused (ST8). Record values (a CNAME's target) may lie anywhere and aren't checked
    try:
        names = names_about(output)
        outside = sorted({name for name in names if not in_scope(name, target.scope, target.scope_exclude)})
    except SHAPE_ERRORS as error:
        raise wrong_shape(output, error) from None
    if outside and len(outside) == len(set(names)):
        raise ValueError(f"{output.path} has only names outside {target.name}'s scope ({some_of(outside)}); is it the right target?")
    return outside


def some_of(names: list[str]) -> str:
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def without(output: OutputFile, names: list[str]) -> dict:
    # the file's content without what it says about these names, called as names_about calls them
    if not names:
        return output.data
    gone, data = set(names), dict(output.data)
    for key in {"takeover": ("findings",), "changes": ("changes",), "collected": ("names",), "web": ("sites", "certificate_names"), "technologies": ("sites",)}.get(output.format, (*(key for key, _ in STATUS_LISTS), "failed")):
        data[key] = [one for one in data.get(key, []) if one["name"] not in gone]
    if output.format == "resolved":
        data["gone"] = [name for name in data.get("gone", []) if name not in gone]
        data["wildcards"] = [one for one in data.get("wildcards", []) if f"*.{one['name']}" not in gone]
        data["unknown_parents"] = [parent for parent in data.get("unknown_parents", []) if f"*.{parent}" not in gone]
    return data


def names_about(output: OutputFile) -> list[str]:
    data = output.data
    if output.format in ("takeover", "changes"):
        # a wildcard is called "*.parent" in both, which asks the scope the right question by itself: are the names below it in scope?
        return [one["name"] for one in data["findings" if output.format == "takeover" else "changes"]]
    if output.format == "collected":
        return [one["name"] for one in data["names"]]
    if output.format == "web":
        return [one["name"] for one in data["sites"] + data["certificate_names"]]
    if output.format == "technologies":
        return [one["name"] for one in data["sites"]]
    names = [entry["name"] for key, _ in STATUS_LISTS for entry in data.get(key, [])]
    names += list(data.get("gone", []))
    names += [entry["name"] for entry in data.get("failed", [])]
    # a parent was only probed for names below it, and needn't be in scope itself (example.com, with scope *.example.com)
    names += [f"*.{wildcard['name']}" for wildcard in data.get("wildcards", [])]
    names += [f"*.{parent}" for parent in data.get("unknown_parents", [])]
    return names


def target_row(conn: sqlite3.Connection, name: str) -> int:
    conn.execute("INSERT OR IGNORE INTO targets (name) VALUES (?)", (name,))
    return conn.execute("SELECT id FROM targets WHERE name = ?", (name,)).fetchone()["id"]


def name_row(conn: sqlite3.Connection, target_id: int, name: str) -> int:
    # the name as a thing: added the first time it's seen for this target, the same row ever after
    conn.execute("INSERT OR IGNORE INTO names (target_id, name) VALUES (?, ?)", (target_id, name))
    return conn.execute("SELECT id FROM names WHERE target_id = ? AND name = ?", (target_id, name)).fetchone()["id"]


def as_flag(value) -> int | None:
    return None if value is None else int(bool(value))


def import_resolved(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a resolved.json (Huginn or Proteus) as sightings, records, failures, wildcards and unknown parents.
    # Not as rows (decision ST4): the generated names that don't exist (not in the file), liars and other diagnostics
    # about our own tools (kept in the file)
    status_of: dict[str, str] = {}
    ids: dict[str, int] = {}

    def sight(name: str, status: str, source: str | None, dangling_target: str | None = None) -> int:
        ids[name] = name_row(conn, target_id, name)
        conn.execute("INSERT INTO sightings (run_id, name_id, status, source, dangling_target) VALUES (?, ?, ?, ?, ?)",
                     (run_id, ids[name], status, source, dangling_target))
        status_of[name] = status
        return ids[name]

    for key, status in STATUS_LISTS:
        for entry in data.get(key, []):
            if entry["name"] in status_of:
                continue
            name_id = sight(entry["name"], status, entry.get("source"), entry.get("target") if status == "dangling" else None)
            conn.executemany("INSERT INTO records (run_id, name_id, owner, rtype, value) VALUES (?, ?, ?, ?, ?)",
                             [(run_id, name_id, r["owner"], r["rtype"], r["value"]) for r in entry.get("records", [])])
    for name in data.get("gone", []):
        if name not in status_of:
            sight(name, "gone", None)       # known or collected: the file doesn't say which
    for failure in data.get("failed", []):
        name = failure["name"]
        if name not in status_of:
            sight(name, "failed", failure.get("source"))
        conn.execute("INSERT INTO failures (run_id, name_id, rtype, fails) VALUES (?, ?, ?, ?)",
                     (run_id, ids.get(name) or name_row(conn, target_id, name), failure["rtype"], failure["fails"]))
    for wildcard in data.get("wildcards", []):
        conn.execute("INSERT INTO wildcards (run_id, parent, rejected) VALUES (?, ?, ?)", (run_id, wildcard["name"], wildcard["rejected"]))
        answers = [("ip", ip) for ip in wildcard.get("ips", [])] + [("dangling_target", t) for t in wildcard.get("dangling_targets", [])]
        conn.executemany("INSERT INTO wildcard_answers (run_id, parent, kind, value) VALUES (?, ?, ?, ?)",
                         [(run_id, wildcard["name"], kind, value) for kind, value in answers])
    conn.executemany("INSERT INTO unknown_parents (run_id, parent) VALUES (?, ?)",
                     [(run_id, parent) for parent in data.get("unknown_parents", [])])
    return dict(Counter(status_of.values()))


def import_takeover(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a takeover.json (Charon) as findings: what every question asks about as columns, the rest (evidence, opinions,
    # chain, DNS and HTTP results, next step) as JSON text, since its shape is Charon's own (decision ST4)
    for finding in data["findings"]:
        details = {key: value for key, value in finding.items() if key not in FINDING_COLUMNS}
        conn.execute("INSERT INTO findings (run_id, name, kind, target, verdict, score, verdict_from, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (run_id, *(finding[column] for column in FINDING_COLUMNS), json.dumps(details, ensure_ascii=False)))
    return dict(Counter(finding["verdict"] for finding in data["findings"]))


def import_changes(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a changes.json (Argus): what it reported, and the runs it covered, which is where its next report goes on from
    if data["asked_since"] is not None:
        raise ValueError(f"this report was made for a time asked for by hand (--since, {data['asked_since']}), so it isn't one of the series "
                         f"the store keeps; `argus` without --since makes one that is")
    for change in data["changes"]:
        details = {key: value for key, value in change.items() if key not in ("name", "kind", "time", "run")}
        conn.execute("INSERT INTO changes (run_id, name, kind, time, shown_by, details) VALUES (?, ?, ?, ?, ?, ?)",
                     (run_id, change["name"], change["kind"], change["time"], change["run"], json.dumps(details, ensure_ascii=False)))
    conn.executemany("INSERT INTO reported_runs (run_id, folder) VALUES (?, ?)", [(run_id, folder) for folder in data["runs"]])
    return {"changes": len(data["changes"])}


def import_collected(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a collected.json (Vor): which outside source knows which name. What became of each source is in the kept file
    knows_from = {source["source"]: source["knows_from"] for source in data["sources"]}
    for entry in data["names"]:
        name_id = name_row(conn, target_id, entry["name"])
        conn.executemany("INSERT INTO collected (run_id, name_id, source, knows_from, wildcard, first_seen, last_seen, valid_until) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         [(run_id, name_id, one["source"], knows_from[one["source"]], as_flag(one["wildcard"]), one["first_seen"], one["last_seen"], one["valid_until"])
                          for one in entry["found_by"]])
    return {"collected": len(data["names"])}


# the parts of a site that are columns of their own; the rest goes into `details`
SITE_COLUMNS = ("url", "status", "error", "final_url", "redirect", "title", "firewall", "page")


def import_web(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a web.json (Muninn): what answered at each address. The names on the certificates go with the ones outside sources know
    # (`collected`): they are names somebody uses, and whether they exist is for Huginn (Muninn's decision HP10)
    for site in data["sites"]:
        details = {key: value for key, value in site.items() if key not in (*SITE_COLUMNS, "name", "as_browser")}
        until = site["certificate"]["valid_until"] if site["certificate"] is not None else None
        conn.execute(f"INSERT INTO sites (run_id, name_id, {', '.join(SITE_COLUMNS)}, as_browser, certificate_until, details) VALUES ({', '.join('?' * (len(SITE_COLUMNS) + 5))})",
                     (run_id, name_row(conn, target_id, site["name"]), *(site[column] for column in SITE_COLUMNS), as_flag(site["as_browser"]), until, json.dumps(details, ensure_ascii=False)))
    conn.executemany("INSERT INTO collected (run_id, name_id, source, knows_from, wildcard, first_seen, valid_until) VALUES (?, ?, 'muninn', 'certificates', ?, ?, ?)",
                     [(run_id, name_row(conn, target_id, one["name"]), as_flag(one["wildcard"]), one["valid_from"], one["valid_until"]) for one in data["certificate_names"]])
    return {"websites": sum(site["status"] is not None for site in data["sites"]), "silent": sum(site["status"] is None for site in data["sites"])}


def import_technologies(conn: sqlite3.Connection, run_id: int, target_id: int, data: dict) -> dict[str, int]:
    # a technologies.json (Kuebiko): what software it recognised at each place where answers come from, and that it looked at the others
    for site in data["sites"]:
        details = {key: value for key, value in site.items() if key not in ("name", "url", "status", "firewall", "products")}
        conn.execute("INSERT INTO software_sites (run_id, name_id, url, status, firewall, details) VALUES (?, ?, ?, ?, ?, ?)",
                     (run_id, name_row(conn, target_id, site["name"]), site["url"], site["status"], site["firewall"], json.dumps(details, ensure_ascii=False)))
        for product in site["products"]:
            details = {key: product[key] for key in ("kinds", "implied_by", "signs")}
            conn.execute("INSERT INTO software (run_id, url, product, versions, cpe, certainty, shown, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (run_id, site["url"], product["name"], json.dumps(product["versions"], ensure_ascii=False), product["cpe"], product["certainty"], as_flag(product["shown"]), json.dumps(details, ensure_ascii=False)))
    return {"looked_at": len(data["sites"]), "products": len({product["name"] for site in data["sites"] for product in site["products"] if product["shown"]})}


IMPORTERS = {"resolved": import_resolved, "takeover": import_takeover, "changes": import_changes, "collected": import_collected, "web": import_web, "technologies": import_technologies}


@dataclass
class Rebuilt:
    imported: list[tuple[str, Imported]]        # (target name, run), oldest first
    notes: list[str]


def rebuild(db_path: str | pathlib.Path, targets_path: str | pathlib.Path) -> Rebuilt:
    # the database again from the run folders (the project plan's decision S1b, and MP5). Built beside the old one, which is only replaced once
    # every folder is in: a folder that can't be read stops the rebuild and leaves the old database as it was.
    # The scope isn't checked again: it was when the file was imported, and a scope narrowed since doesn't undo history
    db_path = pathlib.Path(db_path)
    folders = run_folders(targets_path)
    if not folders:
        raise ValueError(f"no run folders under {targets_path} (<target>/runs/<run>): nothing to rebuild from")
    if db_path.exists() and not is_database(db_path):
        raise ValueError(f"{db_path} isn't a SQLite database, so a rebuild won't replace it; if it should be one, remove it first")

    building = db_path.with_name(db_path.name + ".rebuilding")
    building.unlink(missing_ok=True)            # left by a rebuild that was killed
    rebuilt = Rebuilt(imported=[], notes=[])
    try:
        conn = open_db(building)
        try:
            for target_name, folder in folders:
                output, info = kept_run(folder)
                already = run_with_content(conn, target_name, output.sha256)
                if already is not None:
                    rebuilt.notes.append(f"{target_name}: {folder.name} holds the same file as {already}, skipped")
                    continue
                rebuilt.imported.append((target_name, write_run(conn, target_name, output, folder, info["imported_at"], info["source_path"], info["left_out"])))
        finally:
            conn.close()
        kept = {(target_name, folder.name) for target_name, folder in folders}
        rebuilt.notes += [f"{target_name}: {folder} was in the old database, but its run folder is gone, so it isn't in the new one"
                          for target_name, folder in runs_in(db_path) if (target_name, folder) not in kept]
        # a journal left by a crash belongs to the old database: SQLite would apply it to the new one
        db_path.with_name(db_path.name + "-journal").unlink(missing_ok=True)
        building.replace(db_path)
    except BaseException:
        building.unlink(missing_ok=True)
        raise
    return rebuilt


def run_folders(targets_path: str | pathlib.Path) -> list[tuple[str, pathlib.Path]]:
    # every target's run folders, oldest first (their names start with the time): a takeover run comes after the
    # resolved run it read, so it can be linked to it. Not the ones a module is still writing in
    folders = [folder for folder in pathlib.Path(targets_path).glob("*/runs/*") if folder.is_dir() and not folder.name.startswith(UNFINISHED)]
    return [(folder.parent.parent.name, folder) for folder in sorted(folders, key=lambda folder: (folder.name, str(folder)))]


def runs_in(db_path: pathlib.Path) -> list[tuple[str, str]]:
    # (target, run folder) of every run in the database being replaced, as far as it can still be read: it may have
    # another schema version, or be damaged, which is what a rebuild is for
    if not db_path.exists():
        return []
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute("SELECT targets.name, runs.folder FROM runs JOIN targets ON targets.id = runs.target_id ORDER BY runs.id").fetchall()
    except sqlite3.DatabaseError:
        return []
    finally:
        conn.close()
