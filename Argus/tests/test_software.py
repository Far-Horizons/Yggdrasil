import pytest
from Argus.ArgusCompare import compare
from Argus.ArgusConfig import ArgusConfig
from Argus.ArgusReport import message, rows_of, software_rows, what_happened
from Argus.ArgusResults import NEW_SITE, NEW_SOFTWARE, RECOGNISED, SOFTWARE_GONE, VERSION, Report
from Argus.tests.helpers import SCOPE, answers, runs_there, timeline, when

WWW, API = "www.example.com", "api.example.com"


def news(*software, covered=("s1",), lists=None, sites=(), confirm_runs=2, exclude=(), first=False):
    return compare(timeline(software=software, lists=lists, sites=sites), set(covered), ArgusConfig(output_path=None, confirm_runs=confirm_runs), list(SCOPE), list(exclude), first)


def kinds(*software, **how):
    return [(change.kind, change.details["product"], "/".join(change.details["versions"])) for change in news(*software, **how)]


# --- new, another version, gone ---

def test_new_software_at_a_place_we_knew():
    (change,) = news(runs_there(1, "Swifty 1.2"), runs_there(2, "Swifty 1.2", "Jenkins 2.4"))
    assert (change.kind, change.name, change.run, change.time) == (NEW_SOFTWARE, WWW, "s2", when(2))
    assert change.details == {"url": f"https://{WWW}/", "product": "Jenkins", "versions": ["2.4"]}


def test_the_first_look_at_a_place_is_where_it_starts():
    assert kinds(runs_there(1, "A"), runs_there(2, "A"), runs_there(2, "B", name=API)) == [] == kinds(runs_there(1, "A"), covered=())


def test_another_version_and_what_it_was():
    (change,) = news(runs_there(1, "A 1.2"), runs_there(2, "A 1.3"))
    assert (change.kind, change.details["before"], change.details["versions"]) == (VERSION, ["1.2"], ["1.3"])
    # one that shows for the first time is news as well; one that goes back and forth, or doesn't show, isn't
    assert kinds(runs_there(1, "A"), runs_there(2, "A 1")) == [(VERSION, "A", "1")]
    assert kinds(runs_there(1, "A 1"), runs_there(2, "A 2"), runs_there(3, "A 1"), runs_there(4, "A"), runs_there(5, "A 2"), covered=("s1", "s2")) == []
    (change,) = news(runs_there(1, "A 1"), runs_there(2, "A"), runs_there(3, "A 3"), covered=("s1", "s2"))
    assert change.details["before"] == ["1"]


def test_gone_after_two_looks_and_new_when_it_comes_back():
    history = [runs_there(1, "A 1", "B"), runs_there(2, "B"), runs_there(3, "B"), runs_there(4, "B"), runs_there(5, "A 1", "B")]
    assert kinds(*history[:2]) == [] and kinds(*history[:3]) == [(SOFTWARE_GONE, "A", "1")] == kinds(*history[:4]) and kinds(*history[:4], covered=("s1", "s2", "s3")) == []
    assert kinds(*history, covered=("s1", "s2", "s3", "s4")) == [(NEW_SOFTWARE, "A", "1")]
    assert kinds(*history[:2], confirm_runs=1) == [(SOFTWARE_GONE, "A", "1")]
    assert kinds(runs_there(1, "A"), runs_there(2), runs_there(3, "A"), runs_there(4)) == []       # not in a row


def test_a_run_that_didnt_look_at_a_place_says_nothing_about_it():
    assert kinds(runs_there(1, "A"), runs_there(2, "A", name=API), runs_there(3, "A", name=API), runs_there(4, "A", name=API)) == []


# --- what isn't a change ---

def test_only_what_is_shown_and_was_seen_itself():
    assert kinds(runs_there(1, "A"), runs_there(2, "A", "(Counter)", "PHP?")) == [] == kinds(runs_there(1, "A", "(Counter)", "PHP?"), runs_there(2, "A"), runs_there(3, "A"))


@pytest.mark.parametrize("answer", [{"firewall": "Akamai", "status": 403}, {"status": 429}, {"status": 500}, {"status": 503}])
def test_an_answer_that_says_nothing_about_the_site(answer):
    assert kinds(runs_there(1, "A"), runs_there(2, "Akamai", **answer), runs_there(3, **answer), runs_there(4, "A")) == []
    assert kinds(runs_there(1, "Akamai", **answer), runs_there(2, "A")) == []           # and it isn't where a place starts
    assert kinds(runs_there(1, "A"), runs_there(2, status=404), runs_there(3, status=404)) == [(SOFTWARE_GONE, "A", "")]


def test_a_look_at_a_part():
    part = {"notes": ["its page wasn't kept"]}
    assert kinds(runs_there(1, "A", "B"), runs_there(2, "A", **part), runs_there(3, "A", **part)) == []             # B may be there
    assert kinds(runs_there(1, "A"), runs_there(2, "A", "C", **part)) == [(NEW_SOFTWARE, "C", "")]
    assert kinds(runs_there(1, "A", **part), runs_there(2, "A", "B")) == []                                         # it was there all along
    assert kinds(runs_there(1, "A", **part), runs_there(2, "A", "B"), runs_there(3, "A", **part), runs_there(4, "A", "B", "C"), covered=("s1", "s2", "s3")) == [(NEW_SOFTWARE, "C", "")]
    assert kinds(runs_there(1, "A", **part), runs_there(2, "A", "B", **part)) == [(NEW_SOFTWARE, "B", "")]          # a page that is never whole


