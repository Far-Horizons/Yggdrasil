# What changed about the websites Muninn asks (its decision HP13).
#
# The rules follow those for names (ArgusNames): something new counts at once, losing something after `confirm_runs` runs in a row.
# The first complete run of Muninn is where it starts: every website would be new in it.
from Argus.ArgusResults import EXPIRED, NEW_SITE, OPENED, SITE_GONE, TITLE, Change
from Mimir.MimirQuery import Run, StoredSite

WEB = "web"
CLOSED = (401, 403)


class Address:
    """What is known about one address (https://www.example.com/) so far."""

    def __init__(self):
        self.up = False
        self.silent_runs = 0
        self.closed_runs = 0            # in a row that said it is closed
        self.ever_open = False
        self.titles: set[str] = set()
        self.expired: set[str] = set()


def site_changes(runs: list[Run], sites: list[StoredSite], confirm_runs: int) -> list[Change]:
    # runs and sites: the ones to look at, oldest first
    runs = [run for run in runs if run.format == WEB]
    start = next((place for place, run in enumerate(runs) if run.complete is not False), len(runs))
    by_run: dict[str, dict[str, list[StoredSite]]] = {}
    for site in sites:
        by_run.setdefault(site.run, {}).setdefault(site.name, []).append(site)
    known: dict[str, Address] = {}
    changes = []
    for place, run in enumerate(runs):
        asked = {site.url for of_name in by_run.get(run.folder, {}).values() for site in of_name}
        for name, of_name in by_run.get(run.folder, {}).items():
            came, went = [], []
            for site in of_name:
                address = known.setdefault(site.url, Address())
                came += [site] if appeared(address, site) else []
                went += [site] if disappeared(address, site, confirm_runs) else []
                # http often ends at the page https asks for as well: that page is told about once
                if site.status is not None and (site.final_url == site.url or site.final_url not in asked):
                    changes += page_changes(address, site, confirm_runs)
            if came and place > start:
                changes.append(Change(NEW_SITE, name, run.time, run.folder, tuple(site.url for site in came), {
                    "sites": [{"url": site.url, "status": site.status, "title": site.title} for site in came]}))
            if went:
                changes.append(Change(SITE_GONE, name, run.time, run.folder, tuple(site.url for site in went), {"urls": [site.url for site in went], "error": went[0].error}))
    return changes


def appeared(address: Address, site: StoredSite) -> bool:
    if site.status is None or address.up:
        return False
    address.up = True
    return True


def disappeared(address: Address, site: StoredSite, confirm_runs: int) -> bool:
    address.silent_runs = address.silent_runs + 1 if site.status is None else 0
    if not address.up or address.silent_runs < confirm_runs:
        return False
    address.up = False
    return True


def page_changes(address: Address, site: StoredSite, confirm_runs: int) -> list[Change]:
    changes = []

    def add(kind: str, what: tuple, **details) -> None:
        changes.append(Change(kind, site.name, site.time, site.run, (site.url, *what), {"url": site.url} | details))
    is_open = 200 <= site.status < 300
    if is_open and address.closed_runs and (address.closed_runs >= confirm_runs or not address.ever_open):
        add(OPENED, (), title=site.title)
    # a firewall that refuses says nothing about the site behind it
    address.closed_runs = address.closed_runs + 1 if site.status in CLOSED and site.firewall is None else 0
    address.ever_open = address.ever_open or is_open
    if is_open and site.title:
        if address.titles and site.title not in address.titles:
            add(TITLE, (site.title,), title=site.title)
        address.titles.add(site.title)
    until = site.certificate_until
    if until is not None and until < site.time[:10] and until not in address.expired:
        address.expired.add(until)
        add(EXPIRED, (until,), valid_until=until)
    return changes
