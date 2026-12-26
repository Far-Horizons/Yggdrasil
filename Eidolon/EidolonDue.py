# Which places are visited (decision SH11): what is new, what changed for Muninn, and what wasn't looked at for a while. The rest goes along
# from the run before, with its picture, so looks.json always has every place.
from Eidolon.EidolonIO import Previous
from Eidolon.EidolonPictures import Pictures
from Eidolon.EidolonResults import Look, Place
from datetime import datetime, timedelta, timezone
import dataclasses

WHEN = "%Y-%m-%dT%H:%M:%SZ"


def seen(place: Place) -> dict:
    return {"status": place.status, "title": place.title, "firewall": place.firewall}


def why_due(place: Place, before: Look | None, refresh_days: int, now: datetime) -> str | None:
    """Why a place is visited; None: not yet. Where it is counts by itself: another destination is another place."""
    if before is None:
        return "new"
    if before.picture is None:
        return "there is no picture of it"
    if before.seen != seen(place):
        return "it changed"
    try:
        looked_at = datetime.strptime(before.looked_at or "", WHEN).replace(tzinfo=timezone.utc)
    except ValueError:
        return "when it was visited isn't known"
    # one from the future: the clock was wrong
    return None if now - timedelta(days=refresh_days) < looked_at <= now else "it was a while ago"


def carried(place: Place, before: Look, why: str) -> Look:
    # as it was, for a place that isn't visited in this run
    return dataclasses.replace(before, reached_from=list(place.reached_from), visited=False, skipped=why)


def sort_out(places: list[Place], previous: Previous, pictures: Pictures, refresh_days: int, now: datetime | None = None) -> tuple[list[Place], list[Look]]:
    """The places to visit, and what is known about the others already."""
    now = now or datetime.now(timezone.utc)
    due, known = [], []
    for place in places:
        before = previous.looks.get(place.url)
        if why_due(place, before, refresh_days, now) is None and pictures.carry(before.picture):
            known.append(carried(place, before, f"nothing changed since {before.looked_at[:10]}"))
        else:
            due.append(place)
    return due, known
