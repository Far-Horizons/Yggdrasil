# The database: its tables, and opening it. One database for every target (the project plan's decision S1a), written only by Mimir (S1 there).
#
# Things and sightings (decision ST5): `names` holds every name ever seen per target, once; `sightings` holds what each
# run said about a name. History comes from the sightings, so nothing here is ever updated in place: an import only adds.
import contextlib
import fcntl
import pathlib
import sqlite3

# The schema's version, kept in the database itself (PRAGMA user_version). Raise it whenever the tables below change:
# a database with another version is refused with "run `mimir rebuild`" (decision MP5), which builds a new one from the
# run folders (S1b there). History of the versions: in the vault (MimirSchema).
SCHEMA_VERSION = 8

STATUSES = ("resolved", "no_ip", "dangling", "gone", "unverified", "failed")

SCHEMA = f"""
CREATE TABLE targets (
    id      INTEGER PRIMARY KEY,
    name    TEXT NOT NULL UNIQUE                -- the target's folder name (Heimdall)
);

CREATE TABLE runs (
    id              INTEGER PRIMARY KEY,
    target_id       INTEGER NOT NULL REFERENCES targets(id),
    folder          TEXT NOT NULL,              -- the run folder's name, e.g. 20261219-033513-resolved
    format          TEXT NOT NULL,              -- "resolved", "takeover", "changes", "collected", "web", "technologies", "looks", "mentions"
    format_version  INTEGER NOT NULL,           -- 0: from before format versions
    generated_at    TEXT,                       -- when the module wrote the file (UTC, as the file says it)
    imported_at     TEXT NOT NULL,
    source_path     TEXT,                       -- where the file was imported from
    sha256          TEXT NOT NULL,              -- of the file's content: the same file is never imported twice
    complete        INTEGER,                    -- 0 when the module's run was stopped
    stop_reason     TEXT,
    wildcards_checked INTEGER,                  -- a resolved run: 0 when not every parent was probed for a wildcard; NULL: the file doesn't say
    signatures      TEXT,                       -- a technologies run: what it recognised software by; another value: it knew other software
    model           TEXT,                       -- a looks run: what made its fingerprints; those of another one can't be compared
    same_look       REAL,                       -- a looks run: how far apart two fingerprints may be to look alike
    reader_version  INTEGER,                    -- a mentions run: another one finds other things in the same text
    input_run_id    INTEGER REFERENCES runs(id),    -- a takeover run: the resolved run it read; a technologies or a looks run: the web run
    UNIQUE (target_id, folder),
    UNIQUE (target_id, sha256)
);

CREATE TABLE names (
    id          INTEGER PRIMARY KEY,
    target_id   INTEGER NOT NULL REFERENCES targets(id),
    name        TEXT NOT NULL,
    UNIQUE (target_id, name)
);

CREATE TABLE sightings (
    run_id          INTEGER NOT NULL REFERENCES runs(id),
    name_id         INTEGER NOT NULL REFERENCES names(id),
    status          TEXT NOT NULL CHECK (status IN ({", ".join(f"'{s}'" for s in STATUSES)})),
    source          TEXT,                       -- "input", "collected", "inferred", "generated"; NULL: the file doesn't say
    dangling_target TEXT,                       -- status dangling: where the chain ends
    PRIMARY KEY (run_id, name_id)
);

CREATE TABLE records (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    name_id     INTEGER NOT NULL REFERENCES names(id),
    owner       TEXT NOT NULL,                  -- the record's own name: a CNAME chain's later records belong to other names
    rtype       TEXT NOT NULL,
    value       TEXT NOT NULL
);

CREATE TABLE failures (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    name_id     INTEGER NOT NULL REFERENCES names(id),
    rtype       TEXT NOT NULL,
    fails       INTEGER NOT NULL,
    PRIMARY KEY (run_id, name_id, rtype)
);

CREATE TABLE wildcards (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    parent      TEXT NOT NULL,
    rejected    INTEGER NOT NULL,               -- names rejected as this wildcard's answer
    PRIMARY KEY (run_id, parent)
);

CREATE TABLE wildcard_answers (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    parent      TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('ip', 'dangling_target')),
    value       TEXT NOT NULL
);

CREATE TABLE unknown_parents (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    parent      TEXT NOT NULL,
    PRIMARY KEY (run_id, parent)
);

CREATE TABLE findings (
    id              INTEGER PRIMARY KEY,
    run_id          INTEGER NOT NULL REFERENCES runs(id),
    name            TEXT NOT NULL,              -- "*.parent" for a dangling wildcard
    kind            TEXT NOT NULL,
    target          TEXT,
    verdict         TEXT,
    score           INTEGER,
    verdict_from    TEXT,
    details         TEXT                        -- the rest of the finding as JSON text (decision ST4)
);

-- what Argus reported (its decision AG2): the changes, and the runs each report covered. A run that no report covered yet is
-- what the next report is about
CREATE TABLE changes (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs(id),   -- the report
    name        TEXT NOT NULL,                  -- "*.parent" for a wildcard
    kind        TEXT NOT NULL,
    time        TEXT,                           -- when the run that showed it was made, and that run's folder
    shown_by    TEXT,
    details     TEXT                            -- the rest of the change as JSON text, as Argus wrote it
);

CREATE TABLE reported_runs (
    run_id      INTEGER NOT NULL REFERENCES runs(id),   -- the report
    folder      TEXT NOT NULL,                  -- a run it covered, by its folder: that stays the same after a rebuild
    PRIMARY KEY (run_id, folder)
);

-- what outside sources say about a name (Vor). Not a sighting: a source that knows a name doesn't make it exist, so nothing
-- here counts for first_seen, last_seen or a status
CREATE TABLE collected (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    name_id     INTEGER NOT NULL REFERENCES names(id),
    source      TEXT NOT NULL,                  -- "certspotter", "thc", ...
    knows_from  TEXT NOT NULL,                  -- "certificates", "dns"
    wildcard    INTEGER NOT NULL,               -- 1: about "*.name", so about what is below it and not about the name itself
    first_seen  TEXT,                           -- days, as the source gave them: 2026-12-25
    last_seen   TEXT,
    valid_until TEXT,                           -- the last day of its certificate
    PRIMARY KEY (run_id, name_id, source, wildcard)
);

-- what answered over HTTP (Muninn): one row per address that was asked, https://www.example.com/. status NULL: nothing answered.
-- The pages themselves are with Fulla, by the name in `page`; of a web.json before version 2 in the run's folder, in web.pages.zip
CREATE TABLE sites (
    run_id              INTEGER NOT NULL REFERENCES runs(id),
    name_id             INTEGER NOT NULL REFERENCES names(id),
    url                 TEXT NOT NULL,
    status              INTEGER,                    -- of the last answer, after redirects
    error               TEXT,
    final_url           TEXT,                       -- where that answer came from
    redirect            TEXT,                       -- where it points on to, when that wasn't followed (out of scope)
    title               TEXT,
    as_browser          INTEGER NOT NULL,           -- 1: Muninn asked it as a normal browser
    firewall            TEXT,                       -- whose refusal it looks like
    page                TEXT,                       -- its sha256
    certificate_until   TEXT,                       -- the last day of its certificate
    details             TEXT,                       -- the rest as JSON text (decision ST4): headers, cookies, hops, favicon, certificate
    PRIMARY KEY (run_id, url)
);

-- what software runs where (Kuebiko): one row per place it looked at, https://www.example.com/, whether it recognised anything or not
CREATE TABLE software_sites (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    name_id     INTEGER NOT NULL REFERENCES names(id),
    url         TEXT NOT NULL,                  -- where the answers came from, after redirects
    status      INTEGER NOT NULL,
    firewall    TEXT,                           -- who answered in its place: then only that one's software shows
    details     TEXT,                           -- the rest as JSON text (decision ST4): the addresses that lead there, notes
    PRIMARY KEY (run_id, url)
);

CREATE TABLE software (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    url         TEXT NOT NULL,
    product     TEXT NOT NULL,
    versions    TEXT NOT NULL,                  -- a JSON list: there can be more than one, or none
    cpe         TEXT,                           -- its name in vulnerability databases, without a version
    certainty   INTEGER NOT NULL,               -- percent
    shown       INTEGER NOT NULL,               -- 0: of a kind that says little about security, like analytics
    details     TEXT,                           -- the rest as JSON text: its kinds, what implies it, and every sign of it
    PRIMARY KEY (run_id, url, product),
    FOREIGN KEY (run_id, url) REFERENCES software_sites(run_id, url)
);

-- what websites look like (Eidolon): one row per place, https://www.example.com/. The pictures are in the run's folder, in looks.pictures, by
-- the name in `picture`. A place where nothing changed isn't visited every run: then the row says what was known (visited 0)
CREATE TABLE looks (
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    name_id     INTEGER NOT NULL REFERENCES names(id),
    url         TEXT NOT NULL,                  -- where the answers came from, after redirects
    status      INTEGER,                        -- what the browser got; NULL: there was no page
    error       TEXT,                           -- and why
    picture     TEXT,
    taken_at    TEXT,                           -- when it was made: an earlier one is kept when nothing changed
    fingerprint TEXT,                           -- what it looks like, for comparing. Only of a place that was visited: the file has the others
    finished    INTEGER NOT NULL,               -- 0: the time was up before the page was done
    visited     INTEGER NOT NULL,
    details     TEXT,                           -- the rest as JSON text (decision ST4): what was missing, marks, what Muninn saw
    PRIMARY KEY (run_id, url)
);

-- what kept texts mention (Seshat). A mention is a thing, like a name: it is here once, however many texts have it and however often those are read.
-- It doesn't mean that what is mentioned exists
CREATE TABLE mentions (
    id          INTEGER PRIMARY KEY,
    target_id   INTEGER NOT NULL REFERENCES targets(id),
    what        TEXT NOT NULL,                  -- "address", "form", "name"
    value       TEXT NOT NULL,                  -- {{}} stands for a part that is only known when a script runs
    found_as    TEXT NOT NULL,                  -- "link", "call", "text", ...
    method      TEXT,
    parameters  TEXT NOT NULL,                  -- their names, as a JSON list
    in_scope    INTEGER                         -- NULL: it can't be told, its beginning isn't known
);
-- NULL is never the same as NULL in an index, and here it is
CREATE UNIQUE INDEX mentions_once ON mentions (target_id, what, value, found_as, ifnull(method, ''), parameters, ifnull(in_scope, -1));

-- a text that was read in a run, at one address
CREATE TABLE texts (
    id              INTEGER PRIMARY KEY,
    run_id          INTEGER NOT NULL REFERENCES runs(id),
    url             TEXT NOT NULL,
    kind            TEXT NOT NULL,              -- what kind of copy: "answer", "finished page", ...
    text            TEXT,                       -- its sha256, which is its name with Fulla; NULL: only headers
    status          INTEGER,
    target_server   INTEGER NOT NULL,           -- 0: it came from another company's server
    sites           TEXT NOT NULL,              -- the websites it belongs to, as a JSON list: of the pages that use it, or its own
    first_seen      TEXT NOT NULL,              -- of the copies that were read in this run
    last_seen       TEXT NOT NULL,
    details         TEXT                        -- the rest as JSON text (decision ST4): the pages that use it, notes
);

CREATE TABLE mentioned (
    text_id     INTEGER NOT NULL REFERENCES texts(id),
    mention_id  INTEGER NOT NULL REFERENCES mentions(id),
    PRIMARY KEY (text_id, mention_id)
) WITHOUT ROWID;

-- the questions asked most: everything about one name, everything in one run, a target's runs
CREATE INDEX sightings_by_name ON sightings (name_id);
CREATE INDEX records_by_name ON records (name_id, run_id);
CREATE INDEX failures_by_name ON failures (name_id);
CREATE INDEX findings_by_run ON findings (run_id);
CREATE INDEX changes_by_run ON changes (run_id);
CREATE INDEX collected_by_name ON collected (name_id);
CREATE INDEX sites_by_name ON sites (name_id);
CREATE INDEX software_sites_by_name ON software_sites (name_id);
CREATE INDEX software_by_product ON software (product);
CREATE INDEX looks_by_name ON looks (name_id);
CREATE INDEX texts_by_run ON texts (run_id);
CREATE INDEX texts_by_text ON texts (url, kind, text);
CREATE INDEX mentioned_by_mention ON mentioned (mention_id);
CREATE INDEX runs_by_target ON runs (target_id, generated_at);
"""


