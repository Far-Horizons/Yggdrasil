import httpx
import pytest
from Bifrost.BifrostChrome import USER_AGENT
from Bifrost.BifrostGate import IN_SCOPE, Gate, PagePart, Visit
from Bifrost.BifrostHTTP import HttpClient
from Bifrost.BifrostParts import CALL, DOCUMENT, FONT, IMAGE, MEDIA, NOT_ALLOWED, OTHER, PING, SCRIPT, SENDS_DATA, STYLE, Permission, Refusal, Wanted, may_load
from Heimdall.HeimdallDecision import Rules
from common.path_scope import PathScope

# Only the rule: nothing is asked here. What a visit gets and what goes over the wire is in Viracocha/tests/test_files.py
WWW, CDN = "https://www.example.com/", "https://cdn.provider.org/a.js"


def may(url, what=DOCUMENT, method="GET", headers=None, main=False, page=WWW, began=WWW, outside=True, as_browser=True, **rules):
    warnings = []
    gate = Gate(Rules(**({"scope": ["*.example.com"], "scope_exclude": ["*.corp.example.com"]} | rules)), warn=warnings.append)
    client = HttpClient(gate, 1, stand_in=httpx.MockTransport(lambda request: 1 / 0), as_browser=as_browser)
    answer = may_load(Wanted(url, what, method, headers or {}, main), client, page, began, outside)
    assert warnings == [] and gate.refused == 0         # only asking is no mistake of a module
    return answer


@pytest.mark.parametrize("what", [DOCUMENT, STYLE, SCRIPT, FONT, IMAGE, CALL, OTHER])
@pytest.mark.parametrize("method", ["GET", "OPTIONS"])
def test_everything_at_the_target_that_sends_no_data(what, method):
    answer = may("https://api.example.com/x", what, method)
    assert isinstance(answer, Permission) and answer.reason == IN_SCOPE and answer.any_certificate


@pytest.mark.parametrize("url, what, method, why, said", [
    (WWW, CALL, "POST", SENDS_DATA, ""), (CDN, SCRIPT, "PUT", SENDS_DATA, ""), (WWW, CALL, "HEAD", SENDS_DATA, ""), (WWW, PING, "GET", SENDS_DATA, ""),
    (WWW + "a.mp4", MEDIA, "GET", NOT_ALLOWED, "films and sound"), ("ftp://www.example.com/", DOCUMENT, "GET", NOT_ALLOWED, "only http and https"), (WWW + "\x01", SCRIPT, "GET", NOT_ALLOWED, "not an address"),
    (CDN, DOCUMENT, "GET", NOT_ALLOWED, "only what draws the page"), (CDN, CALL, "GET", NOT_ALLOWED, "only what draws the page"), (CDN, FONT, "OPTIONS", NOT_ALLOWED, "only what draws the page"),
    ("https://x.corp.example.com/a.css", STYLE, "GET", NOT_ALLOWED, "excluded"), ("https://203.0.113.7/a.css", STYLE, "GET", NOT_ALLOWED, "whose it is"), ("https://[/a.css", STYLE, "GET", NOT_ALLOWED, ""),
])
def test_what_a_page_may_not_have(url, what, method, why, said):
    answer = may(url, what, method)
    assert isinstance(answer, Refusal) and answer.why == why and said in answer.detail


@pytest.mark.parametrize("what", [STYLE, SCRIPT, FONT, IMAGE])
def test_what_draws_the_page_may_come_from_elsewhere_with_a_right_certificate(what):
    answer = may(CDN, what, began="https://shop.example.com/x", page="https://www.example.com/y")
    assert (answer.reason, answer.any_certificate) == (PagePart("shop.example.com"), False)
    assert isinstance(may(CDN, what, outside=False), Refusal)


def test_which_headers_go_along():
    given = {"User-Agent": "Headless", "Host": "evil", "Cookie": "a=1", "Authorization": "t", "Referer": WWW, "Origin": "https://www.example.com"}
    own, others = may(WWW + "a.js", SCRIPT, headers=given).headers, may(CDN, SCRIPT, headers=given).headers
    assert {name for name in own if not name.startswith("Sec-")} == {"Cookie", "Authorization", "Referer", "Origin"} and {name for name in others if not name.startswith("Sec-")} == {"Referer", "Origin"}
    assert (own["Sec-Fetch-Site"], others["Sec-Fetch-Site"], others["Sec-Fetch-Mode"]) == ("same-origin", "cross-site", "cors") and USER_AGENT not in own.values()
    assert may(WWW, main=True).headers["Sec-Fetch-User"] == "?1" and may(WWW + "f").headers["Sec-Fetch-Dest"] == "iframe"
    assert may(WWW, main=True, headers={"Accept": "x"}, as_browser=False).headers == {"Accept": "x"}


def test_whose_file_it_is_goes_by_the_page_the_visit_is_at_now():
    assert may("https://shop.example.com/a.css", STYLE, page="https://shop.example.com/", began=WWW).headers["Sec-Fetch-Site"] == "same-origin"


def test_a_visit_gets_what_lies_outside_the_path_scope_and_nothing_excluded():
    paths = (PathScope(include=("www.example.com/app",), exclude=("*/contact",)),)
    app = WWW + "app"
    assert may(WWW + "static/a.js", SCRIPT, began=app, page=WWW + "login", paths=paths).reason == Visit("www.example.com", "/app")
    assert "is excluded" in may(WWW + "contact/a.js", SCRIPT, began=app, paths=paths).detail
    assert "where the visit began" in may(WWW + "x", SCRIPT, began=WWW + "login", paths=paths).detail


@pytest.mark.parametrize("url, what, method, began, ours", [
    (WWW + "api", CALL, "POST", WWW, True), ("https://api.example.com/x?a=1", CALL, "DELETE", WWW, True), (WWW + "beacon", PING, "POST", WWW, True),
    ("https://x.corp.example.com/", CALL, "POST", WWW, False), ("https://stats.provider.org/", CALL, "POST", WWW, False), ("https://stats.provider.org/", PING, "POST", WWW, False),
    (WWW + "contact", CALL, "POST", WWW, False), (WWW + "%63ontact/send", CALL, "POST", WWW, False), (WWW + "\x01", CALL, "POST", WWW, False), ("https://[/", CALL, "POST", WWW, False),
])
def test_what_it_wanted_to_send_may_only_be_kept_when_it_was_for_the_target(url, what, method, began, ours):
    answer = may(url, what, method, began=began, paths=(PathScope(exclude=("*/contact",)),))
    assert answer == Refusal(SENDS_DATA, at_target=ours)


def test_outside_the_path_scope_goes_by_where_the_visit_began():
    # as for what may be asked there (decision PA4): a login page it was sent on to belongs to the visit
    part = (PathScope(include=("www.example.com/app",)),)
    assert may(WWW + "login", CALL, "POST", began=WWW + "app", paths=part).at_target and not may(WWW + "login", CALL, "POST", began=WWW + "other", paths=part).at_target
