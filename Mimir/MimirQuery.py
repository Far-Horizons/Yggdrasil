# Questions to the store (decision ST7): the read API every other module uses, so the SQL stays in Mimir.
#   with MimirQuery(config.db_path) as store:
#       for name in store.latest("canterbury", status="dangling"): ...
#
# What the answers can and can't say (decision ST6): a name is only ever judged by the runs that checked it. A run that
# doesn't mention a name didn't check it, so it never counts against it; only a sighting with status "gone" means gone.
from dataclasses import dataclass, field
from Mimir.MimirIO import timestamp, utc_now
from Mimir.MimirSchema import STATUSES, NeedsRebuild, open_for_reading
import contextlib
import json
import pathlib
import sqlite3

# the statuses that say a name existed in that run; "unverified" may be a wildcard's answer, "failed" says nothing
EXISTED = ("resolved", "no_ip", "dangling")
CONCLUSIVE = (*EXISTED, "gone")     # and the ones that say whether it does
# Charon's verdicts, most serious first: the order findings come in (tests/test_file_formats.py keeps it equal to Charon's)
VERDICTS = ("claimable", "edge_case", "needs_review", "not_claimable")

# the formats of runs that say something about the target
ABOUT_TARGET = ("resolved", "takeover", "collected", "web", "technologies")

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
    complete: bool | None       # False: the module's run was stopped; None: the file doesn't say (from before 2026-12-22)
    stop_reason: str | None
    input_folder: str | None    # a takeover run: the resolved run it read, when that is known; a technologies run: the web run
    wildcards_checked: bool | None = None       # a resolved run. False: its "no wildcards" says nothing; None: the file doesn't say
    signatures: str | None = None               # a technologies run: what it recognised software by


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

    @property
    def points_at(self) -> str | None:
        # what has to be claimed: the name the verdict's list recognised. Behind it a service can lead somewhere else every
        # time, so `target`, the end of the chain, would make the same finding a new one
        match = (self.details.get("providers") or {}).get(self.verdict_from)
        return match["host"] if match else self.target


@dataclass(frozen=True)
class StoredChange:
    reported: str               # when the report was made
    kind: str
    name: str
    time: str                   # when the run that showed it was made
    details: dict               # the rest of the change, as Argus wrote it


@dataclass(frozen=True)
class Collected:
    """What one outside source said about a name in one run (Vor). It doesn't mean that the name exists."""
    run: str
    time: str
    source: str
    knows_from: str             # "certificates" or "dns"
    wildcard: bool              # it was about "*.name", so not about the name itself
    first_seen: str | None      # days: 2026-12-25
    last_seen: str | None
    valid_until: str | None     # the last day of its certificate


@dataclass(frozen=True)
class StoredSite:
    """What answered at one address in one run (Muninn)."""
    run: str
    time: str
    name: str
    url: str                    # what was asked: https://www.example.com/
    status: int | None          # None: nothing answered
    error: str | None
    final_url: str | None
    redirect: str | None
    title: str | None
    as_browser: bool
    firewall: str | None
    page: str | None            # its name in the run's web.pages.zip
    certificate_until: str | None
    details: dict               # the rest, as Muninn wrote it


@dataclass(frozen=True)
class StoredProduct:
    name: str
    versions: tuple[str, ...]
    cpe: str | None
    certainty: int
    shown: bool                 # False: of a kind that says little about security
    details: dict               # its kinds, what implies it, and every sign of it, as Kuebiko wrote them


@dataclass(frozen=True)
class StoredSoftware:
    """What was recognised at one place in one run (Kuebiko)."""
    run: str
    time: str
    name: str
    url: str                    # where the answers came from: https://www.example.com/
    status: int
    firewall: str | None        # who answered in its place
    products: tuple[StoredProduct, ...]     # by name
    details: dict