def test_other_signatures_arent_a_change_of_the_site():
    # decision TC11
    assert kinds(runs_there(1, "A 1", "Old"), runs_there(2, "A 2", "B 3"), lists={2: "newer"}) == [(RECOGNISED, "B", "3")]
    # what isn't recognised any more is no news, however long; and it isn't new when it is again
    more = [runs_there(1, "A", "Old"), runs_there(2, "A"), runs_there(3, "A"), runs_there(4, "A"), runs_there(5, "A", "Old")]
    assert kinds(*more, lists={run: "newer" for run in range(2, 6)}) == []
    # changed in between the two looks that it takes to be gone
    assert kinds(*more[:3], lists={3: "newer"}) == []
    assert kinds(runs_there(1, "A"), runs_there(2, "A"), runs_there(3), runs_there(4), lists={run: "newer" for run in range(2, 5)}) == [(SOFTWARE_GONE, "A", "")]
    assert kinds(runs_there(1, "A 1"), runs_there(2, "A 2"), runs_there(3, "A 3"), lists={2: "newer", 3: "newer"}, covered=("s1", "s2")) == [(VERSION, "A", "3")]


def test_what_left_the_scope_and_the_first_report():
    software = [runs_there(1, "A", name="x.corp.example.com"), runs_there(2, "B", name="x.corp.example.com")]
    assert kinds(*software) == [(NEW_SOFTWARE, "B", "")] and kinds(*software, exclude=["*.corp.example.com"]) == [] == kinds(*software, first=True)


# --- a new website says what it runs ---

def new_site(*software, **more):
    sites = [answers(1, name=WWW), answers(2, name=WWW), answers(2, name=API, title="Login", **more)]
    return next(change for change in news(*software, sites=sites, covered=("w1",)) if change.kind == NEW_SITE)


def test_a_new_website_says_what_it_runs():
    change = new_site(runs_there(2, "Java?", "Plain", "KNOWN", "Jenkins 2.4", "(Counter)", name=API))
    assert change.details["sites"][0]["software"] == ["Jenkins 2.4", "KNOWN", "Plain"]
    assert what_happened(change) == f"https://{API}/ (200: Login), runs Jenkins 2.4, KNOWN, Plain"
    report = Report("acme", [change], [])
    assert "runs Jenkins 2.4" in message(report)["text"]


def test_http_and_https_say_it_once_unless_they_differ():
    other = f"http://{API}/"
    sites = [answers(1), answers(2), answers(2, name=API), answers(2, name=API, url=other)]

    def said(*products):
        changes = news(runs_there(2, "A", name=API), runs_there(2, *products, name=API, url=other), sites=sites, covered=("w1",))
        return what_happened(next(change for change in changes if change.kind == NEW_SITE))
    assert said("A") == f"{other} (200), https://{API}/ (200), runs A"
    assert said("B") == f"{other} (200; runs B), https://{API}/ (200; runs A)" and said() == f"{other} (200), https://{API}/ (200; runs A)"


def test_a_website_that_leads_somewhere_else_runs_what_is_there():
    change = new_site(runs_there(2, "A", name="login.example.com", reached_from=[f"https://{API}/"]))
    assert change.details["sites"][0]["software"] == ["A"]


def test_only_from_the_run_that_read_that_file_and_not_too_much():
    change = new_site(runs_there(3, "A", name=API))
    assert "software" not in change.details["sites"][0] and what_happened(change) == f"https://{API}/ (200: Login)"
    assert new_site(runs_there(2, *"abcdef", name=API)).details["sites"][0]["software"] == ["a", "b", "c", "d", "2 more"]
    assert what_happened(new_site(runs_there(2, name=API))) == f"https://{API}/ (200: Login)"


# --- the report ---

def test_the_same_change_at_many_places_is_one_line_in_a_section_of_its_own():
    names = [f"{letter}.example.com" for letter in "abcde"]
    changes = news(*(runs_there(1, "jQuery 1.8", "Old", name=name) for name in names), *(runs_there(run, "jQuery 3.7", "New", name=name) for run in (2, 3) for name in names))
    assert software_rows(changes) == [("new", "New", "a.example.com, b.example.com, c.example.com and 2 more"), ("other version", "jQuery 1.8 → 3.7", "a.example.com, b.example.com, c.example.com and 2 more"),
                                      ("gone", "Old", "a.example.com, b.example.com, c.example.com and 2 more")]
    assert software_rows(changes, every_place=True)[0][2] == ", ".join(names) and rows_of(changes) == []
    assert message(Report("acme", changes, [])) is None
    shown = software_rows(news(runs_there(1, "A"), runs_there(1, "A", url=f"http://{WWW}/"), runs_there(2, "A 1"), runs_there(2, "A 1", url=f"http://{WWW}/")))
    assert shown == [("other version", "A (no version) → 1", WWW)]          # one name, two places
    assert software_rows(news(runs_there(1), runs_there(2, "B 1/2"), lists={2: "newer"})) == [("recognised now", "B 1/2", WWW)]
