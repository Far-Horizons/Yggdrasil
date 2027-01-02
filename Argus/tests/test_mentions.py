from Argus.ArgusCompare import compare
from Argus.ArgusConfig import ArgusConfig
from Argus.ArgusMentions import mention_changes
from Argus.ArgusReport import counted, mention_rows, message, rows_of
from Argus.ArgusResults import MENTION_RECOGNISED, NEW_MENTION, Report
from Argus.tests.helpers import SCOPE, folder, mentions, timeline

WWW, SHOP = "www.example.com", "shop.example.com"
A, B = f"https://{WWW}/a", f"https://{WWW}/b"


def told(*mentioned, read=None, readers=None):
    line = timeline(mentioned=mentioned, read=read or {WWW: (1, 2, 3)}, readers=readers)
    return [(change.kind, change.name, int(change.run[1:]), change.details["value"]) for change in mention_changes(line.runs, line.mentions, line.sites_read)]


def test_what_a_website_never_mentioned_is_told_once():
    assert told(mentions(A, 1, 2, 3), mentions(B, 2, 3)) == [(NEW_MENTION, WWW, 2, B)]
    # gone for a while and back is no news
    assert told(mentions(A, 1, 3)) == []


def test_the_first_time_a_website_is_read_is_where_it_starts():
    assert told(mentions(A, 2), mentions(B, 3), read={WWW: (2, 3), SHOP: (1,)}) == [(NEW_MENTION, WWW, 3, B)]


def test_every_website_by_itself():
    # the same script on two of them, and only one of the two is new there
    script = mentions("{}/api", 1, 2, found_as="call", also={SHOP: (2,)})
    assert told(script, read={WWW: (1, 2), SHOP: (1, 2)}) == [(NEW_MENTION, SHOP, 2, "{}/api")]


def test_what_only_a_better_reader_finds_is_no_news_about_the_website():
    readers = {2: 2, 3: 2}
    assert told(mentions(A, 1, 2), mentions(B, 2), readers=readers) == [(MENTION_RECOGNISED, WWW, 2, B)]
    assert told(mentions(B, 3), readers=readers) == [(NEW_MENTION, WWW, 3, B)]      # that one wasn't there yet when the better one read it first


def test_another_value_behind_the_question_mark_is_the_same():
    assert told(mentions(A + "?t=1", 1, parameters=["t"]), mentions(A + "?t=2", 2, parameters=["t"])) == []
    assert told(mentions(A + "?t=1", 1, parameters=["t"]), mentions(A + "?t=1&u=2", 2, parameters=["u", "t"])) == [(NEW_MENTION, WWW, 2, A + "?t=1&u=2")]
    assert told(mentions(A + "?t=1&u=2", 1, parameters=["t", "u"]), mentions(A + "?u=2&t=1", 2, parameters=["u", "t"])) == []
    assert told(mentions(A, 1, method="GET", found_as="call"), mentions(A, 2, method="POST", found_as="call")) == [(NEW_MENTION, WWW, 2, A)]
    assert told(mentions(A, 1), mentions(A, 2, what="form", found_as="form")) == [(NEW_MENTION, WWW, 2, A)]
    assert told(mentions(A, 1), mentions(A, 2, found_as="redirect")) == []          # how it was mentioned is no difference


def news(line, covered=(), scope=SCOPE, exclude=(), first=False):
    return [(change.kind, change.name, change.details["value"]) for change in compare(line, {folder(run, "mentions") for run in covered}, ArgusConfig(), scope, list(exclude), first=first)]


def test_in_a_report():
    line = timeline(mentioned=[mentions(A, 1, 2, 3), mentions(B, 2, 3), mentions(f"https://{SHOP}/x", 3), mentions("https://{}.example.com/y", 3), mentions("{}/z", 3), mentions("https://{}/w", 3)], read={WWW: (1, 2, 3)})
    assert news(line, covered=[1, 2]) == [(NEW_MENTION, WWW, f"https://{SHOP}/x"), (NEW_MENTION, WWW, "https://{}.example.com/y"), (NEW_MENTION, WWW, "{}/z"), (NEW_MENTION, WWW, "https://{}/w")]
    assert len(news(line, covered=[1])) == 5 and news(line, covered=[1, 2, 3]) == [] and news(line, first=True) == []
    # a website, or where it leads, that left the scope
    assert (NEW_MENTION, WWW, f"https://{SHOP}/x") not in news(line, covered=[1, 2], exclude=[SHOP]) and news(line, covered=[1, 2], exclude=[WWW]) == []


def test_in_words():
    line = timeline(read={WWW: (1, 2), SHOP: (1, 2)}, mentioned=[
        mentions(f"https://{WWW}/login", 2, what="form", found_as="form", method="POST", parameters=["user", "password"]), *(mentions(f"https://{WWW}/{n}", 2) for n in range(7)), mentions(f"http://{WWW}/1", 2),
        mentions("{}/api/save", 2, found_as="call", method="PUT"), mentions(f"https://{WWW}/far", 2, site=SHOP, found_as="redirect"), mentions("https://x.example.com/live", 2, found_as="wanted", site=SHOP)])
    changes = mention_changes(line.runs, line.mentions, line.sites_read)
    assert mention_rows(changes) == [(SHOP, "new: asked for by a script", "https://x.example.com/live"), (SHOP, "new: link", f"https://{WWW}/far"), (WWW, "new: form", "POST /login (user, password)"), (WWW, "new: asked for by a script", "PUT {}/api/save"),
                                     (WWW, "new: link", "/0, /1, /2, /3, /4 and 2 more")]
    assert mention_rows(changes, every_one=True)[-1][2] == "/0, /1, /2, /3, /4, /5, /6"
    assert rows_of(changes) == [] and counted(changes) == "2 mentioning something new" and message(Report("acme", changes, ["m2"])) is None


def test_what_is_recognised_now_is_a_number():
    line = timeline(read={WWW: (1, 2)}, readers={2: 2}, mentioned=[mentions(f"https://{WWW}/{n}", 2) for n in range(1200)])
    changes = mention_changes(line.runs, line.mentions, line.sites_read)
    assert mention_rows(changes) == [(WWW, "recognised now: link", "1,200")] and mention_rows(changes, every_one=True)[0][2].startswith("/0, /1, ")
