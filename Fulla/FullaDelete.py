# Deleting copies, and the bodies that nothing points at any more. Only what is in the collection: what other modules made of it (pictures, the
# store, pages in old run folders) isn't Fulla's to delete (Gna's decision RQ14).
from Fulla.FullaCollection import Collection
from common.scope import clean_scope_entry, in_scope
from dataclasses import dataclass
import json
import time

DAY = 86400
ABANDONED = 3600        # seconds after which a file that is still half written isn't being written any more


@dataclass(frozen=True)
class Choice:
    """Which copies: all of these have to hold. Without any it is everything."""
    before: float | None = None         # fetched before this moment
    site: str | None = None             # as in a scope: "www.example.com", or "*.example.com" for every name below it


@dataclass(frozen=True)
class Amount:
    copies: int = 0
    bodies: int = 0
    space: int = 0                      # bytes on the disk


def older_than(days: int, now: float | None = None) -> float:
    return (time.time() if now is None else now) - days * DAY


def chosen(copies: Collection, choice: Choice) -> tuple[str, list]:
    # as a condition for the index
    conditions, values = ["1"], []
    if choice.before is not None:
        conditions.append("fetched_at < ?")
        values.append(choice.before)
    if choice.site is not None:
        entry = clean_scope_entry(choice.site)
        conditions.append("site IN (SELECT value FROM json_each(?))")
        values.append(json.dumps([row[0] for row in copies.index.ask("SELECT DISTINCT site FROM copies") if in_scope(row[0], [entry])]))
    return " AND ".join(conditions), values


def bodies_of(copies: Collection, where: str, values: list) -> list[str]:
    # the bodies (and certificates) that only these copies point at. A note names a body too, and doesn't keep it there
    named = "SELECT body FROM copies WHERE body IS NOT NULL AND whole AND {0} UNION SELECT certificate FROM copies WHERE certificate IS NOT NULL AND {0}"
    return [row[0] for row in copies.index.ask(f"SELECT * FROM ({named.format(f'({where})')}) EXCEPT SELECT * FROM ({named.format(f'NOT ({where})')})", *values * 4)]


def amount(copies: Collection, choice: Choice) -> Amount:
    """What delete would take away now."""
    where, values = chosen(copies, choice)
    bodies = bodies_of(copies, where, values)
    return Amount(copies.index.ask(f"SELECT count(*) FROM copies WHERE {where}", *values)[0][0], len(bodies), sum(copies.bodies.size(name) for name in bodies))


def delete(copies: Collection, choice: Choice, clock=time.time) -> Amount:
    # everything while nobody else writes: a copy that comes in meanwhile would count on a body that is about to go. Cut off in between, the lines
    # are still there and some of their bodies aren't, which reads as a body that is gone
    with copies.index.writing():
        where, values = chosen(copies, choice)
        bodies = bodies_of(copies, where, values)
        many = copies.index.ask(f"SELECT count(*) FROM copies WHERE {where}", *values)[0][0]
        space = sum(copies.bodies.remove(name) for name in bodies)
        copies.index.ask(f"DELETE FROM copies WHERE {where}", *values)
        for beside in ("pages", "readings"):
            copies.index.ask(f"DELETE FROM {beside} WHERE copy NOT IN (SELECT number FROM copies)")
        for half in copies.bodies.halves():
            if half.stat().st_mtime < clock() - ABANDONED:
                half.unlink()
    copies.index.let_go()
    return Amount(many, len(bodies), space)
