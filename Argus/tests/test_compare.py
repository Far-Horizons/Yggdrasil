import pytest
from Argus.ArgusCompare import compare, existing_names
from Argus.ArgusConfig import ArgusConfig
from Argus.ArgusResults import BACK, DANGLING, EXPIRED, FINDING, FIRST_SEEN, GONE, INTERNAL, KINDS, MOVED, NEW_ADDRESS, NO_WILDCARD, QUIET, SITE_GONE, TITLE, WILDCARD
from Argus.tests.helpers import SCOPE, found, seen, timeline

WWW, API, ONE, NEAR, FAR = "www.example.com", "api.example.com", "192.0.2.1", "192.0.2.77", "198.51.100.7"


def news(history, covered=(), first=False, scope=SCOPE, exclude=(), **settings):
    # covered: the runs (numbers for resolved, "t3" for takeover) that earlier reports were about
    names = {f"r{run}" if isinstance(run, int) else run for run in covered}
    return [(change.kind, change.name) for change in compare(history, names, ArgusConfig(output_path=None, **settings), list(scope), list(exclude), first)]


def names(*sightings):
    return [(WWW, one) for one in sightings]


# --- since the last report ---

def test_only_what_the_new_runs_add_is_news():
    history = timeline([*names(seen(1, "resolved", ONE), seen(2, "resolved", FAR)), (API, seen(2, "resolved", ONE, name=API))])
    assert news(history, covered=[1]) == [(MOVED, WWW), (FIRST_SEEN, API)] and news(history, covered=[1, 2]) == []


def test_a_loss_that_the_new_run_confirms_is_news():
    history = timeline(names(seen(1, "resolved", ONE), seen(2, "gone"), seen(3, "gone")))
    assert news(history, covered=[1]) == [(GONE, WWW)] and news(history, covered=[1, 2]) == [(GONE, WWW)]
    assert news(timeline(names(seen(1, "resolved", ONE), seen(2, "gone"))), covered=[1]) == []


def test_reports_that_were_missed_leave_no_gap():
    history = timeline(names(*(seen(run, "resolved", ONE) for run in (1, 2)), seen(3, "gone"), seen(4, "gone"), seen(5, "resolved", ONE)))
    assert news(history, covered=[1]) == [(BACK, WWW), (GONE, WWW)]


def test_the_same_thing_can_be_news_twice():
    runs = [seen(1, "resolved", ONE), seen(2, "gone"), seen(3, "gone"), seen(4, "resolved", ONE), seen(5, "gone"), seen(6, "gone")]
    assert news(timeline(names(*runs)), covered=[1, 2, 3, 4]) == [(GONE, WWW)]


def test_an_old_file_that_is_imported_later_makes_no_old_news():
    # it shows the name was there even earlier: first seen moves to run 1, but it was told already. What it did show for the first time is news
    history = timeline([*names(seen(1, "resolved", ONE), seen(2, "resolved", ONE)), (API, seen(1, "resolved", ONE, name=API))])
    assert news(history, covered=[2]) == [(FIRST_SEEN, API)]


def test_the_first_report_is_a_starting_point_but_a_takeover_doesnt_wait():
    history = timeline(names(seen(1, "resolved", ONE)), findings=[found(1, "claimable")], wildcards={1: ["w.example.com"]})
    assert news(history, first=True) == [(FINDING, "old.example.com")]
    assert news(history) == [(FINDING, "old.example.com"), (FIRST_SEEN, WWW), (WILDCARD, "*.w.example.com")]


def test_what_left_the_scope_is_left_out():
    history = timeline([*names(seen(1, "resolved", ONE)), (API, seen(1, "resolved", ONE, name=API))], findings=[found(1, name=API)], wildcards={1: ["api.example.com"]})
    assert news(history, exclude=[API, "*.api.example.com"]) == [(FIRST_SEEN, WWW)] and news(history, scope=["*.example.org"]) == []


def test_the_most_important_comes_first_and_names_are_in_order():
    history = timeline([("b.example.com", seen(2, "resolved", ONE, name="b.example.com")), ("a.example.com", seen(2, "resolved", ONE, name="a.example.com")),
                        *names(seen(1, "resolved", ONE), seen(2, "resolved", NEAR)), (API, seen(1, "resolved", ONE, name=API)), (API, seen(2, "dangling", cname=["x.net"], name=API))])
    assert news(history, covered=[1]) == [(DANGLING, API), ("service", API), (FIRST_SEEN, "a.example.com"), (FIRST_SEEN, "b.example.com"), (NEW_ADDRESS, WWW)]


def test_the_settings_reach_the_rules():
    history = timeline(names(seen(1, "resolved", ONE), seen(2, "resolved", NEAR), seen(3, "gone")))
    assert news(history, covered=[1], confirm_runs=1, network_v4=28) == [(MOVED, WWW), (GONE, WWW)]
    six = timeline(names(seen(1, "resolved", "2001:db8:1:1::1"), seen(2, "resolved", "2001:db8:1:2::1")))
    assert news(six, covered=[1]) == [(NEW_ADDRESS, WWW)] and news(six, covered=[1], network_v6=64) == [(MOVED, WWW)]


