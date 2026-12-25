# Wildcards that appear and disappear. A run only lists the wildcards it found, so "not listed" has to be read with care: only a run
# that looked can say there is none. Which ones did is a question for the timeline (Mimir), since what the store last knew goes by
# the same answer.
from Argus.ArgusResults import NO_WILDCARD, WILDCARD, Change
from Mimir.MimirTimeline import Timeline


def above(parent: str):
    # the parents above this one: Huginn reports a wildcard seen at several levels once, at the highest
    while "." in parent:
        parent = parent.partition(".")[2]
        yield parent


def wildcard_changes(runs, timeline: Timeline, confirm_runs: int) -> list[Change]:
    # runs: the ones to look at, oldest first. timeline: with only the names that are in scope, which is what this looks at. A wildcard
    # is gone after confirm_runs runs in a row that looked and found none
    looked: dict[str, set[str]] = {}    # parent -> the runs that looked for a wildcard there
    changes, missing = [], {}           # missing: a parent that is a wildcard -> how many runs in a row found none
    for run in runs:
        there = timeline.wildcards.get(run.folder, set())
        for parent in sorted(there):
            if parent not in missing:
                if run.complete is False and set(above(parent)) & missing.keys():
                    continue        # stopped before it probed the parents above: this can be the wildcard that is known there
                changes.append(Change(WILDCARD, f"*.{parent}", run.time, run.folder))
            missing[parent] = 0
        if run.complete is False:
            continue                    # stopped, maybe before it probed this parent
        for parent in sorted(missing.keys() - there):
            if parent not in looked:
                looked[parent] = timeline.looked_at(f"*.{parent}")
            if run.folder not in looked[parent] or there & set(above(parent)):
                continue
            missing[parent] += 1
            if missing[parent] >= confirm_runs:
                changes.append(Change(NO_WILDCARD, f"*.{parent}", run.time, run.folder))
                del missing[parent]
    return changes