class NeedsRebuild(ValueError):
    """The database has the tables of another version of Mimir. Not the same as "there is nothing in it": everything is still there."""


@contextlib.contextmanager
def only_writer(path: str | pathlib.Path):
    # held by an import and by a rebuild, each waiting for the other: what was imported while a rebuild was going on would
    # otherwise end up in the old database, which the rebuild then replaces. The system lets go of it when the process ends
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{path}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def is_database(path: str | pathlib.Path) -> bool:
    # whether a file is a SQLite database, by the text every one starts with (an empty file counts: SQLite takes it as a new one)
    with open(path, "rb") as f:
        return f.read(16) in (b"SQLite format 3\x00", b"")


def open_db(path: str | pathlib.Path) -> sqlite3.Connection:
    # the database for writing (imports, rebuilds), created with the current schema if it doesn't exist yet
    path = pathlib.Path(path)
    if path.exists():
        return checked(sqlite3.connect(path), path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = prepared(sqlite3.connect(path))
    conn.executescript(SCHEMA)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return conn


def open_for_reading(path: str | pathlib.Path) -> sqlite3.Connection:
    # the database for questions: SQLite itself refuses every write on this connection (the project plan's S1: only an import writes)
    path = pathlib.Path(path)
    if not path.exists():
        raise ValueError(f"there is no database at {path} yet; `mimir import` creates it")
    if path.with_name(path.name + "-journal").exists():
        # an import that is going on, or one that was killed: SQLite undoes what that one had written with the first look at it, but
        # only for somebody who may write. Without it nobody could read the database any more
        with contextlib.closing(sqlite3.connect(path)) as recovering:
            recovering.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    return checked(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True), path)


def prepared(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.row_factory = sqlite3.Row             # rows readable by column name: row["name"]
    conn.execute("PRAGMA foreign_keys = ON")   # off by default in SQLite: a sighting can't point at a name that isn't there
    return conn


def checked(conn: sqlite3.Connection, path: pathlib.Path) -> sqlite3.Connection:
    # an existing database, refused when it isn't one or has another schema version (decision MP5)
    problem = None
    if not is_database(path):
        problem = ValueError(f"{path} isn't a SQLite database")
    else:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            problem = NeedsRebuild(f"{path} has schema version {version}, this Mimir uses {SCHEMA_VERSION}: run `mimir rebuild` "
                                   f"to build it again from the run folders")
    if problem is not None:
        conn.close()
        raise problem
    return prepared(conn)