def test_how_many_names_exist():
    history = timeline([*names(seen(1, "resolved", ONE), seen(2, "gone")), (API, seen(1, "no_ip", name=API)), ("x.example.com", seen(1, "resolved", ONE, name="x.example.com"))])
    assert existing_names(history, SCOPE, ["x.example.com"]) == 1


def test_every_kind_has_a_place_in_the_report_and_only_seven_are_quiet():
    assert len(set(KINDS)) == len(KINDS) == 19 and QUIET == {NEW_ADDRESS, TITLE, SITE_GONE, EXPIRED, WILDCARD, NO_WILDCARD, INTERNAL}


# --- wildcards ---

BELOW = "a.w.example.com"


def below(*runs):
    # a name right below the parent, so the run looked at the parent
    return [(BELOW, seen(run, "resolved", ONE, name=BELOW)) for run in runs]


@pytest.mark.parametrize("history, expected", [
    (timeline(below(1, 2, 3), wildcards={1: ["w.example.com"]}), [WILDCARD, NO_WILDCARD]),
    (timeline(below(1, 2), wildcards={1: ["w.example.com"]}), [WILDCARD]),                                       # one run isn't enough
    (timeline(below(1, 2, 3, 4), wildcards={1: ["w.example.com"], 3: ["w.example.com"]}), [WILDCARD]),           # nor two that aren't in a row
    (timeline(below(1) + names(seen(2, "resolved", ONE), seen(3, "resolved", ONE)), wildcards={1: ["w.example.com"]}), [WILDCARD]),     # nobody looked
    (timeline(below(1, 2, 3), wildcards={1: ["w.example.com"]}, unknown={2: ["w.example.com"], 3: ["w.example.com"]}), [WILDCARD]),       # no answer
    (timeline(below(1, 2, 3), wildcards={1: ["w.example.com"]}, stopped=[2, 3]), [WILDCARD]),
    (timeline(below(1, 2, 3, 4, 5, 6), wildcards={1: ["w.example.com"], 6: ["w.example.com"]}), [WILDCARD, NO_WILDCARD, WILDCARD]),
])
def test_a_wildcard_comes_at_once_and_goes_after_two_runs_that_looked(history, expected):
    assert sorted(kind for kind, name in news(history) if name == "*.w.example.com") == sorted(expected)


def test_a_wildcard_that_is_now_reported_higher_up_didnt_go():
    history = timeline(below(1, 2, 3), wildcards={1: ["w.example.com"], 2: ["example.com"], 3: ["example.com"]})
    assert [name for kind, name in news(history) if kind in (WILDCARD, NO_WILDCARD)] == ["*.example.com", "*.w.example.com"]


# --- takeover findings ---

def test_a_finding_is_news_when_it_is_new_or_more_serious():
    history = timeline(findings=[found(1, "needs_review"), found(2, "claimable"), found(3, "needs_review")])
    assert news(history, covered=["t1", "t2"]) == []                    # it got better
    better = timeline(findings=[found(1, "needs_review"), found(2, "claimable")])
    assert news(better, covered=["t1"]) == [(FINDING, "old.example.com")] and news(better, covered=["t1", "t2"]) == []
    (change,) = compare(better, {"t1"}, ArgusConfig(output_path=None), SCOPE, [])
    assert (change.details["verdict"], change.details["before"], change.details["points_at"], change.details["next_step"]) == ("claimable", "needs_review", "gone.provider.net", "Look at it.")


def test_a_name_that_points_somewhere_else_is_a_new_finding():
    history = timeline(findings=[found(1), found(2, target="other.net")])
    assert news(history, covered=["t1"]) == [(FINDING, "old.example.com")]


def test_what_the_last_run_that_judged_a_name_left_out_stands_no_more():
    # a wildcard can have several findings, one per target; the second run found only one of them, the third both again
    both = [found(run, name="*.w.example.com", target=target, kind="dangling_wildcard") for run, target in ((1, "a.net"), (1, "b.net"), (2, "a.net"), (3, "a.net"), (3, "b.net"))]
    history = timeline(findings=both)
    assert [change.details["points_at"] for change in compare(history, {"t1", "t2"}, ArgusConfig(output_path=None), SCOPE, [])] == ["b.net"]


@pytest.mark.parametrize("verdict", ["not_claimable", None, "something_new"])
def test_a_verdict_that_isnt_worth_telling(verdict):
    assert news(timeline(findings=[found(1, verdict)])) == []


def test_the_most_serious_finding_comes_first():
    history = timeline(findings=[found(1, "needs_review", "a.example.com"), found(1, "claimable", "z.example.com", score=40), found(1, "claimable", "b.example.com", score=90)])
    assert [name for _, name in news(history)] == ["b.example.com", "z.example.com", "a.example.com"]


def test_a_name_a_run_didnt_judge_keeps_its_last_verdict():
    history = timeline(findings=[found(1, "claimable"), found(2, "claimable", "b.example.com"), found(3, "claimable")])
    assert news(history, covered=["t1", "t2"]) == []
