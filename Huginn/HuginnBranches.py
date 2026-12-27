# Which guessed names are worth asking. When a name doesn't exist, nothing below it does (RFC 8020), so the guesses below a guessed
# name wait until that one has its answer, and are skipped when it doesn't exist. The names go level by level for that.
# Only rules: who asks, and how a missing name is double-checked, is up to the resolver (HuginnResolver).
from Huginn.HuginnResults import NameSource
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass


def parent_of(name: str) -> str:
    return name.partition(".")[2]


def names_above(name: str) -> list[str]:
    # every name above it, the closest first
    above = []
    while name := parent_of(name):
        above.append(name)
    return above


def denied_above(existing: Iterable[str], denied: Collection[str]) -> set[str]:
    """The denied names with something below them that does exist. That can't be: either whoever denied it was wrong, or the
    target's DNS servers don't follow the rule everything here rests on (decision HF3)."""
    return {above for name in existing for above in names_above(name) if above in denied}


@dataclass
class Level:
    """The names to ask next, and the parents to check for a wildcard before that."""
    names: list[str]
    parents: list[str]


class Branches:
    """The guesses of one run, as the branches they form below other guesses.

    sources: every name of the run. parents: every parent in it (what is checked for wildcards when nothing is skipped).
    First come the names somebody says exist (known): they are asked whatever is said about the names above them, so a guess
    above one of them never makes anything wait. Then the guesses, a level at a time (next_level)."""

    def __init__(self, sources: Mapping[str, NameSource], parents: Collection[str]):
        self.known = [name for name, source in sources.items() if source != NameSource.GENERATED]
        above_known = {above for name in self.known for above in names_above(name)}
        # the parents that are guesses themselves, with the guesses right below each
        self.waiting: dict[str, list[str]] = defaultdict(list)
        self.first_level: list[str] = []
        for name, source in sources.items():
            if source != NameSource.GENERATED:
                continue
            parent = parent_of(name)
            # not in parents: an exact host of the scope. The names next to it aren't in scope, so its parent may never be checked for a wildcard
            # Its own parent not in parents: the domain itself (example.com), which is no guess whatever the list says
            if parent in parents and parent_of(parent) in parents and parent not in above_known and sources.get(parent) == NameSource.GENERATED:
                self.waiting[parent].append(name)
            else:
                self.first_level.append(name)
        self.first_parents = [parent for parent in parents if parent not in self.waiting]
        self.missing: set[str] = set()          # the guesses that don't exist, of the ones something waits for
        self.unchecked: set[str] = set()        # of those, the ones only one answer said so about (see next_level)
        self.skipped = 0                        # names never asked
        self.skipped_below = 0                  # ... below this many missing names

    def below(self, name: str) -> int:
        # how many guesses depend on this one, at every depth
        return sum(1 + self.below(child) for child in self.waiting.get(name, ()))

    def needs_double_check(self, name: str) -> bool:
        # one wrong "doesn't exist" would hide everything below. With one guess below it, asking that one costs the same, and
        # says more
        return self.below(name) > 1

    def doesnt_exist(self, name: str) -> None:
        if name in self.waiting:
            self.missing.add(name)

    def next_level(self, asked: Iterable[str]) -> Level:
        """What is next, now that these names have their answers. Below a name that is missing nothing is asked, except when it
        is a single guess. Below any other name, also one nobody answered for, everything goes on as usual: its parent is
        checked for a wildcard first."""
        level = Level(names=[], parents=[])
        for name in asked:
            if name not in self.waiting:
                continue
            below = self.below(name)
            children = self.waiting.pop(name)
            if name not in self.missing:
                level.parents.append(name)
            elif below == 1:
                self.unchecked.add(name)
            else:
                self.skipped += below
                self.skipped_below += 1
                self._forget(children)
                continue
            level.names += children
        return level

    def _forget(self, names: Iterable[str]) -> None:
        # skipped: what waits for these, at every depth, waits no more
        for name in names:
            self._forget(self.waiting.pop(name, ()))

    def everything_left(self) -> Level:
        # without skipping: every guess that still waits, and the parents they wait for
        level = Level(names=[name for children in self.waiting.values() for name in children], parents=list(self.waiting))
        self.waiting.clear()
        return level

    def proved_wrong(self, name: str) -> str | None:
        # name exists. When its parent was said to be missing by one answer only, that answer was wrong: returns the parent, once
        parent = parent_of(name)
        if parent not in self.unchecked:
            return None
        self.unchecked.discard(parent)
        return parent
