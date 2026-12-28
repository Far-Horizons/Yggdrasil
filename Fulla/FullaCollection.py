# The collection of kept copies (Gna's decisions RQ1 and RQ2): what have we kept, and where? One per target. It sends nothing, and whether a
# copy is recent enough to be used isn't decided here: that is Gna's question.
from Fulla.FullaBodies import Bodies, name_of
from Fulla.FullaCopy import Copy
from Fulla.FullaIndex import TROUBLE, Index
from urllib.parse import urlsplit
import dataclasses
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

    def read(self, name: str | None) -> bytes | None:
        """A body or a certificate, by its name. None: it isn't there (any more), or it is damaged."""
        return self.bodies.read(name) if name is not None else None


def site_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").rstrip(".")
    except ValueError:
        return ""
