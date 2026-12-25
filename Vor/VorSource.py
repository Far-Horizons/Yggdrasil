# What a source is: how to ask it one page about one domain, and how to read its answer. Each source is a file of its own with a
# class made from Source; the sending, waiting and trying again is the same for all of them, and is VorAsking's.
# Neither method sends anything, so a source can be tested with an answer it once gave.
from Vor.VorNames import day
from Vor.VorResults import Hit
from dataclasses import dataclass

NO_KEY, OPTIONAL_KEY, REQUIRED_KEY = "no key", "optional key", "required key"


@dataclass(frozen=True)
class Question:
    url: str
    headers: dict[str, str]         # the key goes in here, never in the url (decision CO5)
    asked: dict | None = None       # for a source that takes its questions as JSON in a POST


@dataclass(frozen=True)
class Answer:
    hits: list[Hit]
    onward: str | None = None       # where the next page starts; None: this was the last one
    place: str | None = None        # where a later run can go on, for a source that `continues`
    missing: str = ""               # why this isn't everything, when the source itself holds something back


class Source:
    name: str
    knows_from: str                         # CERTIFICATES or DNS_DATA (VorResults)
    key: str = NO_KEY
    most_per_second: float | None = None    # its own limit, when that can be lower than the source_rate setting
    continues: bool = False                 # its pages have a fixed order with the new ones last, so a next run can go on (decision CO8)
    knows_nothing: frozenset[int] = frozenset()     # the HTTP statuses that mean "never heard of this domain"

    def question(self, domain: str, place: str | None, key: str | None) -> Question:
        """place: where the page starts, from the answer before it; None for the first."""
        raise NotImplementedError

    def read(self, domain: str, data, headers: dict[str, str], place: str | None) -> Answer:
        """data: the answer's JSON. An answer that isn't shaped as expected may raise a KeyError, TypeError, AttributeError or
        ValueError: VorAsking makes a message of it."""
        raise NotImplementedError


def hit(name: str, first_seen=None, last_seen=None, valid_until=None) -> Hit:
    if not isinstance(name, str):
        raise TypeError(f"a name should be a text, not {type(name).__name__}")
    return Hit(name, day(first_seen), day(last_seen), day(valid_until))


def listed(value) -> list:
    # looping over a text or a dict works too, and would make names out of nonsense. null is how some say "none"
    if value is None:
        return []
    if not isinstance(value, list):
        raise TypeError(f"a list was expected, not {type(value).__name__}")
    return value


def bearer(key: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"} if key else {}
