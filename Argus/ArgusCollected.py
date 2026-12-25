# What the names from outside sources (Vor) add to a report: who knew a name that is seen for the first time, and names that are
# probably internal hosts (Vor's decision CO12).
#
# Probably internal: a certificate for the name itself was valid while Huginn looked, so somebody uses it, but the name doesn't
# exist in public DNS. Told once per name. A name that existed before isn't one of these: that it is gone is told already.
from Argus.ArgusResults import FIRST_SEEN, INTERNAL, Change
from Argus.ArgusNames import S_GONE

CERTIFICATES = "certificates"       # what a source knows names from, as the store has it


def valid_on(one, day: str) -> bool:
    return one.valid_until is not None and (one.first_seen or "") <= day <= one.valid_until


def internal_changes(collected: dict, sightings: dict, confirm_runs: int) -> list[Change]:
    # sightings: per name the ones that could tell whether it exists, oldest first
    changes = []
    for name, said in collected.items():
        seen = sightings.get(name, [])
        # not a wildcard's certificate: that says nothing about the name itself
        certificates = [one for one in said if one.knows_from == CERTIFICATES and not one.wildcard]
        if any(sighting.status != S_GONE for sighting in seen):
            continue
        for sighting in seen[confirm_runs - 1:]:        # names flicker, so not on the word of the first run (decision AG4)
            valid = [one for one in certificates if valid_on(one, sighting.time[:10])]
            if valid:
                changes.append(Change(INTERNAL, name, sighting.time, sighting.run, details={
                    "valid_until": max(one.valid_until for one in valid), "known_by": sorted({one.source for one in valid})}))
                break
    return changes


def tell_who_knew(changes: list[Change], collected: dict) -> None:
    # adds to a name seen for the first time which sources gave it before that: source -> what it knows names from
    for change in changes:
        if change.kind == FIRST_SEEN:
            change.details["known_by"] = {one.source: one.knows_from for one in collected.get(change.name, []) if one.time <= change.time}
