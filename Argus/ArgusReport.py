# A report in words: a line per change, a headline, and the message for the desktop. Skuld shows that message as it is
# (decision AG7), so what is worth saying is decided here and nowhere else.
from Argus.ArgusNames import EXISTS
from Argus.ArgusSoftware import in_words
from Argus.ArgusResults import (BACK, DANGLING, EXPIRED, FINDING, FIRST_SEEN, GONE, GOT_ADDRESS, INTERNAL, KINDS, LOOKS_DIFFERENT, LOST_ADDRESS, MENTION_RECOGNISED, MOVED, NEW_ADDRESS, NEW_MENTION, NEW_SITE, NO_WILDCARD,
                                NEW_SOFTWARE, NOT_CLOSED, NOT_DANGLING, OPENED, QUIET, RECOGNISED, SERVICE, SERVICE_AGAIN, SITE_GONE, SOFTWARE_GONE, TITLE, VERSION, WILDCARD,
                                Change, Report)

SHOWN = 5               # changes in one message
SHOWN_ADDRESSES = 3     # new addresses of one name on its line, without -v
SHOWN_INTERNAL = 5      # likely internal names below one parent, without -v
SHOWN_PLACES = 3        # names with the same change to their software, without -v
SHOWN_MENTIONS = 5      # new mentions of one website and one kind, without -v
MENTIONED = (NEW_MENTION, MENTION_RECOGNISED)
MENTIONED_AS = {"form": "form", "call": "asked for by a script", "wanted": "asked for by a script", "link": "link", "redirect": "link"}     # the order of the report
SOFTWARE = (NEW_SOFTWARE, VERSION, SOFTWARE_GONE, RECOGNISED)
VERDICT_WORDS = {"claimable": "claimable", "edge_case": "edge case", "needs_review": "to review", "not_claimable": "not claimable"}

# what each kind is called: in the table, and counted
CALLED = {
    FINDING: ("takeover", "takeover candidates"), DANGLING: ("dangling", "dangling"), NOT_DANGLING: ("no longer dangling", "no longer dangling"),
    SERVICE: ("other service", "pointing somewhere else"), MOVED: ("moved", "moved"), OPENED: ("open now", "open now"), NEW_SITE: ("new website", "with a new website"), FIRST_SEEN: ("first seen", "first seen"), BACK: ("back", "back"),
    GOT_ADDRESS: ("has an address", "with an address now"), GONE: ("gone", "gone"), LOST_ADDRESS: ("lost its address", "without an address now"),
    NEW_ADDRESS: ("new address", "with a new address"), TITLE: ("other title", "with another title"), SITE_GONE: ("website gone", "with a website gone"),
    EXPIRED: ("expired", "with an expired certificate"), WILDCARD: ("wildcard", "new wildcards"), NO_WILDCARD: ("no wildcard", "wildcards gone"),
    INTERNAL: ("likely internal", "likely internal"), LOOKS_DIFFERENT: ("looks different", "with a website that looks different"),
    NEW_SOFTWARE: ("new", "with new software"), VERSION: ("other version", "with another version"), SOFTWARE_GONE: ("gone", "with software gone"), RECOGNISED: ("recognised now", "with software we recognise now"),
    NEW_MENTION: ("new", "mentioning something new"), MENTION_RECOGNISED: ("recognised now", "with mentions we recognise now"),
    NOT_CLOSED: ("not closed any more", "not closed any more"), SERVICE_AGAIN: ("earlier service", "back at an earlier service"),
}
FOUND = {"input": "a known name", "generated": "guessed", "inferred": "the parent of another name", "collected": "known by an outside source"}
KNOWS_FROM = {"certificates": "on a certificate", "dns": "seen in DNS by others", "texts": "mentioned on a page or in a script"}        # what an outside source (Vor) goes by


def listed(addresses: list[str]) -> str:
    return ", ".join(addresses) or "no address"


def listed_if_known(about: dict) -> str:
    return listed(about["addresses"]) if about.get("status") != EXISTS else "address unknown: no answer to that question"


def day(time: str) -> str:
    return time[:16].replace("T", " ") + " UTC"


def who_knew(known_by: dict[str, str] | None) -> str:
    # "on a certificate: certspotter, hexawatch; seen in DNS by others: thc"
    said = {words: [source for source, knows_from in (known_by or {}).items() if knows_from == kind] for kind, words in KNOWS_FROM.items()}
    return "; ".join(f"{words}: {', '.join(sorted(sources))}" for words, sources in said.items() if sources)


