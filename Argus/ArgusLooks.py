# What looks different (Eidolon's decision SH16): a website whose picture is like none it ever had. Only in the report, since a banner that
# changes every week would otherwise be a message every week.
#
# Per place, and its first look is where it starts: a new website is news of its own. How far apart two pictures may be to look alike is what
# Eidolon went by in that run. What another model made can't be compared, so with a new one every place starts over: the website didn't change.
from Argus.ArgusResults import LOOKS_DIFFERENT, Change
from Mimir.MimirResults import Run, StoredLook
from common.fingerprints import distance

LOOKS = "looks"
TOO_MANY = 429


def look_changes(runs: list[Run], looks: list[StoredLook]) -> list[Change]:
    # runs and looks: the ones to look at, oldest first
    by = {run.folder: run for run in runs if run.format == LOOKS}
    had: dict[str, tuple[str | None, list[StoredLook]]] = {}        # address -> the model, and every look it had that differs from the others
    changes = []
    for look in looks:
        if look.run not in by or not says_something(look):
            continue
        run = by[look.run]
        model, known = had.get(look.url, (None, []))
        if model != run.model:
            had[look.url] = run.model, [look]
            continue
        apart = [distance(look.fingerprint, other.fingerprint) for other in known]
        if any(far is not None and far <= (run.same_look or 0) for far in apart):
            continue            # also when it looked like this longer ago: some pages go back and forth
        known.append(look)
        before = known[-2]
        changes.append(Change(LOOKS_DIFFERENT, look.name, look.time, look.run, (look.url, look.picture), {
            "url": look.url, "status": look.status, "title": look.details["seen"].get("title"), "picture": look.picture, "before": {"run": before.run, "picture": before.picture}}))
    return changes


def says_something(look: StoredLook) -> bool:
    # one from an earlier run is no new look; a page that wasn't finished is different every time; and a firewall's page, "too many requests" or a
    # server in trouble isn't what the website looks like
    refused = look.status == 403 and look.details["seen"].get("firewall") is not None
    return look.visited and look.finished and look.fingerprint is not None and look.status is not None and look.status != TOO_MANY and look.status < 500 and not refused
