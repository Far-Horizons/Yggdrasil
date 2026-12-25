# Wildcards that appear and disappear. A run only lists the wildcards it found, so "not listed" has to be read with care: a
# parent counts as looked at when the run checked a name right below it (Huginn probes the parent of every name it checks).
from Argus.ArgusResults import NO_WILDCARD, WILDCARD, Change


def parent_of(name: str) -> str:
    return name.partition(".")[2]


def above(parent: str):
    # the parents above this one: Huginn reports a wildcard seen at several levels once, at the highest
    while "." in parent:
        parent = parent_of(parent)
        yield parent


def wildcard_changes(runs, sightings: dict, wildcards: dict[str, set[str]], unknown_parents: dict[str, set[str]], confirm_runs: int) -> list[Change]:
    # runs: the ones to look at, oldest first. A wildcard is gone after confirm_runs runs in a row that looked and found none
    checked: dict[str, set[str]] = {}
    for name, seen in sightings.items():
        for sighting in seen:
            checked.setdefault(sighting.run, set()).add(parent_of(name))
    changes, missing = [], {}           # missing: a parent that is a wildcard -> how many runs in a row found none
    for run in runs:
        there = wildcards.get(run.folder, set())
        for parent in sorted(there):
            if parent not in missing:
                if run.complete is False and set(above(parent)) & missing.keys():
                    continue        # stopped before it probed the parents above: this can be the wildcard that is known there
                changes.append(Change(WILDCARD, f"*.{parent}", run.time, run.folder))
            missing[parent] = 0
        if run.complete is False or run.wildcards_checked is False:
            continue                    # stopped, maybe before it probed this parent; or it didn't look for wildcards at all
        for parent in sorted(missing.keys() - there):
            if parent not in checked.get(run.folder, set()) or parent in unknown_parents.get(run.folder, set()) or there & set(above(parent)):
                continue
            missing[parent] += 1
            if missing[parent] >= confirm_runs:
                changes.append(Change(NO_WILDCARD, f"*.{parent}", run.time, run.folder))
                del missing[parent]
    return changes
