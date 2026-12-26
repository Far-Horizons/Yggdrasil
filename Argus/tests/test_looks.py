import pytest
from Argus.ArgusCompare import compare
from Argus.ArgusConfig import ArgusConfig
from Argus.ArgusLooks import look_changes
from Argus.ArgusReport import message, rows_of, what_happened
from Argus.ArgusResults import LOOKS_DIFFERENT, QUIET, Report
from Argus.tests.helpers import SCOPE, looks_like, timeline

A, NEAR_A, B, C = (1.0, 0.0, 0.0), (1.0, 0.1, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)


def changes(*looks, **more):
    line = timeline(looks=looks, **more)
    return look_changes(line.runs, line.looks)


def told(*looks, **more):
    return [(int(change.run[1:]), change.details["picture"]) for change in changes(*looks, **more)]


def test_a_look_like_none_before_is_told_once():
    assert told(looks_like(1, *A), looks_like(2, *NEAR_A), looks_like(3, *B), looks_like(4, *B)) == [(3, f"{B}.webp")]
    # back and forth is no news, a third look is
    assert told(looks_like(1, *A), looks_like(2, *B), looks_like(3, *A), looks_like(4, *B), looks_like(5, *C)) == [(2, f"{B}.webp"), (5, f"{C}.webp")]


def test_the_first_look_of_every_place_is_where_it_starts():
    assert told(looks_like(1, *A), looks_like(2, *B, name="new.example.com"), looks_like(2, *A)) == []


def test_what_is_told():
    (change,) = changes(looks_like(1, *A), looks_like(2, *B, title="Home", status=404))
    assert (change.kind, change.name, change.details) == (LOOKS_DIFFERENT, "www.example.com", {"url": "https://www.example.com/", "status": 404, "title": "Home", "picture": f"{B}.webp", "before": {"run": "l1", "picture": f"{A}.webp"}})
    assert what_happened(change) == "https://www.example.com/: Home" and rows_of([change]) == [("looks different", "www.example.com", "https://www.example.com/: Home")]
    assert LOOKS_DIFFERENT in QUIET and message(Report("acme", [change], ["l2"])) is None


@pytest.mark.parametrize("more", [{"visited": False}, {"finished": False}, {"status": 429}, {"status": 503}, {"status": None}, {"status": 403, "firewall": "Akamai"}])
def test_what_says_nothing_about_how_it_looks(more):
    assert told(looks_like(1, *A), looks_like(2, *B, **more), looks_like(3, *A)) == [] and told(looks_like(1, *B, **more), looks_like(2, *A)) == []


def test_a_closed_page_of_the_site_itself_and_one_that_chrome_got_through_to_count():
    assert told(looks_like(1, *A), looks_like(2, *B, status=403)) != [] and told(looks_like(1, *A), looks_like(2, *B, firewall="Akamai")) != []


def test_no_picture_is_no_look():
    assert told(looks_like(1, *A), looks_like(2), looks_like(3, *A)) == []


def test_another_model_starts_everything_over():
    looks = [looks_like(1, *A), looks_like(2, *B), looks_like(3, *C)]
    assert told(*looks, models={2: "newer", 3: "newer"}) == [(3, f"{C}.webp")]


def test_only_news_and_only_in_scope():
    line = timeline(looks=[looks_like(1, *A), looks_like(2, *B), looks_like(3, *C), looks_like(1, *A, name="www.example.org"), looks_like(3, *C, name="www.example.org")])
    news = compare(line, {"l1", "l2"}, ArgusConfig(), SCOPE, [])
    assert [(change.name, change.run) for change in news] == [("www.example.com", "l3")]
    assert compare(line, set(), ArgusConfig(), SCOPE, [], first=True) == []
