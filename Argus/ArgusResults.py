# What Argus works with: one change, and a report of them. Plain data, no logic, so every other part can use it.
from dataclasses import dataclass, field

# The kinds of changes, most worth looking at first: the order of the report
FINDING = "finding"                 # a takeover finding that is new, or more serious than it was
DANGLING = "dangling"               # points at a name that doesn't exist, and didn't before
NOT_DANGLING = "not_dangling"       # what it pointed at exists now: fixed by its owner, or claimed by somebody
SERVICE = "service"                 # points at another outside service, at one for the first time, or at none any more
SERVICE_AGAIN = "service_again"     # at one it pointed at before: some names go back and forth (the logic review's decision RV8)
MOVED = "moved"                     # another server: no address left in a network seen before (decision AG5)
OPENED = "opened"                   # an address that was closed (401, 403) leads to a page no run could read before (Muninn's HP13, the logic review's RV7)
NOT_CLOSED = "not_closed"           # it isn't closed any more, but leads to a page we knew, or out of the scope
NEW_SITE = "new_site"               # a website where none answered before
FIRST_SEEN = "first_seen"           # exists, and no run saw it before. New to us; it may be years old
BACK = "back"                       # was gone, and exists again
GOT_ADDRESS = "got_address"         # existed without an address, and has one now
GONE = "gone"                       # doesn't exist any more
LOST_ADDRESS = "lost_address"       # still exists, but has no address any more
NEW_ADDRESS = "new_address"         # an address this name never had before, and not MOVED
TITLE = "title"                     # a page has a title it never had before
SITE_GONE = "site_gone"             # nothing answers there any more
EXPIRED = "expired"                 # its certificate has expired
LOOKS_DIFFERENT = "looks_different" # a website's picture is like none it had before (Eidolon's decision SH16)
NEW_SOFTWARE = "new_software"       # software that wasn't recognised there before, by the same signatures (Kuebiko's decision TC11)
VERSION = "version"                 # software has a version it never had there
SOFTWARE_GONE = "software_gone"     # software isn't recognised there any more
RECOGNISED = "recognised"           # recognised since Kuebiko has other signatures: it may have been there all along
NEW_MENTION = "new_mention"         # a website links to, asks for or has a form to something it never mentioned before (Seshat's decision RD14)
MENTION_RECOGNISED = "mention_recognised"   # found since Seshat reads better: it may have been there all along
WILDCARD = "wildcard"               # names that don't exist get an answer below this parent
NO_WILDCARD = "no_wildcard"         # and not any more
INTERNAL = "internal"               # on a certificate that is valid, but not in public DNS: probably an internal host (Vor's decision CO12)

KINDS = (FINDING, DANGLING, NOT_DANGLING, SERVICE, MOVED, OPENED, NEW_SITE, FIRST_SEEN, BACK, GOT_ADDRESS, GONE, LOST_ADDRESS, NOT_CLOSED, SERVICE_AGAIN, NEW_ADDRESS,
         TITLE, LOOKS_DIFFERENT, SITE_GONE, EXPIRED, NEW_SOFTWARE, VERSION, SOFTWARE_GONE, RECOGNISED, NEW_MENTION, MENTION_RECOGNISED, WILDCARD, NO_WILDCARD, INTERNAL)
QUIET = frozenset({NOT_CLOSED, SERVICE_AGAIN, NEW_ADDRESS, TITLE, LOOKS_DIFFERENT, SITE_GONE, EXPIRED, NEW_SOFTWARE, VERSION, SOFTWARE_GONE, RECOGNISED, NEW_MENTION, MENTION_RECOGNISED, WILDCARD, NO_WILDCARD, INTERNAL})     # only in the report, never a message (decision AG6)


@dataclass(frozen=True)
class Change:
    kind: str           # one of KINDS
    name: str           # "*.parent" for a wildcard
    time: str           # when the run that showed it was made
    run: str            # and that run's folder
    # what sets it apart from another change of the same kind and name: the address, the service, the verdict
    what: tuple = ()
    details: dict = field(default_factory=dict, compare=False)      # the rest, for the report and the file

    @property
    def key(self) -> tuple:
        # the same change, whichever run shows it: a file imported later can move a change to an earlier run
        return self.kind, self.name, self.what


@dataclass
class Report:
    target: str
    changes: list[Change]
    runs: list[str]                     # the run folders it adds to the earlier reports
    first: bool = False                 # the first report on this target: a starting point, not a list of news
    asked_since: str | None = None      # made by hand for a time of my choice: not one of the series
    names: int = 0                      # names that exist now, for the summary