@dataclass(frozen=True)
class Timeline:
    """Everything a target's runs said, in the order they happened: for comparing them (Argus)."""
    runs: list[Run]                             # the runs that say something about the target (ABOUT_TARGET)
    sightings: dict[str, list[Sighting]]        # per name, only the ones that could tell whether it exists (CONCLUSIVE)
    wildcards: dict[str, set[str]]              # per run: the parents that were a wildcard
    unknown_parents: dict[str, set[str]]        # per run: the parents whose probes never got an answer
    findings: list[StoredFinding]
    collected: dict[str, list[Collected]] = field(default_factory=dict)     # per name, what outside sources said
    sites: list[StoredSite] = field(default_factory=list)                   # what answered over HTTP, oldest first
    software: list[StoredSoftware] = field(default_factory=list)            # and what runs there, oldest first

    def looked_at(self, name: str) -> set[str]:
        """The resolved runs that could tell what this name is; for "*.parent": the ones that looked for a wildcard there. Huginn does
        that for the parent of every name it checks."""
        if not name.startswith("*."):
            return {sighting.run for sighting in self.sightings.get(name, [])}
        parent = name.removeprefix("*.")
        silent = {run.folder for run in self.runs if run.wildcards_checked is False} | {run for run, parents in self.unknown_parents.items() if parent in parents}
        return {sighting.run for below, seen in self.sightings.items() if below.partition(".")[2] == parent for sighting in seen} - silent

    def standing(self, runs: set[str]) -> list[StoredFinding]:
        """The findings that count after these runs: each name's from the last takeover run that judged it, unless that is over. It is
        when a later one read a file in which the name was looked at, and had nothing to say about it: the record was fixed. A run
        that was stopped adds to what was known, and ends nothing."""
        said: dict[str, dict[str, list[StoredFinding]]] = {}        # per run, per name
        for finding in self.findings:
            said.setdefault(finding.run, {}).setdefault(finding.name, []).append(finding)
        order = {run.folder: place for place, run in enumerate(self.runs) if run.folder in runs}
        now: dict[str, dict[tuple, StoredFinding]] = {}
        judged: dict[str, int] = {}         # when each name was last judged
        for run in self.runs:
            if run.folder not in order or run.format != "takeover":
                continue
            here = said.get(run.folder, {})
            for name, findings in here.items():
                fresh = {(finding.kind, finding.points_at): finding for finding in findings}
                now[name], judged[name] = (now.get(name, {}) | fresh if run.complete is False else fresh), order[run.folder]
            if run.complete is False:
                continue
            for name in now.keys() - here.keys():
                looked = self.looked_at(name)
                # without a link it read what the store knew: then a look since the last verdict is what it went by
                if run.input_folder in looked if run.input_folder is not None else any(judged[name] < order.get(folder, -1) < order[run.folder] for folder in looked):
                    del now[name]
        return [finding for findings in now.values() for finding in findings.values()]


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

    @contextlib.contextmanager
    def _one_moment(self):
        # everything asked in here is about the same moment, also when a run is imported meanwhile (which waits until this is done)
        if self.conn.in_transaction:
            yield
            return
        self.conn.execute("BEGIN")
        try:
            yield
        finally:
            self.conn.rollback()

    def _target_id(self, target: str) -> int:
        row = self.conn.execute("SELECT id FROM targets WHERE name = ?", (target,)).fetchone()
        if row is None:
            known = ", ".join(row["name"] for row in self.conn.execute("SELECT name FROM targets ORDER BY name"))
            raise ValueError(f"nothing is imported for a target called {target!r}; the store has: {known or 'no targets yet'}")
        return row["id"]

    def targets(self) -> list[str]:
        return [row["name"] for row in self.conn.execute("SELECT name FROM targets ORDER BY name")]

    def runs(self, target: str) -> list[Run]:
        # every imported run, oldest first
        rows = self.conn.execute(f"""
            SELECT runs.*, {RUN_TIME} AS time, input.folder AS input_folder
            FROM runs LEFT JOIN runs AS input ON input.id = runs.input_run_id
            WHERE runs.target_id = ?
            ORDER BY time, runs.id""", (self._target_id(target),))
        return [Run(folder=row["folder"], format=row["format"], format_version=row["format_version"], time=row["time"],
                    complete=None if row["complete"] is None else bool(row["complete"]), stop_reason=row["stop_reason"],
                    input_folder=row["input_folder"], wildcards_checked=None if row["wildcards_checked"] is None else bool(row["wildcards_checked"]), signatures=row["signatures"]) for row in rows]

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

    def timeline(self, target: str) -> Timeline:
        # all of it at once: comparing runs needs every name's history, and asking per name would take one question each. Of one
        # moment: a run that was imported halfway would be among the runs without its names, and count as told
        with self._one_moment():
            return self._timeline(target)

    def _timeline(self, target: str) -> Timeline:
        target_id = self._target_id(target)
        of_target = f"FROM runs JOIN sightings ON sightings.run_id = runs.id JOIN names ON names.id = sightings.name_id WHERE runs.target_id = ? AND sightings.status IN ({', '.join('?' * len(CONCLUSIVE))})"
        values = (target_id, *CONCLUSIVE)
        records, failed = {}, {}        # per (run, name)
        for row in self.conn.execute(f"SELECT records.* {of_target.replace('WHERE', 'JOIN records ON records.run_id = runs.id AND records.name_id = names.id WHERE')} ORDER BY records.rowid", values):
            records.setdefault((row["run_id"], row["name_id"]), []).append((row["owner"], row["rtype"], row["value"]))
        for row in self.conn.execute("SELECT failures.* FROM failures JOIN runs ON runs.id = failures.run_id WHERE runs.target_id = ? ORDER BY rtype", (target_id,)):
            failed.setdefault((row["run_id"], row["name_id"]), []).append(row["rtype"])
        sightings: dict[str, list[Sighting]] = {}
        for row in self.conn.execute(f"SELECT sightings.*, names.name, runs.folder, {RUN_TIME} AS time {of_target} ORDER BY time, runs.id", values):
            key = (row["run_id"], row["name_id"])
            sightings.setdefault(row["name"], []).append(Sighting(
                run=row["folder"], time=row["time"], status=row["status"], source=row["source"], dangling_target=row["dangling_target"],
                records=tuple(records.get(key, ())), failed_types=tuple(failed.get(key, ()))))

        def parents(table: str) -> dict[str, set[str]]:
            found: dict[str, set[str]] = {}
            for row in self.conn.execute(f"SELECT runs.folder, {table}.parent FROM {table} JOIN runs ON runs.id = {table}.run_id WHERE runs.target_id = ?", (target_id,)):
                found.setdefault(row["folder"], set()).add(row["parent"])
            return found
        findings = self.conn.execute(f"SELECT findings.*, runs.folder, {RUN_TIME} AS time FROM findings JOIN runs ON runs.id = findings.run_id "
                                     f"WHERE runs.target_id = ? ORDER BY time, runs.id, findings.id", (target_id,))
        return Timeline(runs=[run for run in self.runs(target) if run.format in ABOUT_TARGET], sightings=sightings, wildcards=parents("wildcards"),
                        unknown_parents=parents("unknown_parents"), findings=[stored_finding(row) for row in findings],
                        collected=self.collected(target), sites=self._sites(target), software=self._software(target))

    def reported_runs(self, target: str) -> set[str]:
        # the run folders that a report of Argus covered already
        rows = self.conn.execute("SELECT reported_runs.folder FROM reported_runs JOIN runs ON runs.id = reported_runs.run_id WHERE runs.target_id = ?", (self._target_id(target),))
        return {row["folder"] for row in rows}

    def changes(self, target: str) -> list[StoredChange]:
        # everything Argus ever reported, oldest report first and in each report's own order
        rows = self.conn.execute(f"SELECT changes.*, {RUN_TIME} AS reported FROM changes JOIN runs ON runs.id = changes.run_id "
                                 f"WHERE runs.target_id = ? ORDER BY reported, runs.id, changes.id", (self._target_id(target),))
        return [StoredChange(reported=row["reported"], kind=row["kind"], name=row["name"], time=row["time"], details=json.loads(row["details"])) for row in rows]

    def collected(self, target: str) -> dict[str, list[Collected]]:
        # every name an outside source ever gave, with what each one said in each run, oldest first; whether they exist or not
        rows = self.conn.execute(f"""
            SELECT collected.*, names.name, runs.folder, {RUN_TIME} AS time
            FROM collected JOIN names ON names.id = collected.name_id JOIN runs ON runs.id = collected.run_id
            WHERE runs.target_id = ?
            ORDER BY names.name, time, runs.id, collected.source, collected.wildcard""", (self._target_id(target),))
        found: dict[str, list[Collected]] = {}
        for row in rows:
            found.setdefault(row["name"], []).append(Collected(
                run=row["folder"], time=row["time"], source=row["source"], knows_from=row["knows_from"], wildcard=bool(row["wildcard"]),
                first_seen=row["first_seen"], last_seen=row["last_seen"], valid_until=row["valid_until"]))
        return found

    def _sites(self, target: str) -> list[StoredSite]:
        rows = self.conn.execute(f"""
            SELECT sites.*, names.name, runs.folder, {RUN_TIME} AS time
            FROM sites JOIN names ON names.id = sites.name_id JOIN runs ON runs.id = sites.run_id
            WHERE runs.target_id = ?
            ORDER BY time, runs.id, names.name, sites.url""", (self._target_id(target),))
        return [StoredSite(run=row["folder"], time=row["time"], name=row["name"], url=row["url"], status=row["status"], error=row["error"], final_url=row["final_url"], redirect=row["redirect"],
                           title=row["title"], as_browser=bool(row["as_browser"]), firewall=row["firewall"], page=row["page"], certificate_until=row["certificate_until"],
                           details=json.loads(row["details"])) for row in rows]

    def sites(self, target: str) -> list[StoredSite]:
        # every address that was ever asked, as the last run that asked it found it, by name
        latest = {site.url: site for site in self._sites(target)}
        return sorted(latest.values(), key=lambda site: (site.name, site.url))

    def _software(self, target: str) -> list[StoredSoftware]:
        target_id, products = self._target_id(target), {}
        for row in self.conn.execute("SELECT software.* FROM software JOIN runs ON runs.id = software.run_id WHERE runs.target_id = ? ORDER BY software.product COLLATE NOCASE, software.product", (target_id,)):
            products.setdefault((row["run_id"], row["url"]), []).append(StoredProduct(
                name=row["product"], versions=tuple(json.loads(row["versions"])), cpe=row["cpe"], certainty=row["certainty"], shown=bool(row["shown"]), details=json.loads(row["details"])))
        rows = self.conn.execute(f"""
            SELECT software_sites.*, names.name, runs.folder, {RUN_TIME} AS time
            FROM software_sites JOIN names ON names.id = software_sites.name_id JOIN runs ON runs.id = software_sites.run_id
            WHERE runs.target_id = ?
            ORDER BY time, runs.id, names.name, software_sites.url""", (target_id,))
        return [StoredSoftware(run=row["folder"], time=row["time"], name=row["name"], url=row["url"], status=row["status"], firewall=row["firewall"],
                               products=tuple(products.get((row["run_id"], row["url"]), ())), details=json.loads(row["details"])) for row in rows]

    def software(self, target: str) -> list[StoredSoftware]:
        # every place that was ever looked at, as the last run that did found it, by name
        latest = {site.url: site for site in self._software(target)}
        return sorted(latest.values(), key=lambda site: (site.name, site.url))

    def ever_existed(self, target: str) -> list[str]:
        # the names that existed in at least one run: worth checking again, whatever the known file holds (Skuld's decision OR5)
        return [state.name for state in self.latest(target) if state.last_seen is not None]

    def last_known(self, target: str) -> dict:
        # the best the store knows about every name, in the shape of a resolved.json: input for a module whose usual input
        # couldn't be made (Skuld's decision OR6). Each name goes by the last run that could tell whether it exists; a later one
        # that got no answer (failed, unverified) doesn't take that away. Marked with from_store, so it can never come
        # back in as a new run
        target_id = self._target_id(target)
        rows = self.conn.execute(f"""
            SELECT * FROM (
                SELECT names.name, names.id AS name_id, sightings.*, {RUN_TIME} AS time,
                       ROW_NUMBER() OVER (PARTITION BY names.id ORDER BY {NEWEST_FIRST}) AS newest
                FROM names
                JOIN sightings ON sightings.name_id = names.id
                JOIN runs ON runs.id = sightings.run_id
                WHERE names.target_id = ? AND sightings.status IN ({', '.join('?' * len(CONCLUSIVE))}))
            WHERE newest = 1
            ORDER BY name""", (target_id, *CONCLUSIVE)).fetchall()
        wildcards = self._last_wildcards(target, target_id)
        if not rows and not wildcards:
            # not an empty list: whoever reads that would take it for "everything is gone"
            raise ValueError(f"no run could tell yet whether any name of {target} exists")
        lists = {"resolved": [], "no_ip": [], "dangling": []}
        for row in rows:
            if row["status"] == "gone":
                continue
            records = self.conn.execute("SELECT owner, rtype, value FROM records WHERE run_id = ? AND name_id = ? ORDER BY rowid", (row["run_id"], row["name_id"]))
            entry = {"name": row["name"], "source": row["source"], "records": [dict(record) for record in records]}
            if row["status"] == "dangling":
                entry["target"] = row["dangling_target"]
            lists[row["status"]].append(entry)
        return {"format": "resolved", "format_version": 1, "from_store": True, "generated_at": timestamp(utc_now()),
                "complete": True, "stop_reason": None, "unchecked": 0,
                "resolved": lists["resolved"], "exist_without_ip": lists["no_ip"], "dangling": lists["dangling"],
                "gone": [row["name"] for row in rows if row["status"] == "gone"], "failed": [],
                "wildcards_checked": True, "wildcards": wildcards, "unknown_parents": [], "unverified": [], "liars": []}

    def _last_wildcards(self, target: str, target_id: int) -> list[dict]:
        # per parent, the wildcard as the last run that found one saw it; without the ones a later run looked for and didn't find
        line = self.timeline(target)
        order = {run.folder: place for place, run in enumerate(line.runs)}

        def gone(row) -> bool:
            later = [run for run in line.looked_at(f"*.{row['parent']}") if order[run] > order[row["folder"]] and line.runs[order[run]].complete is not False]
            # a wildcard seen at several levels is in the file once, at the highest
            return any(not any(row["parent"].endswith(f".{parent}") for parent in line.wildcards.get(run, ())) for run in later)
        rows = self.conn.execute(f"""
            SELECT * FROM (
                SELECT wildcards.*, runs.folder, ROW_NUMBER() OVER (PARTITION BY wildcards.parent ORDER BY {NEWEST_FIRST}) AS newest
                FROM wildcards JOIN runs ON runs.id = wildcards.run_id
                WHERE runs.target_id = ?)
            WHERE newest = 1 ORDER BY parent""", (target_id,)).fetchall()
        found = []
        for row in rows:
            if gone(row):
                continue
            answers = self.conn.execute("SELECT kind, value FROM wildcard_answers WHERE run_id = ? AND parent = ? ORDER BY value", (row["run_id"], row["parent"])).fetchall()
            found.append({"name": row["parent"], "ips": [a["value"] for a in answers if a["kind"] == "ip"],
                          "dangling_targets": [a["value"] for a in answers if a["kind"] == "dangling_target"], "rejected": row["rejected"]})
        return found

    def findings(self, target: str, verdict: str | None = None) -> list[StoredFinding]:
        # the findings that count now (Timeline.standing; a dangling wildcard can have several, one per target), most serious first.
        # verdict: only the ones whose latest verdict it is
        if verdict is not None:
            known("verdict", verdict, VERDICTS)
        line = self.timeline(target)
        found = [finding for finding in line.standing({run.folder for run in line.runs}) if verdict is None or finding.verdict == verdict]
        return sorted(found, key=lambda f: (VERDICTS.index(f.verdict) if f.verdict in VERDICTS else len(VERDICTS),
                                            -(f.score or 0), f.name, f.target or ""))


def unusable(db_path: str | pathlib.Path) -> str | None:
    """Why nobody can read this store, or None. That it isn't there yet is no problem: the first import makes it."""
    if not pathlib.Path(db_path).exists():
        return None
    try:
        MimirQuery(db_path).close()
    except (ValueError, sqlite3.Error) as error:
        return str(error)
    return None


def stored_finding(row: sqlite3.Row) -> StoredFinding:
    return StoredFinding(run=row["folder"], time=row["time"], name=row["name"], kind=row["kind"], target=row["target"], verdict=row["verdict"],
                         score=row["score"], verdict_from=row["verdict_from"], details=json.loads(row["details"]))


def known(what: str, value: str, values: tuple[str, ...]) -> None:
    if value not in values:
        raise ValueError(f"{value!r} isn't a {what}; it's one of {', '.join(values)}")
