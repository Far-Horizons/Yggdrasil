# What there is to read: the copies in Fulla's collection that weren't read yet, put together per text and address. A page that was fetched ten
# times without a change is one text, seen ten times.
from Fulla.FullaCollection import Collection
from Fulla.FullaCopy import FINISHED_PAGE, NOT_SENT, SAID_BY_A_SERVER, Copy
from Seshat.SeshatResults import Read
from collections.abc import Callable
from dataclasses import dataclass, field

READER = "seshat"                               # what the marks in the collection say
KINDS = (*SAID_BY_A_SERVER, FINISHED_PAGE, NOT_SENT)      # old pages are as good as new ones here


@dataclass
class Source:
    """One text at one address, with every copy of it."""
    url: str
    kind: str
    body: str | None                            # the name of the text in Fulla; None: there are only headers
    copies: list[Copy] = field(default_factory=list)            # oldest first
    pages: list[str] = field(default_factory=list)              # the pages that use it
    read: list[Read] = field(default_factory=list)

    @property
    def last(self) -> Copy:
        return self.copies[-1]


def sources(copies: Collection, version: int, counts: Callable[[str], bool]) -> tuple[list[Source], int]:
    """What has to be read, and how many copies were left alone. counts: whether a visit that began at this address is one of ours. It can have been
    in scope when it was made and not any more; a script of another company belongs to the visit that wanted it."""
    found, outside = {}, 0
    for copy in copies.unread(READER, version, KINDS):
        if not counts(copy.began or copy.url):
            outside += 1
            continue
        body = copy.body if copy.whole else None
        source = found.setdefault((copy.url, copy.kind, body), Source(copy.url, copy.kind, body))
        pages = copies.pages_of(copy.number)
        source.copies.append(copy)
        source.read.append(Read(copy.number, len(pages)))
        # before Fulla kept the pages, a copy only said where the visit began that wanted it
        source.pages = list(dict.fromkeys(source.pages + (pages or ([copy.began] if copy.began is not None else []))))
    return list(found.values()), outside
