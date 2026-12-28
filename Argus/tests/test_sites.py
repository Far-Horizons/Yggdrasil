import pytest
from Argus.ArgusCompare import compare
from Argus.ArgusConfig import ArgusConfig
from Argus.ArgusResults import EXPIRED, NEW_SITE, NOT_CLOSED, OPENED, SITE_GONE, TITLE
from Argus.tests.helpers import SCOPE, answers, seen, timeline, when

WWW, API = "www.example.com", "api.example.com"
HTTP = f"http://{WWW}/"


def news(*sites, covered=("w1",), first=False, stopped=(), exclude=(), confirm_runs=2):
    # covered: what earlier reports were about. By default the first run, which is where websites start
    found = compare(timeline(sites=sites, stopped=stopped), set(covered), ArgusConfig(output_path=None, confirm_runs=confirm_runs), list(SCOPE), list(exclude), first)
    return found


def kinds(*sites, **how):
    return [(change.kind, change.name) for change in news(*sites, **how)]


# --- new websites ---

def test_the_first_run_is_where_it_starts():
    # Argus reported on this target before there was a Muninn: its first run brings no flood of news
    assert kinds(answers(1), answers(1, name=API), covered=()) == [] == kinds(answers(1), covered=("r1",))


def test_a_name_that_answers_for_the_first_time():
    (change,) = news(answers(1), answers(1, None, name=API), answers(2), answers(2, 404, name=API, title="Nope"))
    assert (change.kind, change.name, change.run, change.time) == (NEW_SITE, API, "w2", when(2))
    assert change.details == {"sites": [{"url": f"https://{API}/", "status": 404, "title": "Nope"}]}


def test_a_name_that_wasnt_there_before_counts_too():
    assert kinds(answers(1), answers(2), answers(2, name=API)) == [(NEW_SITE, API)]


def test_http_and_https_together_are_one_change():
    (change,) = news(answers(1, name=API), answers(2, url=HTTP), answers(2))
    assert [site["url"] for site in change.details["sites"]] == [HTTP, f"https://{WWW}/"]


def test_the_start_is_the_first_run_that_was_complete():
    # run 1 was stopped before it got to api, so api in run 2 isn't new
    assert kinds(answers(1), answers(2), answers(2, name=API), stopped=(1,)) == []
    assert kinds(answers(1), answers(2), answers(3), answers(3, name=API), stopped=(1,), covered=("w1", "w2")) == [(NEW_SITE, API)]


def test_a_website_is_told_about_once():
    sites = [answers(1), answers(2), answers(2, name=API), answers(3), answers(3, name=API)]
    assert kinds(*sites, covered=("w1", "w2")) == []


# --- gone ---

def test_gone_after_two_silent_runs_and_new_when_it_comes_back():
    sites = [answers(1), answers(2, None), answers(3, None), answers(4)]
    others = [answers(run, name=API) for run in (1, 2, 3, 4)]
    assert kinds(*sites[:2], *others) == [] and kinds(*sites[:3], *others) == [(SITE_GONE, WWW)] and kinds(*sites, *others) == [(NEW_SITE, WWW), (SITE_GONE, WWW)]
    assert kinds(*sites[:3], *others, confirm_runs=3) == []
    gone = news(*sites[:3], *others)[0]
    assert (gone.run, gone.details) == ("w3", {"urls": [f"https://{WWW}/"], "error": "timeout"})


def test_silence_now_and_then_is_nothing():
    assert kinds(answers(1), answers(2, None), answers(3), answers(4, None), answers(5)) == []


# --- opened ---

@pytest.mark.parametrize("closed", [401, 403])
def test_a_closed_page_that_opens(closed):
    (change,) = news(answers(1, closed), answers(2, title="Admin"))
    assert (change.kind, change.details) == (OPENED, {"url": f"https://{WWW}/", "leads_to": f"https://{WWW}/", "title": "Admin"})


@pytest.mark.parametrize("sites", [
    [answers(1, 404), answers(2)],                                          # wasn't closed
    [answers(1, 403), answers(2, 404)], [answers(1, 403), answers(2, 301)],         # isn't open
    [answers(1, 403, firewall="Cloudflare"), answers(2)],                   # a firewall let us through: the site itself didn't change
    [answers(1), answers(2, 403), answers(3)],                              # one closed run in between is flickering
    [answers(1, 403), answers(2, 404), answers(3)]])
def test_what_isnt_a_page_that_opened(sites):
    assert OPENED not in [kind for kind, _ in kinds(*sites)]


def test_an_open_page_that_was_closed_for_two_runs_is_no_discovery():
    assert kinds(answers(1), answers(2, 403), answers(3, 403), answers(4)) == [(NOT_CLOSED, WWW)]        # we could read it before (RV7)


# --- titles and certificates ---

def test_a_title_it_never_had():
    sites = [answers(1, title="A"), answers(2, title="B"), answers(3, title="A"), answers(4, title="B"), answers(5, 404, title="Error"), answers(6)]
    (change,) = news(*sites)
    assert (change.kind, change.run, change.details) == (TITLE, "w2", {"url": f"https://{WWW}/", "title": "B"})
    assert kinds(answers(1), answers(2, title="First")) == []


def test_a_page_two_addresses_end_at_is_told_about_once():
    sites = [answers(run, url=url, final_url=f"https://{WWW}/", title=title) for run, title in ((1, "A"), (2, "B")) for url in (HTTP, f"https://{WWW}/")]
    assert kinds(*sites) == [(TITLE, WWW)]
    # one that ends at a page nobody asked for is told about at the address that was asked
    assert kinds(*(answers(run, final_url="https://x.example.com/", title=title) for run, title in ((1, "A"), (2, "B")))) == [(TITLE, WWW)]


