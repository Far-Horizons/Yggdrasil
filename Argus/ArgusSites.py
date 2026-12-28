# What changed about the websites Muninn asks (its decision HP13).
#
# The rules follow those for names (ArgusNames): something new counts at once, losing something after `confirm_runs` runs in a row.
# The first whole run of Muninn that got an answer is where it starts: every website would be new in it.
from Argus.ArgusResults import EXPIRED, NEW_SITE, NOT_CLOSED, OPENED, SITE_GONE, TITLE, Change
from Mimir.MimirResults import Run, StoredSite
from urllib.parse import urlsplit
import dataclasses

WEB = "web"
CLOSED = (401, 403)
TOO_MANY = 429


class Address:
    """What is known about one address (https://www.example.com/) so far."""

    def __init__(self):
        self.up = False
        self.was_silent = False         # a run asked it, and it gave no answer
        self.silent_runs = 0
        self.closed_runs = 0            # that said it is closed, without one that said otherwise in between
        self.ever_open = False
        self.titles: set[str] = set()
        self.expired: set[str] = set()


def place_of(site: StoredSite) -> tuple:
    # an address, for comparing runs. On another port than 80 and 443 Muninn asks https and then http, and writes down the one that
    # answers: that is one place, not two websites that take turns. Two parts of one website are two places
    address = urlsplit(site.url)
    return (site.name, address.port, address.path) if address.port is not None else (site.url,)


def site_changes(runs: list[Run], sites: list[StoredSite], confirm_runs: int, resolved_since: dict[str, str]) -> list[Change]:
    # runs and sites: the ones to look at, oldest first. resolved_since: per name, when it first had an address
    runs = [run for run in runs if run.format == WEB]
    by_run: dict[str, dict[str, list[StoredSite]]] = {}
    for site in sites:
        by_run.setdefault(site.run, {}).setdefault(site.name, []).append(site)
    answered = {site.run for site in sites if site.status is not None}
    start = next((place for place, run in enumerate(runs) if run.complete is not False and run.folder in answered), len(runs))
    known: dict[tuple, Address] = {}
    readable: set[str] = set()          # every page a run could read so far
    changes, last_whole = [], ""
    for place, run in enumerate(runs):
        # silence only counts in a run that asked everything and got an answer from somebody: otherwise it may be us, or the network
        silence_counts = run.complete is not False and run.folder in answered
        pages: list[tuple[StoredSite, Change]] = []
        for name, of_name in by_run.get(run.folder, {}).items():
            came, went = [], []
            for site in of_name:
                if site.status is None and not silence_counts:
                    continue
                address = known.setdefault(place_of(site), Address())
                if appeared(address, site) and (address.was_silent or resolved_since.get(name, run.time) > last_whole):
                    came.append(site)       # not one that an earlier run never got to
                went += [site] if disappeared(address, site, confirm_runs) else []
                changes += expired(address, site)
                if site.status is not None:
                    pages += [(site, change) for change in page_changes(address, site, confirm_runs)]
            if came and place > start:
                changes.append(Change(NEW_SITE, name, run.time, run.folder, tuple(site.url for site in came), {
                    "sites": [{"url": site.url, "status": site.status, "title": site.title} for site in came]}))
            if went:
                changes.append(Change(SITE_GONE, name, run.time, run.folder, tuple(site.url for site in went), {"urls": [site.url for site in went], "error": went[0].error}))
        changes += once_per_page(pages, readable)
        readable |= {site.final_url for of_name in by_run.get(run.folder, {}).values() for site in of_name if is_open(site)}
        last_whole = run.time if silence_counts else last_whole
    return changes


def is_open(site: StoredSite) -> bool:
    return site.status is not None and 200 <= site.status < 300


def appeared(address: Address, site: StoredSite) -> bool:
    if site.status is None or address.up:
        return False
    address.up = True
    return True


def disappeared(address: Address, site: StoredSite, confirm_runs: int) -> bool:
    address.silent_runs = address.silent_runs + 1 if site.status is None else 0
    address.was_silent = address.was_silent or site.status is None
    if not address.up or address.silent_runs < confirm_runs:
        return False
    address.up = False
    return True


def expired(address: Address, site: StoredSite) -> list[Change]:
    # of the address itself, also when it sends on to another one
    until = site.certificate_until
    if until is None or until >= site.time[:10] or until in address.expired:
        return []
    address.expired.add(until)
    return [Change(EXPIRED, site.name, site.time, site.run, (site.url, until), {"url": site.url, "valid_until": until})]


def page_changes(address: Address, site: StoredSite, confirm_runs: int) -> list[Change]:
    changes = []
    leads_to = site.redirect or site.final_url or site.url

    def add(kind: str, what: tuple, **details) -> None:
        changes.append(Change(kind, site.name, site.time, site.run, (site.url, *what), {"url": site.url} | details))
    was_closed = address.closed_runs >= confirm_runs or address.closed_runs and not address.ever_open
    if was_closed and (is_open(site) or 300 <= site.status < 400):
        add(OPENED if is_open(site) else NOT_CLOSED, (leads_to,), leads_to=leads_to, title=site.title)
    if site.status in CLOSED and site.firewall is None:
        address.closed_runs += 1
    elif site.firewall is None and site.status != TOO_MANY and site.status < 500:
        address.closed_runs = 0         # the others say nothing about the site: a firewall, "too many requests", a server in trouble
    address.ever_open = address.ever_open or is_open(site)
    if is_open(site) and site.title:
        if address.titles and site.title not in address.titles:
            add(TITLE, (site.title,), title=site.title)
        address.titles.add(site.title)
    return changes


def once_per_page(pages: list[tuple[StoredSite, Change]], readable: set[str]) -> list[Change]:
    # Several addresses often end at the same page: http and https, with and without www. It is told once, for the address that is
    # the page itself when it was asked. And a closed address that leads to a page we could read before is no discovery: a company
    # that puts one login in front of everything (decision RV7)
    told, changes = set(), []
    for site, change in sorted(pages, key=lambda one: one[0].url != one[0].final_url):
        page = (change.kind, site.final_url if change.kind != TITLE else (site.final_url, site.title))
        if change.kind == OPENED and (site.final_url in readable or page in told):
            change = dataclasses.replace(change, kind=NOT_CLOSED)
        elif page in told:
            continue
        told.add(page)
        changes.append(change)
    return changes
