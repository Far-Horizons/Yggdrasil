# The collection of kept copies (Gna's decisions RQ1 and RQ2): what have we kept, and where? One per target. It sends nothing, and whether a
# copy is recent enough to be used isn't decided here: that is Gna's question.
from Fulla.FullaBodies import Bodies, name_of
from Fulla.FullaCopy import NOT_SENT, Copy
from Fulla.FullaIndex import TROUBLE, Index
from collections.abc import Iterable
from urllib.parse import urlsplit
import dataclasses
import json
import pathlib

BODIES = "bodies"


class NotKept(Exception):
    """A copy couldn't be kept: the disk is full, say."""


class Collection:
    """Used as `with Collection(folder) as copies`. create: make a collection when there is none. Unusable (FullaIndex) when it can't be opened."""

    def __init__(self, folder: str | pathlib.Path, create: bool = True):
        self.folder = pathlib.Path(folder)
        self.index = Index(self.folder, create)
        self.bodies = Bodies(self.folder / BODIES)

    def __enter__(self) -> "Collection":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self.index.close()

    def keep(self, copy: Copy, body: bytes = b"", certificate: bytes | None = None) -> Copy:
        """Keeps it, and gives it back with its number. With copy.whole off, the body isn't kept: only its name and size."""
        try:
            # the bodies first and the line about them last: cut off in between, there is a file nobody knows, never a line whose body isn't there.
            # All of it while nobody else writes, or a delete could take away the body that this copy counts on
            with self.index.writing():
                name = None if not body else self.bodies.keep(body) if copy.whole else name_of(body)
                kept = dataclasses.replace(copy, body=name, size=len(body), certificate=self.bodies.keep(certificate) if certificate else None)
                return dataclasses.replace(kept, number=self.index.add(kept, site_of(copy.url)))
        except TROUBLE as error:
            raise NotKept(f"{copy.url} couldn't be kept in {self.folder}: {error}") from None

    def with_key(self, key: str, since: float) -> list[Copy]:
        """The copies of this request that were in at that moment or later, the newest first."""
        return self.index.find("key = ? AND fetched_at >= ?", key, since, order="fetched_at DESC, number DESC")

    def copy(self, number: int) -> Copy | None:
        return next(iter(self.index.find("number = ?", number)), None)

    # --- which pages use a copy ---

    def used_by(self, number: int, page: str) -> None:
        """This page uses that copy: a script, a style. Asked for once or taken from here, it is the same."""
        page = page.encode("utf-8", "replace").decode()
        if not self.index.ask("SELECT 1 FROM pages WHERE copy = ? AND page = ?", number, page):         # mostly it is known already, and then nobody has to wait
            self.index.ask("INSERT OR IGNORE INTO pages (copy, page) VALUES (?, ?)", number, page)

    def pages_of(self, number: int) -> list[str]:
        return [row["page"] for row in self.index.ask("SELECT page FROM pages WHERE copy = ? ORDER BY page", number)]

    # --- what was read, for a module that reads everything once (Seshat's decision RD10) ---

    def unread(self, reader: str, version: int, kinds: Iterable[str]) -> list[Copy]:
        """The copies of these kinds that this version of the reader didn't read yet, or that another page uses since. Not the ones without an answer, and not the
        answers to a test for bugs: those say what was sent along, and not what the website says by itself."""
        return self.index.find("""(status IS NOT NULL OR kind = ?) AND NOT testing AND kind IN (SELECT value FROM json_each(?)) AND NOT EXISTS (SELECT 1 FROM readings WHERE readings.copy = copies.number
                                  AND reader = ? AND version = ? AND readings.pages >= (SELECT count(*) FROM pages WHERE pages.copy = copies.number))""", NOT_SENT, json.dumps(list(kinds)), reader, version)

    def mark(self, reader: str, version: int, read: Iterable[tuple[int, int]]) -> int:
        """read: the number of each copy, and how many pages used it when it was read. Gives back how many are marked: one that was deleted meanwhile isn't."""
        with self.index.writing():
            before = self.index.changes
            for number, pages in read:
                self.index.ask("INSERT OR REPLACE INTO readings (copy, reader, version, pages) SELECT number, ?, ?, ? FROM copies WHERE number = ?", reader, version, pages, number)
            return self.index.changes - before

    def read(self, name: str | None) -> bytes | None:
        """A body or a certificate, by its name. None: it isn't there (any more), or it is damaged."""
        return self.bodies.read(name) if name is not None else None


def site_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").rstrip(".")
    except ValueError:
        return ""
