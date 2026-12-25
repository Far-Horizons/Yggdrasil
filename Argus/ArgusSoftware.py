# What changed about the software that runs somewhere, as Kuebiko recognised it (its decision TC11). Only what it shows: the kinds
# that say little about security are left out, and so is what is only implied by something else.
#
# Per place where answers come from. Its first look is where it starts: a new website is news of its own, and says what runs there
# (tell_what_runs). Software that is gone has to be gone `confirm_runs` looks in a row, like everything else.
#
# A site didn't change because we know more: when Kuebiko's signatures aren't the same as at the look before, what is new is only
# "recognised now", and what is missing is no news at all.
from Argus.ArgusResults import NEW_SITE, NEW_SOFTWARE, RECOGNISED, SOFTWARE_GONE, VERSION, Change
from Mimir.MimirResults import Run, StoredProduct, StoredSoftware
from Mimir.MimirTimeline import Timeline
from dataclasses import dataclass, field
import dataclasses

TECHNOLOGIES = "technologies"
TOO_MANY = 429
MOST_NAMED = 4          # products that are named with a new website


@dataclass
class Known:
    """A product at one place, so far."""
    versions: set[str] = field(default_factory=set)     # every one it ever had here
    last: tuple[str, ...] = ()                          # the ones of the last look that showed any
    there: bool = True
    missed: int = 0                                     # looks in a row without it
    lists_changed: bool = False                         # since it was last seen, so missing it says nothing


@dataclass
class Place:
    signatures: str | None = None                       # that the last look went by
    whole: bool = False                                 # everything on it could be looked at, at least once
    notes: tuple[str, ...] = ()                         # what couldn't be, at the last look
    products: dict[str, Known] = field(default_factory=dict)


def software_changes(runs: list[Run], software: list[StoredSoftware], confirm_runs: int) -> list[Change]:
    # runs and software: the ones to look at, oldest first
    signatures = {run.folder: run.signatures for run in runs if run.format == TECHNOLOGIES}
    places: dict[str, Place] = {}
    changes = []
    for site in software:
        if site.run not in signatures or not says_something(site):
            continue
        first, place, notes = site.url not in places, places.setdefault(site.url, Place()), tuple(site.details.get("notes", ()))
        # after looks at a part of it (its page wasn't kept), the first whole one shows what was there all along
        first = first or not place.whole and notes != place.notes
        changes += look(place, first, site, signatures[site.run], confirm_runs)
        place.signatures, place.whole, place.notes = signatures[site.run], place.whole or not notes, notes
    return changes


def says_something(site: StoredSoftware) -> bool:
    # a firewall's page, "too many requests" or a server in trouble says nothing about what the site runs
    return site.firewall is None and site.status != TOO_MANY and site.status < 500


def worth_comparing(site: StoredSoftware) -> dict[str, StoredProduct]:
    return {product.name: product for product in site.products if product.shown and product.details.get("signs")}


def look(place: Place, first: bool, site: StoredSoftware, signatures: str | None, confirm_runs: int) -> list[Change]:
    changes, same_lists, now = [], signatures == place.signatures, worth_comparing(site)

    def add(kind: str, product: str, versions: tuple[str, ...], **details) -> None:
        changes.append(Change(kind, site.name, site.time, site.run, (site.url, product, *versions), {"url": site.url, "product": product, "versions": list(versions)} | details))
    for name, product in now.items():
        known = place.products.get(name)
        if known is None or not known.there:
            if not first:
                add(NEW_SOFTWARE if same_lists else RECOGNISED, name, product.versions)
        elif set(product.versions) - known.versions and same_lists:
            add(VERSION, name, product.versions, before=list(known.last))
        known = place.products.setdefault(name, Known())
        known.versions |= set(product.versions)
        known.last = product.versions or known.last
        known.there, known.missed, known.lists_changed = True, 0, False
    if site.details.get("notes"):
        return changes          # not everything could be looked at, so what is missing may be there
    for name, known in place.products.items():
        if name in now or not known.there:
            continue
        known.lists_changed = known.lists_changed or not same_lists
        known.missed += 1
        if known.missed >= confirm_runs and not known.lists_changed:
            known.there = False
            add(SOFTWARE_GONE, name, known.last)
    return changes


def tell_what_runs(news: list[Change], timeline: Timeline) -> list[Change]:
    """New websites, with the software that was recognised on them by the run that read that web file."""
    by_web_run = {run.folder: run.input_folder for run in timeline.runs if run.format == TECHNOLOGIES}
    runs_there = {(by_web_run.get(site.run), asked): site for site in timeline.software for asked in site.details.get("reached_from", ())}
    told = []
    for change in news:
        if change.kind == NEW_SITE:
            sites = [site | {"software": named(runs_there[change.run, site["url"]])} if (change.run, site["url"]) in runs_there else site for site in change.details["sites"]]
            change = dataclasses.replace(change, details=change.details | {"sites": sites})
        told.append(change)
    return told


def named(site: StoredSoftware) -> list[str]:
    # the ones that say most first: with a version, then the ones vulnerability databases know
    products = sorted(worth_comparing(site).values(), key=lambda product: (not product.versions, product.cpe is None))
    return [in_words(product.name, product.versions) for product in products[:MOST_NAMED]] + ([f"{len(products) - MOST_NAMED} more"] if len(products) > MOST_NAMED else [])


def in_words(product: str, versions) -> str:
    return " ".join((product, "/".join(versions))).strip()