def test_an_expired_certificate_is_told_once():
    # run 2 is on 2026-12-01
    assert when(2).startswith("2026-12-01")
    sites = [answers(1, until="2026-11-30"), answers(2, until="2026-11-30")]
    assert kinds(*sites, covered=()) == [(EXPIRED, WWW)] and kinds(*sites) == []
    assert kinds(answers(1, until="2026-12-01"), answers(2, until="2026-12-01")) == []
    assert news(*sites, covered=())[0].details == {"url": f"https://{WWW}/", "valid_until": "2026-11-30"}


# --- the report ---

def test_the_first_report_and_what_left_the_scope():
    sites = [answers(1), answers(2), answers(2, name=API)]
    assert kinds(*sites, covered=(), first=True) == [] and kinds(*sites, exclude=[API]) == []


def test_what_matters_most_comes_first():
    sites = [answers(1, 403), answers(1, title="A", name="b.example.com"), answers(2), answers(2, title="B", name="b.example.com"), answers(2, name=API)]
    assert [kind for kind, _ in kinds(*sites)] == [OPENED, NEW_SITE, TITLE]


# --- the logic review of 2026-12-25: a closed page that leads somewhere now (decision RV7) ---

LOGIN = "https://login.example.com/"


def closed_then(*later, before=()):
    return kinds(answers(1, 403), *before, *later)


def test_a_closed_page_that_leads_to_a_page_nobody_could_read_before():
    (change,) = news(answers(1, 403), answers(2, final_url=LOGIN, title="Admin login"))
    assert (change.kind, change.details) == (OPENED, {"url": f"https://{WWW}/", "leads_to": LOGIN, "title": "Admin login"})


def test_a_login_page_we_knew_is_only_in_the_report():
    # one login in front of everything: every closed address "opened" at once
    assert closed_then(answers(2, final_url=LOGIN, title="Login"), before=[answers(1, name=API, final_url=LOGIN)]) == [(NOT_CLOSED, WWW)]
    assert closed_then(answers(2, 302), before=[]) == [(NOT_CLOSED, WWW)]          # and so is one out of the scope


def test_several_addresses_that_open_at_one_page_are_one_message():
    sites = [answers(1, 403), answers(1, 403, name=API), answers(2, final_url=LOGIN), answers(2, name=API, final_url=LOGIN)]
    assert sorted(kind for kind, _ in kinds(*sites)) == [NOT_CLOSED, OPENED]


@pytest.mark.parametrize("between", [answers(2, 502), answers(2, 429), answers(2, 403, firewall="Cloudflare")])
def test_a_server_in_trouble_doesnt_undo_that_it_was_closed(between):
    # 403, then a 502 for one run, then open: nobody was told
    assert (OPENED, WWW) in kinds(answers(1, 403), between, answers(3), covered=("w1", "w2"))


# --- the logic review: silence, and what was never asked ---

def test_silence_in_a_run_that_was_stopped_or_got_nothing_at_all_is_nothing():
    others = [answers(1, name=API), answers(4, name=API)]
    assert kinds(answers(1), answers(2, None), answers(3, None), answers(4), *others, stopped=(2, 3), covered=("w1",)) == []
    assert kinds(answers(1), answers(2, None), answers(2, None, name=API), answers(3, None), answers(3, None, name=API), answers(4), *others) == []      # our own network


def test_an_address_an_earlier_run_never_got_to_isnt_new():
    # its server kept saying "too many requests" in run 1, so it isn't in there; the name was known
    def found(*names_and_runs):
        return [change.name for change in compare(timeline([(name, seen(run, "resolved", "192.0.2.1", name=name)) for name, run in names_and_runs], sites=[answers(1), answers(2), answers(2, name=API)]),
                                                  {"w1", "r1"}, ArgusConfig(output_path=None), list(SCOPE), []) if change.kind == NEW_SITE]
    assert found((API, 1)) == [] and found((API, 2)) == [API]
    assert kinds(answers(1), answers(1, None, name=API), answers(2), answers(2, name=API)) == [(NEW_SITE, API)]        # asked, and silent then


def test_websites_start_with_a_run_that_got_an_answer():
    assert kinds(answers(1, None), answers(2), answers(3), covered=("w1",)) == []


def test_https_and_http_on_another_port_are_one_place():
    secure, plain = f"https://{WWW}:8443/", f"http://{WWW}:8443/"
    assert kinds(answers(1, url=secure), answers(1, name=API), answers(2, url=plain), answers(2, name=API)) == []


# --- the logic review: told once, and told at all ---

def test_two_parts_of_a_website_on_another_port_are_two_places():
    app, shop = f"https://{WWW}:8443/app", f"https://{WWW}:8443/shop"
    assert kinds(answers(1, url=app), answers(1, None, url=shop), answers(2, url=app), answers(2, url=shop)) == [(NEW_SITE, WWW)]


def test_a_page_several_addresses_end_at_is_told_once_whoever_asked_it():
    sites = [answers(run, name=name, url=f"{scheme}://{name}/", final_url="https://home.example.com/", title=title)
             for run, title in ((1, "A"), (2, "B")) for name in (WWW, API) for scheme in ("http", "https")]
    assert [kind for kind, _ in kinds(*sites)] == [TITLE]


def test_an_expired_certificate_of_an_address_that_sends_on_is_told():
    sites = [answers(1), answers(2, final_url=LOGIN, until="2026-11-30"), answers(2, name="login.example.com", url=LOGIN)]
    assert (EXPIRED, WWW) in kinds(*sites)
