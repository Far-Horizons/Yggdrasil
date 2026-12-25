import pytest
from Argus.ArgusReport import CALLED, SHOWN, headline, internal_rows, message, rows_of, what_happened
from Argus.ArgusResults import (BACK, DANGLING, EXPIRED, FINDING, FIRST_SEEN, GONE, GOT_ADDRESS, INTERNAL, KINDS, LOST_ADDRESS, MOVED, NEW_ADDRESS, NO_WILDCARD, NOT_CLOSED, NOT_DANGLING, NEW_SITE, OPENED, SERVICE, SERVICE_AGAIN, SITE_GONE, TITLE,
                                WILDCARD, Change, Report)

ONE, FAR = "192.0.2.1", "198.51.100.7"


def change(kind, name="www.example.com", **details):
    return Change(kind, name, "2026-12-25T10:00:00Z", "r1", (), details)


def takeover(verdict="claimable", name="old.example.com", before=None):
    return change(FINDING, name, finding="dangling", points_at="gone.net", verdict=verdict, score=90, before=before, next_step="Look.")


def new_address(address, name="www.example.com", service=None):
    return change(NEW_ADDRESS, name, address=address, service=service)


def report(*changes, **fields):
    return Report(**({"target": "acme", "changes": list(changes), "runs": [], "names": 104} | fields))


@pytest.mark.parametrize("one, text", [
    (takeover(), "claimable → gone.net"),
    (takeover("edge_case", before="needs_review"), "edge case (was to review) → gone.net"),
    (change(DANGLING, points_at="x.net"), "→ x.net, which doesn't exist"),
    (change(NOT_DANGLING, pointed_at="x.net", same=True, service="x.net", addresses=[ONE]), "x.net exists now: fixed, or claimed by somebody"),
    (change(NOT_DANGLING, pointed_at="x.net", same=False, service="y.net", addresses=[ONE]), "x.net → y.net"), (change(NOT_DANGLING, pointed_at="x.net", same=False, service=None, addresses=[ONE]), "x.net → 192.0.2.1"),
    (change(NOT_DANGLING, status="exists", pointed_at="x.net", same=False, service=None, addresses=[]), "x.net → address unknown: no answer to that question"),
    (change(SERVICE_AGAIN, before="a.net", after="b.net", addresses=[ONE]), "a.net → b.net"),
    (change(FIRST_SEEN, status="exists", source="generated", addresses=[], service=None), "address unknown: no answer to that question (guessed)"),
    (change(OPENED, url="https://a/", leads_to="https://b/x", title="Admin"), "https://a/ was closed, and can be read now at https://b/x: Admin"),
    (change(NOT_CLOSED, url="https://a/", leads_to="https://sso.example.org/", title=None), "https://a/ was closed, and leads to https://sso.example.org/ now"),
    (change(SERVICE, before="a.net", after="b.net", addresses=[ONE]), "a.net → b.net"),
    (change(SERVICE, before="a.net", after=None, addresses=[ONE]), "a.net → no outside service, 192.0.2.1"),
    (change(SERVICE, before=None, after="b.net", addresses=[ONE]), "no outside service → b.net"),
    (change(MOVED, before=[ONE], after=[FAR]), "192.0.2.1 → 198.51.100.7"),
    (change(FIRST_SEEN, service=None, addresses=[ONE, FAR], source="generated"), "192.0.2.1, 198.51.100.7 (guessed)"),
    (change(FIRST_SEEN, service="a.net", addresses=[ONE], source="input"), "a.net (a known name)"),
    (change(FIRST_SEEN, service=None, addresses=[], source=None), "no address (source unknown)"),
    (change(FIRST_SEEN, service=None, addresses=[ONE], source="input", known_by={}), "192.0.2.1 (a known name)"),
    (change(FIRST_SEEN, service=None, addresses=[ONE], source="input", known_by={"thc": "dns", "hexawatch": "certificates", "certspotter": "certificates"}),
     "192.0.2.1 (on a certificate: certspotter, hexawatch; seen in DNS by others: thc)"),
    (change(BACK, addresses=[ONE], last_seen="2026-12-20T00:00:00Z"), "192.0.2.1, last seen 2026-12-20 00:00 UTC"),
    (change(GOT_ADDRESS, addresses=[ONE]), "192.0.2.1"),
    (change(GONE, since="2026-12-24T18:00:00Z", service=None, had=[ONE]), "since 2026-12-24 18:00 UTC, was 192.0.2.1"),
    (change(LOST_ADDRESS, since="2026-12-24T18:00:00Z", service="a.net", had=[ONE]), "since 2026-12-24 18:00 UTC, was a.net"),
    (change(NEW_SITE, sites=[{"url": "http://a/", "status": 301, "title": None}, {"url": "https://a/", "status": 200, "title": "Home"}]), "http://a/ (301), https://a/ (200: Home)"),
    (change(OPENED, url="https://a/", leads_to="https://a/", title="Admin"), "https://a/ was closed, and can be read now: Admin"), (change(OPENED, url="https://a/", leads_to="https://a/", title=None), "https://a/ was closed, and can be read now"),
    (change(TITLE, url="https://a/", title="B"), "https://a/: B"), (change(SITE_GONE, urls=["http://a/", "https://a/"], error="timeout"), "http://a/, https://a/ (timeout)"),
    (change(EXPIRED, url="https://a/", valid_until="2026-12-01"), "https://a/: its certificate ended on 2026-12-01"),
    (change(WILDCARD, "*.w.example.com"), ""),
])
def test_every_change_in_words(one, text):
    assert what_happened(one) == text


