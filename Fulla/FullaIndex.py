# The index of a collection: a SQLite file with one line per copy. It says what was asked and what came back; the bodies are files
# (FullaBodies). Two small tables go with it: which pages used a copy (many pages can share one script), and which copies were read by whom. Several processes can use it at once: many read while one writes, and what a killed one was writing is undone.
#
# Only this file and Mimir's and Skuld's own touch a database. This one isn't the store: it holds raw answers, and no facts about a target.
from Fulla.FullaCopy import Copy
import contextlib
import dataclasses
import fcntl
import json
import pathlib
import sqlite3

INDEX_FILE = "index.db"
OPENING = "index.lock"
TROUBLE = (OSError, sqlite3.Error)     # what can go wrong in using it: the disk is full, somebody else is writing for too long, it is damaged
INDEX_VERSION = 2               # kept in the file itself (PRAGMA user_version). Raise it when a table changes, and say in UPGRADES how an older one gets there
BUSY = 30.0                     # seconds to wait for another process that is writing
IS_JSON = ("headers", "cookies", "sent")
IS_YES_OR_NO = ("cut", "testing", "whole")
COLUMNS = tuple(field.name for field in dataclasses.fields(Copy) if field.name != "number")

# since version 2. pages in readings: how many pages used the copy when it was read. With another page it has to be read again (Seshat's decision RD10)
BESIDE = """
CREATE TABLE pages (
    copy        INTEGER NOT NULL,
    page        TEXT NOT NULL,
    PRIMARY KEY (copy, page)
) WITHOUT ROWID;
CREATE TABLE readings (
    copy        INTEGER NOT NULL,
    reader      TEXT NOT NULL,                          -- the module
    version     INTEGER NOT NULL,                       -- of that module's way of reading
    pages       INTEGER NOT NULL,
    PRIMARY KEY (copy, reader)
) WITHOUT ROWID;
"""
UPGRADES = {1: BESIDE}          # from that version to the next. A collection can't be built again from anything else, so an older one is never refused

SCHEMA = f"""
CREATE TABLE copies (
    number      INTEGER PRIMARY KEY AUTOINCREMENT,      -- never given out twice, also not after a copy was deleted: a run's list names it
    site        TEXT NOT NULL,                          -- the name in the address, for deleting by it
    {", ".join(COLUMNS)}
);
CREATE INDEX copies_by_key ON copies (key, fetched_at);
CREATE INDEX copies_by_time ON copies (fetched_at);
CREATE INDEX copies_by_body ON copies (body);
CREATE INDEX copies_by_certificate ON copies (certificate);
{BESIDE}"""


class Unusable(Exception):
    """The collection can't be opened, and why."""


class Index:
    def __init__(self, folder: pathlib.Path, create: bool = True):
        """create: make one when there is none; otherwise that is Unusable."""
        self.path = folder / INDEX_FILE
        try:
            if create:
                folder.mkdir(parents=True, exist_ok=True)
            elif not self.path.is_file():
                raise Unusable(f"there is no collection in {folder}")
            # one process at a time: two that make the same file at the same moment get in each other's way
            with open(folder / OPENING, "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self._db = self._opened()
        except TROUBLE as error:
            raise Unusable(f"{self.path} can't be used: {error}") from None

    def _opened(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=BUSY, isolation_level=None)
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0 and not db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                db.execute("PRAGMA journal_mode = WAL")
                db.executescript(f"BEGIN;{SCHEMA}PRAGMA user_version = {INDEX_VERSION};COMMIT;")        # all of it, or nothing
            elif version in UPGRADES:
                steps = "".join(UPGRADES[one] for one in range(version, INDEX_VERSION))
                db.executescript(f"BEGIN IMMEDIATE;{steps}PRAGMA user_version = {INDEX_VERSION};COMMIT;")
            elif version != INDEX_VERSION:
                raise Unusable(f"{self.path} has index version {version}, and this Fulla uses {INDEX_VERSION}")
            db.execute("PRAGMA synchronous = NORMAL")
            db.execute("PRAGMA secure_delete = ON")     # what is deleted is overwritten too: a program can want it destroyed
            db.row_factory = sqlite3.Row
        except BaseException:
            db.close()
            raise
        return db

    @contextlib.contextmanager
    def writing(self):
        """Everything in it, or nothing; and nobody else writes meanwhile."""
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield self._db
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    def add(self, copy: Copy, site: str) -> int:
        values = [as_stored(name, getattr(copy, name)) for name in COLUMNS]
        return self._db.execute(f"INSERT INTO copies (site, {', '.join(COLUMNS)}) VALUES ({', '.join('?' * (len(COLUMNS) + 1))})", (site, *values)).lastrowid

    def find(self, where: str, *values, order: str = "number") -> list[Copy]:
        # where and order: only ever written in Fulla's own code
        return [copy_of(row) for row in self._db.execute(f"SELECT * FROM copies WHERE {where} ORDER BY {order}", values)]

    def ask(self, question: str, *values) -> list[sqlite3.Row]:
        return self._db.execute(question, values).fetchall()

    @property
    def changes(self) -> int:
        """Lines that were written since it was opened."""
        return self._db.total_changes

    def let_go(self) -> None:
        """After deleting: what the log beside the file still held goes too. Somebody who is reading keeps that from happening until later."""
        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def close(self) -> None:
        self._db.close()


def as_stored(name: str, value):
    if name in IS_JSON:
        return json.dumps(value)
    # half a character, which a server can send, is something SQLite refuses
    return value.encode("utf-8", "replace").decode() if isinstance(value, str) else value


def copy_of(row: sqlite3.Row) -> Copy:
    values = {name: row[name] for name in ("number", *COLUMNS)}
    return Copy(**values | {name: json.loads(values[name]) for name in IS_JSON} | {name: bool(values[name]) for name in IS_YES_OR_NO})
