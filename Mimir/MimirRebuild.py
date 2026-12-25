# Building the database again from the run folders, which are the record (the project plan's decision S1b): after a change of its tables,
# or when it was damaged.
from Mimir.MimirImport import Imported, run_with_content, write_run
from Mimir.MimirIO import UNFINISHED, kept_run
from Mimir.MimirSchema import is_database, open_db
from dataclasses import dataclass
import pathlib
import sqlite3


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
