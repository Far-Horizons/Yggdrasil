# Questions to the store (decision ST7): the read API every other module uses, so the SQL stays in Mimir.
#   with MimirQuery(config.db_path) as store:
#       for name in store.latest("canterbury", status="dangling"): ...
#
# What the answers can and can't say (decision ST6): a name is only ever judged by the runs that checked it. A run that
# doesn't mention a name didn't check it, so it never counts against it; only a sighting with status "gone" means gone.
from Mimir.MimirResults import CONCLUSIVE, EXISTED, Collected, MentionHistory, NameState, Run, Sighting, StoredChange, StoredFinding, StoredLook, StoredMention, StoredProduct, StoredSite, StoredSoftware
from Mimir.MimirSchema import STATUSES, NeedsRebuild, open_for_reading  # noqa: F401  (NeedsRebuild: for who reads the store)
from Mimir.MimirTimeline import Timeline
import contextlib
import itertools
import json
import pathlib
import sqlite3

# Charon's verdicts, most serious first: the order findings come in (tests/test_file_formats.py keeps it equal to Charon's)
VERDICTS = ("claimable", "edge_case", "needs_review", "not_claimable")

# the formats of runs that say something about the target
MEANT = ("link", "redirect", "form", "call", "wanted")      # how something is mentioned that somebody means to be used (Seshat's found_as)
ABOUT_TARGET = ("resolved", "takeover", "collected", "web", "technologies", "looks", "mentions")

