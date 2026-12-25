import pytest
from Argus.ArgusCompare import compare
from Argus.ArgusConfig import ArgusConfig
from Argus.ArgusResults import EXPIRED, NEW_SITE, OPENED, SITE_GONE, TITLE
from Argus.tests.helpers import SCOPE, answers, timeline, when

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
    assert kinds(*sites[:2]) == [] and kinds(*sites[:3]) == [(SITE_GONE, WWW)] and kinds(*sites) == [(NEW_SITE, WWW), (SITE_GONE, WWW)]
    assert kinds(*sites[:3], confirm_runs=3) == []
    gone = news(*sites[:3])[0]
    assert (gone.run, gone.details) == ("w3", {"urls": [f"https://{WWW}/"], "error": "timeout"})


def test_silence_now_and_then_is_nothing():
    assert kinds(answers(1), answers(2, None), answers(3), answers(4, None), answers(5)) == []


# --- opened ---

@pytest.mark.parametrize("closed", [401, 403])
def test_a_closed_page_that_opens(closed):
    (change,) = news(answers(1, closed), answers(2, title="Admin"))
    assert (change.kind, change.details) == (OPENED, {"url": f"https://{WWW}/", "title": "Admin"})


@pytest.mark.parametrize("sites", [
    [answers(1, 404), answers(2)],                                          # wasn't closed
    [answers(1, 403), answers(2, 404)], [answers(1, 403), answers(2, 301)],         # isn't open
    [answers(1, 403, firewall="Cloudflare"), answers(2)],                   # a firewall let us through: the site itself didn't change
    [answers(1), answers(2, 403), answers(3)],                              # one closed run in between is flickering
    [answers(1, 403), answers(2, 404), answers(3)]])
def test_what_isnt_a_page_that_opened(sites):
    assert OPENED not in [kind for kind, _ in kinds(*sites)]


def test_an_open_page_that_was_closed_for_two_runs_opened_again():
    assert kinds(answers(1), answers(2, 403), answers(3, 403), answers(4)) == [(OPENED, WWW)]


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