def what_happened(change: Change) -> str:
    # what there is to say about it next to its kind and its name
    about = change.details
    if change.kind == FINDING:
        before = f" (was {VERDICT_WORDS.get(about['before'], about['before'])})" if about["before"] else ""
        return f"{VERDICT_WORDS[about['verdict']]}{before} → {about['points_at']}"
    if change.kind == DANGLING:
        return f"→ {about['points_at']}, which doesn't exist"
    if change.kind == NOT_DANGLING:
        now = about["service"] or listed_if_known(about)
        return f"{about['pointed_at']} exists now: fixed, or claimed by somebody" if about["same"] else f"{about['pointed_at']} → {now}"
    if change.kind in (SERVICE, SERVICE_AGAIN):
        return f"{about['before'] or 'no outside service'} → {about['after'] or 'no outside service, ' + listed(about['addresses'])}"
    if change.kind == MOVED:
        return f"{listed(about['before'])} → {listed(about['after'])}"
    if change.kind == FIRST_SEEN:
        where = about["service"] or listed_if_known(about)
        return f"{where} ({who_knew(about.get('known_by')) or FOUND.get(about['source'], about['source'] or 'source unknown')})"
    if change.kind in (BACK, GOT_ADDRESS):
        return listed_if_known(about) + (f", last seen {day(about['last_seen'])}" if change.kind == BACK else "")
    if change.kind in (GONE, LOST_ADDRESS):
        return f"since {day(about['since'])}, was {about['service'] or listed(about['had'])}"
    if change.kind == NEW_SITE:
        runs = [", ".join(site.get("software", ())) for site in about["sites"]]
        same = len(set(runs)) == 1          # http and https, mostly: then it is said once
        said = [f"{site['url']} ({site['status']}{': ' + site['title'] if site['title'] else ''}{'; runs ' + its if its and not same else ''})" for site, its in zip(about["sites"], runs)]
        return ", ".join(said) + (f", runs {runs[0]}" if same and runs[0] else "")
    if change.kind == OPENED:
        return f"{about['url']} was closed, and can be read now" + (f" at {about['leads_to']}" if about["leads_to"] != about["url"] else "") + (f": {about['title']}" if about["title"] else "")
    if change.kind == NOT_CLOSED:
        return f"{about['url']} was closed, and leads to {about['leads_to']} now" + (f": {about['title']}" if about["title"] else "")
    if change.kind == TITLE:
        return f"{about['url']}: {about['title']}"
    if change.kind == LOOKS_DIFFERENT:
        return f"{about['url']}" + (f": {about['title']}" if about["title"] else "")
    if change.kind == SITE_GONE:
        return f"{', '.join(about['urls'])} ({about['error']})"
    if change.kind == EXPIRED:
        return f"{about['url']}: its certificate ended on {about['valid_until']}"
    return ""


def rows_of(changes: list[Change], every_address: bool = False) -> list[tuple[str, str, str]]:
    # (kind, name, what happened) per line. New addresses are one line per name, so a service that rotates them doesn't
    # fill the report (decision AG5)
    # Likely internal names, software and mentions have a section of their own (internal_rows, software_rows, mention_rows)
    rows, addresses = [], {}
    for change in changes:
        if change.kind == INTERNAL or change.kind in SOFTWARE + MENTIONED:
            continue
        if change.kind == NEW_ADDRESS:
            if change.name not in addresses:
                addresses[change.name] = (len(rows), change.details["service"], [])
                rows.append(None)
            addresses[change.name][2].append(change.details["address"])
        else:
            rows.append((CALLED[change.kind][0], change.name, what_happened(change)))
    for name, (place, service, new) in addresses.items():
        shown = new if every_address else new[:SHOWN_ADDRESSES]
        more = f" and {len(new) - len(shown)} more" if len(new) > len(shown) else ""
        rows[place] = (CALLED[NEW_ADDRESS][0], name, listed(shown) + more + (f" at {service}" if service else ""))
    return rows


def internal_rows(changes: list[Change], every_name: bool = False) -> list[tuple[str, int, str]]:
    # (parent, how many, which) per line, so a whole internal domain is one line (Vor's decision CO12)
    below: dict[str, list[str]] = {}
    for change in changes:
        if change.kind == INTERNAL:
            name, _, parent = change.name.partition(".")
            below.setdefault(parent, []).append(name)
    rows = []
    for parent, names in sorted(below.items()):
        shown = sorted(names) if every_name else sorted(names)[:SHOWN_INTERNAL]
        rows.append((parent, len(names), ", ".join(shown) + (f" and {len(names) - len(shown)} more" if len(names) > len(shown) else "")))
    return rows


