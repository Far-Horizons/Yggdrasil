# Questions to the store (decision ST7): the read API every other module uses, so the SQL stays in Mimir.
#   with MimirQuery(config.db_path) as store:
#       for name in store.latest("canterbury", status="dangling"): ...
#
# What the answers can and can't say (decision ST6): a name is only ever judged by the runs that checked it. A run that
# doesn't mention a name didn't check it, so it never counts against it; only a sighting with status "gone" means gone.
from dataclasses import dataclass
from Mimir.MimirSchema import STATUSES, open_for_reading
import json
import pathlib
import sqlite3

# the statuses that say a name existed in that run; "unverified" may be a wildcard's answer, "failed" says nothing
EXISTED = ("resolved", "no_ip", "dangling")
# Charon's verdicts, most serious first: the order findings come in (tests/test_file_formats.py keeps it equal to Charon's)
VERDICTS = ("claimable", "edge_case", "needs_review", "not_claimable")

# when a run happened: when its file was written, or, for a file that doesn't say, when it was imported. Both are UTC
# texts like 2026-12-19T03:35:13Z, which sort as times. Runs of the same second go by their order of import
RUN_TIME = "COALESCE(runs.generated_at, runs.imported_at)"
NEWEST_FIRST = f"{RUN_TIME} DESC, runs.id DESC"


@dataclass(frozen=True)
class Run:
    folder: str                 # the run folder's name, which is also how a run is called
    format: str
    format_version: int
    time: str
    complete: bool | None       # False: the module's run was stopped; None: the format doesn't say (takeover)
    stop_reason: str | None
    input_folder: str | None    # a takeover run: the resolved run it read, when that is known


@dataclass(frozen=True)
class NameState:
    name: str
    status: str                 # in the most recent run that checked it
    time: str                   # when that was
    first_seen: str | None      # the first and last run in which it existed (EXISTED); None: never
    last_seen: str | None
    dangling_target: str | None


@dataclass(frozen=True)
class Sighting:
    run: str
    time: str
    status: str
    source: str | None
    dangling_target: str | None
    records: tuple[tuple[str, str, str], ...]       # (owner, rtype, value), in the order of the file
    failed_types: tuple[str, ...]                   # record types that never got an answer


@dataclass(frozen=True)
class StoredFinding:
    run: str
    time: str
    name: str
    kind: str
    target: str | None
    verdict: str | None
    score: int | None
    verdict_from: str | None
    details: dict               # the rest of the finding, as Charon wrote it