def test_every_kind_has_a_name_and_a_way_to_be_counted():
    assert set(CALLED) == set(KINDS)


def test_new_addresses_are_one_line_per_name():
    # a service that rotates its addresses doesn't fill the report, and nothing is left out: it says how many more
    changes = [new_address(f"192.0.2.{n}", service="cdn.net") for n in range(1, 6)] + [new_address(FAR, "api.example.com"), change(NO_WILDCARD, "*.w.example.com")]
    assert rows_of(changes) == [("new address", "www.example.com", "192.0.2.1, 192.0.2.2, 192.0.2.3 and 2 more at cdn.net"), ("new address", "api.example.com", FAR), ("no wildcard", "*.w.example.com", "")]
    assert rows_of(changes, every_address=True)[0][2] == "192.0.2.1, 192.0.2.2, 192.0.2.3, 192.0.2.4, 192.0.2.5 at cdn.net"


def test_the_headline_counts_names_not_addresses_and_findings_by_verdict():
    changes = [takeover(), takeover("needs_review", "b.example.com"), takeover("needs_review", "c.example.com"), change(GONE), new_address(ONE), new_address(FAR)]
    assert headline(report(*changes)) == "acme: 1 claimable, 2 to review, 1 gone, 1 with a new address since the last report; 104 names exist"
    assert headline(report(names=1)) == "acme: nothing changed since the last report; 1 name exists"
    assert headline(report(takeover(), first=True)) == "acme: the first report, a starting point; 104 names exist; 1 claimable"


# --- the message on the desktop (decision AG6) ---

def test_new_addresses_and_wildcards_are_no_reason_for_a_message():
    assert message(report()) is None and message(report(new_address(ONE), change(WILDCARD), change(NO_WILDCARD))) is None


def test_the_message_has_what_matters_and_says_how_many_more():
    changes = [change(GONE, f"n{n}.example.com", since="2026-12-24T18:00:00Z", service=None, had=[ONE]) for n in range(SHOWN + 2)]
    told = message(report(change(MOVED, before=[ONE], after=[FAR]), *changes, new_address(FAR)))
    assert told["title"] == "acme: 1 moved, 7 gone" and not told["urgent"]
    assert told["text"].splitlines()[0] == "moved: www.example.com 192.0.2.1 → 198.51.100.7" and told["text"].splitlines()[-1] == "and 3 more" and len(told["text"].splitlines()) == SHOWN + 1


def test_exactly_what_fits_has_no_more():
    assert "more" not in message(report(*(takeover("needs_review", f"n{n}.example.com") for n in range(SHOWN))))["text"]


@pytest.mark.parametrize("changes, urgent", [([takeover()], True), ([takeover("edge_case")], False), ([change(DANGLING, points_at="x.net")], False), ([change(DANGLING, points_at="x.net"), takeover()], True)])
def test_only_a_name_somebody_can_claim_stays_on_the_screen(changes, urgent):
    assert message(report(*changes))["urgent"] is urgent


# --- likely internal names (Vor's decision CO12) ---

def inside(name):
    return change(INTERNAL, name, valid_until="2027-01-01", known_by=["certspotter"])


def test_likely_internal_names_are_a_line_per_parent_apart_from_the_changes():
    changes = [inside(f"h{n}.corp.example.com") for n in range(7, 0, -1)] + [inside("vpn.example.com"), change(GONE, since="2026-12-24T18:00:00Z", service=None, had=[ONE])]
    assert internal_rows(changes) == [("corp.example.com", 7, "h1, h2, h3, h4, h5 and 2 more"), ("example.com", 1, "vpn")]
    assert internal_rows(changes, every_name=True)[0][2] == "h1, h2, h3, h4, h5, h6, h7"
    assert [kind for kind, *_ in rows_of(changes)] == ["gone"] and internal_rows([]) == []


def test_likely_internal_names_are_counted_but_are_no_reason_for_a_message():
    changes = [inside("a.corp.example.com"), inside("b.corp.example.com")]
    assert "2 likely internal since the last report" in headline(report(*changes)) and message(report(*changes)) is None
    said = message(report(*changes, takeover()))
    assert "internal" not in said["title"] + said["text"] and "corp" not in said["text"]


def test_only_a_new_website_and_a_page_that_opened_are_worth_a_message():
    # Muninn's decision HP13
    quiet = [change(TITLE, url="u", title="B"), change(SITE_GONE, urls=["u"], error="timeout"), change(EXPIRED, url="u", valid_until="2026-12-01")]
    assert message(report(*quiet)) is None and "1 with another title, 1 with a website gone, 1 with an expired certificate" in headline(report(*quiet))
    said = message(report(change(OPENED, url="u", leads_to="u", title=None), change(NEW_SITE, "b.example.com", sites=[{"url": "v", "status": 200, "title": None}]), *quiet))
    assert said["title"] == "acme: 1 open now, 1 with a new website" and len(said["text"].splitlines()) == 2
