# What a website mentions that it never did before (Seshat's decision RD14): links, forms, and what its scripts ask for. Only in the report.
#
# Per website and not per address: a script gets another name with every release, and would be a new text every time. The first time a website is
# read is where it starts, or a new website would be a hundred changes. And as with software: when Seshat reads better than the time before, what
# is new is only "recognised now".
#
# What isn't mentioned any more is no news: a text that didn't change isn't always read again, so not seen says nothing.
from Argus.ArgusResults import MENTION_RECOGNISED, NEW_MENTION, Change
from Mimir.MimirResults import MentionHistory, Run

MENTIONS = "mentions"


def what_it_is(mention: MentionHistory) -> tuple:
    # without the values behind the "?": a page that gives every visitor another number in its links has nothing new on it
    return mention.what, mention.value.partition("?")[0], mention.method, tuple(sorted(set(mention.parameters)))


def mention_changes(runs: list[Run], mentions: list[MentionHistory], sites_read: dict[str, set[str]]) -> list[Change]:
    # runs: the ones to look at, oldest first
    reading = [run for run in runs if run.format == MENTIONS]
    place = {run.folder: n for n, run in enumerate(reading)}
    first: dict[tuple, tuple[int, MentionHistory]] = {}        # (website, what it is) -> the first run that has it
    for mention in mentions:
        for site, folders in mention.seen.items():
            at = min((place[folder] for folder in folders if folder in place), default=None)
            key = (site, what_it_is(mention))
            if at is not None and (key not in first or at < first[key][0]):
                first[key] = at, mention
    changes = []
    for (site, what), (at, mention) in first.items():
        run = reading[at]
        before = [reading[place[folder]] for folder in sites_read.get(site, ()) if folder in place and place[folder] < at]
        if not before:
            continue                    # the website's first time
        better = all(one.reader_version != run.reader_version for one in before)
        changes.append(Change(MENTION_RECOGNISED if better else NEW_MENTION, site, run.time, run.folder, what, {
            "what": mention.what, "value": mention.value, "found_as": mention.found_as, "method": mention.method, "parameters": list(mention.parameters)}))
    return changes