class MimirQuery:
    """The store, opened for reading only. A target or status it doesn't know is a ValueError, never an empty answer:
    an empty answer means "nothing", and a typo shouldn't look like that."""

    def __init__(self, db_path: str | pathlib.Path):
        self.conn = open_for_reading(db_path)

    def __enter__(self) -> "MimirQuery":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def close(self) -> None:
        self.conn.close()

    def _target_id(self, target: str) -> int:
        row = self.conn.execute("SELECT id FROM targets WHERE name = ?", (target,)).fetchone()
        if row is None:
            known = ", ".join(row["name"] for row in self.conn.execute("SELECT name FROM targets ORDER BY name"))
            raise ValueError(f"nothing is imported for a target called {target!r}; the store has: {known or 'no targets yet'}")
        return row["id"]

    def runs(self, target: str) -> list[Run]:
        # every imported run, oldest first
        rows = self.conn.execute(f"""
            SELECT runs.*, {RUN_TIME} AS time, input.folder AS input_folder
            FROM runs LEFT JOIN runs AS input ON input.id = runs.input_run_id
            WHERE runs.target_id = ?
            ORDER BY time, runs.id""", (self._target_id(target),))
        return [Run(folder=row["folder"], format=row["format"], format_version=row["format_version"], time=row["time"],
                    complete=None if row["complete"] is None else bool(row["complete"]), stop_reason=row["stop_reason"],
                    input_folder=row["input_folder"]) for row in rows]

    def latest(self, target: str, status: str | None = None) -> list[NameState]:
        # every name ever checked, with what the most recent run that checked it said, by name.
        # status: only the names whose latest status it is (not the names that once had it)
        if status is not None:
            known("status", status, STATUSES)
        existed = f"CASE WHEN sightings.status IN ({', '.join('?' * len(EXISTED))}) THEN {RUN_TIME} END"
        # one row per name and run, numbered from the newest; the first and last time it existed are over all its rows
        rows = self.conn.execute(f"""
            SELECT * FROM (
                SELECT names.name, sightings.status, sightings.dangling_target, {RUN_TIME} AS time,
                       ROW_NUMBER() OVER (PARTITION BY names.id ORDER BY {NEWEST_FIRST}) AS newest,
                       MIN({existed}) OVER (PARTITION BY names.id) AS first_seen,
                       MAX({existed}) OVER (PARTITION BY names.id) AS last_seen
                FROM names
                JOIN sightings ON sightings.name_id = names.id
                JOIN runs ON runs.id = sightings.run_id
                WHERE names.target_id = ?)
            WHERE newest = 1 AND (? IS NULL OR status = ?)
            ORDER BY name""", (*EXISTED, *EXISTED, self._target_id(target), status, status))
        return [NameState(name=row["name"], status=row["status"], time=row["time"], first_seen=row["first_seen"],
                          last_seen=row["last_seen"], dangling_target=row["dangling_target"]) for row in rows]

    def history(self, target: str, name: str) -> list[Sighting]:
        # what each run that checked the name said about it, oldest first; empty: no run ever checked it
        target_id = self._target_id(target)
        name_row = self.conn.execute("SELECT id FROM names WHERE target_id = ? AND name = ?", (target_id, name.lower().rstrip("."))).fetchone()
        if name_row is None:
            return []
        records, failed = {}, {}        # per run
        for row in self.conn.execute("SELECT run_id, owner, rtype, value FROM records WHERE name_id = ? ORDER BY rowid", (name_row["id"],)):
            records.setdefault(row["run_id"], []).append((row["owner"], row["rtype"], row["value"]))
        for row in self.conn.execute("SELECT run_id, rtype FROM failures WHERE name_id = ? ORDER BY rtype", (name_row["id"],)):
            failed.setdefault(row["run_id"], []).append(row["rtype"])
        rows = self.conn.execute(f"""
            SELECT sightings.*, runs.folder, {RUN_TIME} AS time
            FROM sightings JOIN runs ON runs.id = sightings.run_id
            WHERE sightings.name_id = ?
            ORDER BY time, runs.id""", (name_row["id"],))
        return [Sighting(run=row["folder"], time=row["time"], status=row["status"], source=row["source"],
                         dangling_target=row["dangling_target"], records=tuple(records.get(row["run_id"], ())),
                         failed_types=tuple(failed.get(row["run_id"], ()))) for row in rows]

    def findings(self, target: str, verdict: str | None = None) -> list[StoredFinding]:
        # each name's findings from the most recent takeover run that judged it (a dangling wildcard can have several in
        # one run, one per target), most serious first. verdict: only the ones whose latest verdict it is
        if verdict is not None:
            known("verdict", verdict, VERDICTS)
        rows = self.conn.execute(f"""
            SELECT * FROM (
                SELECT findings.*, runs.folder, {RUN_TIME} AS time,
                       DENSE_RANK() OVER (PARTITION BY findings.name ORDER BY {NEWEST_FIRST}) AS newest
                FROM findings JOIN runs ON runs.id = findings.run_id
                WHERE runs.target_id = ?)
            WHERE newest = 1 AND (? IS NULL OR verdict = ?)""", (self._target_id(target), verdict, verdict))
        found = [StoredFinding(run=row["folder"], time=row["time"], name=row["name"], kind=row["kind"], target=row["target"],
                               verdict=row["verdict"], score=row["score"], verdict_from=row["verdict_from"],
                               details=json.loads(row["details"])) for row in rows]
        return sorted(found, key=lambda f: (VERDICTS.index(f.verdict) if f.verdict in VERDICTS else len(VERDICTS),
                                            -(f.score or 0), f.name, f.target or ""))


def known(what: str, value: str, values: tuple[str, ...]) -> None:
    if value not in values:
        raise ValueError(f"{value!r} isn't a {what}; it's one of {', '.join(values)}")