# when a run happened: when its file was written, or, for a file that doesn't say, when it was imported. Both are UTC
# texts like 2026-12-19T03:35:13Z, which sort as times. Runs of the same second go by their order of import
RUN_TIME = "COALESCE(runs.generated_at, runs.imported_at)"
NEWEST_FIRST = f"{RUN_TIME} DESC, runs.id DESC"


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

    def target_id(self, target: str) -> int:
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
            ORDER BY time, runs.id""", (self.target_id(target),))
        return [Run(folder=row["folder"], format=row["format"], format_version=row["format_version"], time=row["time"],
                    complete=None if row["complete"] is None else bool(row["complete"]), stop_reason=row["stop_reason"],
                    input_folder=row["input_folder"], wildcards_checked=None if row["wildcards_checked"] is None else bool(row["wildcards_checked"]), signatures=row["signatures"],
                    model=row["model"], same_look=row["same_look"], reader_version=row["reader_version"]) for row in rows]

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
            ORDER BY name""", (*EXISTED, *EXISTED, self.target_id(target), status, status))
        return [NameState(name=row["name"], status=row["status"], time=row["time"], first_seen=row["first_seen"],
                          last_seen=row["last_seen"], dangling_target=row["dangling_target"]) for row in rows]

    def history(self, target: str, name: str) -> list[Sighting]:
        # what each run that checked the name said about it, oldest first; empty: no run ever checked it
        target_id = self.target_id(target)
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
        target_id = self.target_id(target)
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
                        collected=self.collected(target), sites=self._sites(target), software=self._software(target), looks=self._looks(target),
                        mentions=self._mention_histories(target), sites_read=self._sites_read(target))

    def reported_runs(self, target: str) -> set[str]:
        # the run folders that a report of Argus covered already
        rows = self.conn.execute("SELECT reported_runs.folder FROM reported_runs JOIN runs ON runs.id = reported_runs.run_id WHERE runs.target_id = ?", (self.target_id(target),))
        return {row["folder"] for row in rows}

    def changes(self, target: str) -> list[StoredChange]:
        # everything Argus ever reported, oldest report first and in each report's own order
        rows = self.conn.execute(f"SELECT changes.*, {RUN_TIME} AS reported FROM changes JOIN runs ON runs.id = changes.run_id "
                                 f"WHERE runs.target_id = ? ORDER BY reported, runs.id, changes.id", (self.target_id(target),))
        return [StoredChange(reported=row["reported"], kind=row["kind"], name=row["name"], time=row["time"], details=json.loads(row["details"])) for row in rows]

    def collected(self, target: str) -> dict[str, list[Collected]]:
        # every name an outside source ever gave, with what each one said in each run, oldest first; whether they exist or not
        rows = self.conn.execute(f"""
            SELECT collected.*, names.name, runs.folder, {RUN_TIME} AS time
            FROM collected JOIN names ON names.id = collected.name_id JOIN runs ON runs.id = collected.run_id
            WHERE runs.target_id = ?
            ORDER BY names.name, time, runs.id, collected.source, collected.wildcard""", (self.target_id(target),))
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
            ORDER BY time, runs.id, names.name, sites.url""", (self.target_id(target),))
        return [StoredSite(run=row["folder"], time=row["time"], name=row["name"], url=row["url"], status=row["status"], error=row["error"], final_url=row["final_url"], redirect=row["redirect"],
                           title=row["title"], as_browser=bool(row["as_browser"]), firewall=row["firewall"], page=row["page"], certificate_until=row["certificate_until"],
                           details=json.loads(row["details"])) for row in rows]

    def sites(self, target: str) -> list[StoredSite]:
        # every address that was ever asked, as the last run that asked it found it, by name
        latest = {site.url: site for site in self._sites(target)}
        return sorted(latest.values(), key=lambda site: (site.name, site.url))

    def _software(self, target: str) -> list[StoredSoftware]:
        target_id, products = self.target_id(target), {}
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

    def _looks(self, target: str) -> list[StoredLook]:
        rows = self.conn.execute(f"""
            SELECT looks.*, names.name, runs.folder, {RUN_TIME} AS time
            FROM looks JOIN names ON names.id = looks.name_id JOIN runs ON runs.id = looks.run_id
            WHERE runs.target_id = ?
            ORDER BY time, runs.id, names.name, looks.url""", (self.target_id(target),))
        return [StoredLook(run=row["folder"], time=row["time"], name=row["name"], url=row["url"], status=row["status"], error=row["error"], picture=row["picture"], taken_at=row["taken_at"],
                           fingerprint=row["fingerprint"], finished=bool(row["finished"]), visited=bool(row["visited"]), details=json.loads(row["details"])) for row in rows]

    def looks(self, target: str) -> list[StoredLook]:
        # every place that ever had a look, as the last run that knew it has it, by name
        latest = {look.url: look for look in self._looks(target)}
        return sorted(latest.values(), key=lambda look: (look.name, look.url))

    def _mention_histories(self, target: str) -> list[MentionHistory]:
        # what somebody means to be used (MEANT), and only that: every picture and every address in a text would be a hundred times as much. Also what an older
        # version of the reader found: it was there then
        target_id = self.target_id(target)
        folders = {str(row["id"]): row["folder"] for row in self.conn.execute("SELECT id, folder FROM runs WHERE target_id = ?", (target_id,))}
        rows = self.conn.execute(f"""
            SELECT mentions.*, texts.sites, group_concat(DISTINCT texts.run_id) AS run_ids
            FROM mentions JOIN mentioned ON mentioned.mention_id = mentions.id JOIN texts ON texts.id = mentioned.text_id
            WHERE mentions.target_id = ? AND ifnull(mentions.in_scope, 1) AND mentions.found_as IN ({', '.join('?' * len(MEANT))})
            GROUP BY mentions.id, texts.sites ORDER BY mentions.value, mentions.id""", (target_id, *MEANT))
        found = []
        for _, group in itertools.groupby(rows, key=lambda row: row["id"]):
            seen: dict[str, set[str]] = {}
            for row in group:
                for site in json.loads(row["sites"]):
                    seen.setdefault(site, set()).update(folders[run] for run in row["run_ids"].split(","))
            found.append(MentionHistory(what=row["what"], value=row["value"], found_as=row["found_as"], method=row["method"], parameters=tuple(json.loads(row["parameters"])), seen={site: tuple(sorted(runs)) for site, runs in seen.items()}))
        return found

    def _sites_read(self, target: str) -> dict[str, set[str]]:
        # per website, the runs that read something of it
        found: dict[str, set[str]] = {}
        for row in self.conn.execute("SELECT DISTINCT texts.sites, runs.folder FROM texts JOIN runs ON runs.id = texts.run_id WHERE runs.target_id = ?", (self.target_id(target),)):
            for site in json.loads(row["sites"]):
                found.setdefault(site, set()).add(row["folder"])
        return found

    def mentions(self, target: str) -> list[StoredMention]:
        # everything kept texts mention, by value. What an older version of the reader found in a text counts until a newer one has read that same text
        rows = self.conn.execute(f"""
            SELECT mentions.*, texts.url, texts.first_seen, texts.last_seen, runs.folder, {RUN_TIME} AS time
            FROM mentions JOIN mentioned ON mentioned.mention_id = mentions.id JOIN texts ON texts.id = mentioned.text_id JOIN runs ON runs.id = texts.run_id
            WHERE mentions.target_id = ? AND NOT EXISTS (
                SELECT 1 FROM texts AS again JOIN runs AS later ON later.id = again.run_id
                WHERE again.url = texts.url AND again.kind = texts.kind AND again.text IS texts.text AND later.target_id = runs.target_id AND later.reader_version > runs.reader_version)
            ORDER BY mentions.value, mentions.id, time, runs.id, texts.url""", (self.target_id(target),))
        found = []
        for _, group in itertools.groupby(rows, key=lambda row: row["id"]):
            group = list(group)
            one = group[0]
            found.append(StoredMention(what=one["what"], value=one["value"], found_as=one["found_as"], method=one["method"], parameters=tuple(json.loads(one["parameters"])),
                                       in_scope=None if one["in_scope"] is None else bool(one["in_scope"]), first_seen=min(row["first_seen"] for row in group), last_seen=max(row["last_seen"] for row in group),
                                       places=tuple(dict.fromkeys(row["url"] for row in group)), runs=tuple(dict.fromkeys(row["folder"] for row in group))))
        return found

    def existence(self, target: str) -> dict[str, str]:
        # per name its status, by the last run that could tell: a later one without an answer doesn't change what is known
        return {one.name: one.status for one in self.latest(target)} | {name: seen[-1].status for name, seen in self.timeline(target).sightings.items()}

    def ever_existed(self, target: str) -> list[str]:
        # the names that existed in at least one run: worth checking again, whatever the known file holds (Skuld's decision OR5)
        return [state.name for state in self.latest(target) if state.last_seen is not None]

    def findings(self, target: str, verdict: str | None = None) -> list[StoredFinding]:
        # the findings that count now (Timeline.standing; a dangling wildcard can have several, one per target), most serious first.
        # verdict: only the ones whose latest verdict it is
        if verdict is not None:
            known("verdict", verdict, VERDICTS)
        line = self.timeline(target)
        found = [finding for finding in line.standing({run.folder for run in line.runs}) if verdict is None or finding.verdict == verdict]
        return sorted(found, key=lambda f: (VERDICTS.index(f.verdict) if f.verdict in VERDICTS else len(VERDICTS),
                                            -(f.score or 0), f.name, f.target or ""))


def stored_finding(row: sqlite3.Row) -> StoredFinding:
    return StoredFinding(run=row["folder"], time=row["time"], name=row["name"], kind=row["kind"], target=row["target"], verdict=row["verdict"],
                         score=row["score"], verdict_from=row["verdict_from"], details=json.loads(row["details"]))


def unusable(db_path: str | pathlib.Path) -> str | None:
    """Why nobody can read this store, or None. That it isn't there yet is no problem: the first import makes it."""
    if not pathlib.Path(db_path).exists():
        return None
    try:
        MimirQuery(db_path).close()
    except (ValueError, sqlite3.Error) as error:
        return str(error)
    return None


def known(what: str, value: str, values: tuple[str, ...]) -> None:
    if value not in values:
        raise ValueError(f"{value!r} isn't a {what}; it's one of {', '.join(values)}")