def software_rows(changes: list[Change], every_place: bool = False) -> list[tuple[str, str, str]]:
    # (what, which software, where) per line. The same update on fifty websites is one line, and so is what a newer list recognises
    places: dict[tuple[str, str], list[str]] = {}
    for change in changes:
        if change.kind in SOFTWARE:
            about = change.details
            software = in_words(about["product"], about["versions"])
            if change.kind == VERSION:
                software = f"{in_words(about['product'], about['before'] or ['(no version)'])} → {'/'.join(about['versions'])}"
            names = places.setdefault((change.kind, software), [])
            names += [change.name] if change.name not in names else []
    rows = []
    for (kind, software), names in sorted(places.items(), key=lambda one: (SOFTWARE.index(one[0][0]), one[0][1].lower())):
        shown = names if every_place else names[:SHOWN_PLACES]
        rows.append((CALLED[kind][0], software, ", ".join(shown) + (f" and {len(names) - len(shown)} more" if len(names) > len(shown) else "")))
    return rows


def mention_rows(changes: list[Change], every_one: bool = False) -> list[tuple[str, str, str]]:
    # (website, what, which) per line. What only a better reader finds is a number: it can be all of a website
    found: dict[tuple[str, int, str, str], list[str]] = {}
    order = list(dict.fromkeys(MENTIONED_AS.values()))
    for change in changes:
        if change.kind in MENTIONED:
            about, kind = change.details, MENTIONED_AS[change.details["found_as"]]
            where = about["value"].removeprefix(f"https://{change.name}").removeprefix(f"http://{change.name}")
            said = " ".join(part for part in (about["method"] or "", where, f"({', '.join(about['parameters'])})" if about["parameters"] else "") if part)
            several = found.setdefault((change.name, MENTIONED.index(change.kind), order.index(kind), kind), [])
            several += [said] if said not in several else []        # http and https
    rows = []
    for (site, recognised, _, kind), several in sorted(found.items()):
        shown = several if every_one else several[:0 if recognised else SHOWN_MENTIONS]
        more = f"{' and ' if shown else ''}{len(several) - len(shown):,}{' more' if shown else ''}" if len(several) > len(shown) else ""
        rows.append((site, f"{CALLED[MENTIONED[recognised]][0]}: {kind}", ", ".join(shown) + more))
    return rows


def counted(changes: list[Change]) -> str:
    # "1 claimable, 2 first seen, 1 with a new address": takeover findings by verdict, addresses by name
    parts = []
    for kind in KINDS:
        of_kind = [change for change in changes if change.kind == kind]
        if kind == FINDING:
            verdicts = [change.details["verdict"] for change in of_kind]
            parts += [f"{verdicts.count(verdict)} {word}" for verdict, word in VERDICT_WORDS.items() if verdict in verdicts]
        elif of_kind:
            parts.append(f"{len({change.name for change in of_kind})} {CALLED[kind][1]}")
    return ", ".join(parts)


def headline(report: Report) -> str:
    exist = f"{report.names:,} name{'' if report.names == 1 else 's'} exist{'s' if report.names == 1 else ''}"
    said = counted(report.changes)
    if report.first:
        return f"{report.target}: the first report, a starting point; {exist}" + (f"; {said}" if said else "")
    since = f"since {day(report.asked_since)}" if report.asked_since else "since the last report"
    return f"{report.target}: {said or 'nothing changed'} {since}; {exist}"


def message(report: Report) -> dict | None:
    # for the desktop: what is worth interrupting me for (decision AG6), or None
    worth = [change for change in report.changes if change.kind not in QUIET]
    if not worth:
        return None
    lines = [f"{kind}: {name} {what}".rstrip() for kind, name, what in rows_of(worth)]
    text = "\n".join(lines[:SHOWN] + ([f"and {len(lines) - SHOWN} more"] if len(lines) > SHOWN else []))
    # stays on the screen until it's read: somebody else could claim it first
    urgent = any(change.kind == FINDING and change.details["verdict"] == "claimable" for change in worth)
    return {"title": f"{report.target}: {counted(worth)}", "text": text, "urgent": urgent}
