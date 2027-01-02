# From the store's timeline to what is new since the last report.
#
# Every report covers a set of runs. The changes are worked out twice: over the runs that were covered already, and over
# those with the new ones added. What only the second one has is news. That needs no dates, so it also comes out right
# when a run failed in between, or when an older file is imported later: a change that only turns out to have happened
# earlier was told already.
from Argus.ArgusCollected import internal_changes, tell_who_knew
from Argus.ArgusConfig import ArgusConfig
from Argus.ArgusFindings import finding_changes
from Argus.ArgusLooks import look_changes
from Argus.ArgusMentions import mention_changes
from Argus.ArgusNames import S_GONE, S_RESOLVED, name_changes
from Argus.ArgusResults import FIRST_SEEN, KINDS, WILDCARD, Change
from Argus.ArgusSites import site_changes
from Argus.ArgusSoftware import software_changes, tell_what_runs
from Argus.ArgusWildcards import wildcard_changes
from Mimir.MimirTimeline import Timeline
from common.scope import in_scope
from collections import Counter
from dataclasses import replace
from urllib.parse import urlsplit


def changes_over(timeline: Timeline, runs: set[str], config: ArgusConfig, scope: list[str], exclude: list[str]) -> list[Change]:
    # everything that happened to names, wildcards, websites, their software, their looks and what they mention, as these runs show it
    # what left the scope since is left out: nobody should look at it any more
    sightings = {name: [one for one in seen if one.run in runs] for name, seen in timeline.sightings.items() if in_scope(name, scope, exclude)}
    changes = [change for name, seen in sightings.items()
               for change in name_changes(name, seen, scope, config.confirm_runs, config.network_v4, config.network_v6)]
    looked = [run for run in timeline.runs if run.folder in runs]
    changes += [change for change in wildcard_changes(looked, replace(timeline, sightings=sightings), config.confirm_runs)
                if in_scope(change.name, scope, exclude)]
    changes += site_changes(looked, [site for site in timeline.sites if site.run in runs and in_scope(site.name, scope, exclude)], config.confirm_runs,
                            {name: min(one.time for one in seen if one.status == S_RESOLVED) for name, seen in sightings.items() if any(one.status == S_RESOLVED for one in seen)})
    changes += software_changes(looked, [site for site in timeline.software if site.run in runs and in_scope(site.name, scope, exclude)], config.confirm_runs)
    changes += look_changes(looked, [look for look in timeline.looks if look.run in runs and in_scope(look.name, scope, exclude)])
    changes += [change for change in mention_changes(looked, timeline.mentions, timeline.sites_read) if in_scope(change.name, scope, exclude) and still_ours(change.details["value"], scope, exclude)]
    return changes


def still_ours(address: str, scope: list[str], exclude: list[str]) -> bool:
    # where a mention leads, when that is a name: one that left the scope is left out too
    name = (urlsplit(address).hostname or "").rstrip(".")
    return not name or "{" in name or in_scope(name, scope, exclude)


def before_the_names_started(timeline: Timeline, before: set[str]) -> set[str]:
    """When no run of the earlier reports knew any names: the runs up to and with the first whole one that did. Everything in those
    would be new."""
    found = {sighting.run for seen in timeline.sightings.values() for sighting in seen if sighting.status != S_GONE}
    starts = [place for place, run in enumerate(timeline.runs) if run.format == "resolved" and run.complete is not False and run.folder in found]
    if any(timeline.runs[place].folder in before for place in starts):
        return set()
    return {run.folder for run in timeline.runs[:starts[0] + 1 if starts else None]}


def internal_over(timeline: Timeline, runs: set[str], config: ArgusConfig, scope: list[str], exclude: list[str]) -> list[Change]:
    # the names that are probably internal hosts, as these runs show it
    collected = {name: [one for one in said if one.run in runs] for name, said in timeline.collected.items() if in_scope(name, scope, exclude)}
    sightings = {name: [one for one in timeline.sightings.get(name, []) if one.run in runs] for name in collected}
    return internal_changes(collected, sightings, config.confirm_runs)


def compare(timeline: Timeline, covered: set[str], config: ArgusConfig, scope: list[str], exclude: list[str], first: bool = False,
            series: bool = False) -> list[Change]:
    # what the runs outside `covered` add. first: a starting point, where every name would be new. Takeover findings are
    # told even then: a name somebody can claim shouldn't wait for a second report. So are internal names: each is told
    # only once, and what the first report leaves out never comes back.
    # series: one of the reports that follow each other, not one about a time of my choice. When the earlier ones had no names to
    # go by (the first runs failed, or only asked outside sources), the names start in this one: they aren't news yet
    everything = {run.folder for run in timeline.runs}
    before = covered & everything
    news = [] if first else added(changes_over(timeline, before, config, scope, exclude), changes_over(timeline, everything, config, scope, exclude))
    unknown = before_the_names_started(timeline, before) if series else set()
    news = [change for change in news if change.kind not in (FIRST_SEEN, WILDCARD) or change.run not in unknown]
    news += [change for change in finding_changes(timeline, before, everything) if in_scope(change.name, scope, exclude)]
    news += added(internal_over(timeline, before, config, scope, exclude), internal_over(timeline, everything, config, scope, exclude))
    tell_who_knew(news, timeline.collected)
    news = tell_what_runs(news, timeline)
    order = {kind: place for place, kind in enumerate(KINDS)}
    return sorted(news, key=lambda change: order[change.kind])      # findings keep their own order, by seriousness


def added(before: list[Change], after: list[Change]) -> list[Change]:
    # the changes in `after` that aren't in `before`. Counted, because the same thing can happen twice (gone, back, gone);
    # the latest ones are then the new ones
    known, new = Counter(change.key for change in before), []
    for change in after:
        if known[change.key]:
            known[change.key] -= 1
        else:
            new.append(change)
    return sorted(new, key=lambda change: (change.name, change.time))


def existing_names(timeline: Timeline, scope: list[str], exclude: list[str]) -> int:
    return sum(seen[-1].status != S_GONE for name, seen in timeline.sightings.items() if in_scope(name, scope, exclude))
