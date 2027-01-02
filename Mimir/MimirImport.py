# Importing a module's output file: checked, copied into its run folder, and written as rows in one transaction, so a
# file is in the database completely or not at all (decisions ST3, ST4, ST8).
from dataclasses import dataclass, field
from datetime import datetime
from Heimdall.HeimdallTarget import Target
from Mimir.MimirFormats import FORMATS, as_flag, names_about, without
from Mimir.MimirIO import (RUN_FILE, UNFINISHED, OutputFile, describe_run, folder_name, free_name, keep, keep_what_goes_with, make_run_folder, read_output,
                           remove_run_folder, timestamp, utc_now)
from common.scope import in_scope
import pathlib
import sqlite3


# what a file missing part of its shape runs into, wherever that shows: reading it, or a rule of the database itself
SHAPE_ERRORS = (KeyError, TypeError, AttributeError, sqlite3.IntegrityError)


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
        missing = keep_what_goes_with(output, folder)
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
                "complete, stop_reason, wildcards_checked, signatures, model, same_look, reader_version, input_run_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (target_id, folder.name, output.format, output.format_version, output.generated_at, imported_at, source_path,
                 output.sha256, as_flag(output.data.get("complete")), output.data.get("stop_reason"),
                 as_flag(output.data.get("wildcards_checked")), output.data.get("signatures"), output.data.get("model"), output.data.get("same_look"), output.data.get("reader_version"), input_run_id)).lastrowid
            counts = FORMATS[output.format].rows(conn, run_id, target_id, without(output.format, output.data, left_out))
    except SHAPE_ERRORS as error:
        raise wrong_shape(output, error) from None
    if left_out:
        notes.append(f"left out {len(left_out)} names that aren't in {target_name}'s scope: {some_of(left_out)}")
    return Imported(run_id=run_id, folder=folder, format=output.format, format_version=output.format_version, counts=counts, notes=notes)


def wrong_shape(output: OutputFile, error: Exception) -> ValueError:
    return ValueError(f"{output.path} isn't shaped like a {output.format} file ({type(error).__name__}: {error})")


def input_run(conn: sqlite3.Connection, target_id: int, output: OutputFile) -> tuple[int | None, list[str]]:
    # decision MP4: a takeover run points at the resolved run it read, and a technologies or looks run at the web run, found by when that file was written. No link when
    # that run isn't there, or when two were written in the same second: a missing link is better than a wrong one
    reads = FORMATS[output.format].made_from
    if reads is None:
        return None, []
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
        names = names_about(output.format, output.data)
        outside = sorted({name for name in names if not in_scope(name, target.scope, target.scope_exclude)})
    except SHAPE_ERRORS as error:
        raise wrong_shape(output, error) from None
    if outside and len(outside) == len(set(names)):
        raise ValueError(f"{output.path} has only names outside {target.name}'s scope ({some_of(outside)}); is it the right target?")
    return outside


def some_of(names: list[str]) -> str:
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def target_row(conn: sqlite3.Connection, name: str) -> int:
    conn.execute("INSERT OR IGNORE INTO targets (name) VALUES (?)", (name,))
    return conn.execute("SELECT id FROM targets WHERE name = ?", (name,)).fetchone()["id"]
