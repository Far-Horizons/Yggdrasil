import asyncio
import pytest
from datetime import datetime, timezone
from Eidolon.EidolonDue import carried, sort_out, why_due
from Eidolon.EidolonGroups import alike
from Eidolon.EidolonIO import Previous
from Eidolon.EidolonLooks import Looks
from Eidolon.EidolonPictures import Pictures
from Eidolon.EidolonResults import Place
from Eidolon.tests.helpers import look, model, picture, png
from common.fingerprints import packed

NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
PLACE = Place("https://www.example.com/", "www.example.com", 200, reached_from=("http://www.example.com/",))
YESTERDAY, LONG_AGO = "2026-12-25T12:00:00Z", "2026-12-19T12:00:00Z"


# --- who is visited (decision SH11) ---

@pytest.mark.parametrize("before, why", [
    (None, "new"), (look(picture="a.webp", looked_at=YESTERDAY), None), (look(looked_at=YESTERDAY), "there is no picture of it"),
    (look(picture="a.webp", looked_at=LONG_AGO), "it was a while ago"), (look(picture="a.webp", looked_at="2026-12-19T12:00:01Z"), None), (look(picture="a.webp", looked_at="2027-01-01T00:00:00Z"), "it was a while ago"),
    (look(picture="a.webp", looked_at=None), "when it was visited isn't known"), (look(picture="a.webp", looked_at="soon"), "when it was visited isn't known"),
    *((look(picture="a.webp", looked_at=YESTERDAY, seen={"status": 200, "title": None, "firewall": None} | other), "it changed") for other in ({"status": 403}, {"title": "Home"}, {"firewall": "Akamai"})),
])
def test_why_a_place_is_visited(before, why):
    assert why_due(PLACE, before, 7, NOW) == why


def test_every_run_when_that_is_the_setting():
    assert why_due(PLACE, look(picture="a.webp", looked_at="2026-12-26T11:59:59Z"), 0, NOW) == "it was a while ago"


def test_what_isnt_visited_goes_along_with_its_picture(tmp_path):
    name = Pictures(tmp_path / "old", None, 80, 0.01).add(picture("red"), None)[0]
    before = look(picture=name, looked_at=YESTERDAY, taken_at=LONG_AGO, marks=["m"], requests=5)
    gone, new = look("gone", picture="gone.webp", looked_at=YESTERDAY), Place("https://new.example.com/", "new.example.com", 200)
    places = [PLACE, Place(gone.url, gone.name, 200), new]
    due, known = sort_out(places, Previous({before.url: before, gone.url: gone, "https://other/": look("other", picture=name)}, tmp_path / "old"), Pictures(tmp_path / "new", tmp_path / "old", 80, 0.01), 7, NOW)
    assert due == places[1:]                # one whose picture is lost is made again
    (one,) = known
    assert (one.picture, one.taken_at, one.looked_at, one.marks, one.requests, one.visited, one.skipped, one.reached_from) == (name, LONG_AGO, YESTERDAY, ["m"], 5, False, "nothing changed since 2026-12-25", ["http://www.example.com/"])
    assert (tmp_path / "new" / name).is_file() and before.visited and carried(PLACE, before, "x").skipped == "x"


# --- what a visit leaves ---

def looks(tmp_path, before=None, by="a-model c179f8f7f592", fingerprints=True):
    return Looks(Pictures(tmp_path / "new", tmp_path / "old", 80, 0.01), model() if fingerprints is True else fingerprints, before or {}, by)


def test_a_visit_becomes_a_picture_and_a_fingerprint(tmp_path):
    one = asyncio.run(looks(tmp_path).take(look(taken_at="2026-12-26T10:00:00Z"), png("red")))
    assert (tmp_path / "new" / one.picture).is_file() and one.fingerprint == model().of(picture("red")) and (one.taken_at, one.looked_at, one.error) == ("2026-12-26T10:00:00Z", "2026-12-26T10:00:00Z", None)


def test_the_same_picture_as_before_keeps_its_own_date(tmp_path):
    before = look(picture=Pictures(tmp_path / "old", None, 80, 0.01).add(picture("red"), None)[0], taken_at=LONG_AGO)
    take = looks(tmp_path, {before.url: before})
    same = asyncio.run(take.take(look(taken_at="2026-12-26T10:00:00Z"), png("red")))
    assert (same.picture, same.taken_at, same.looked_at) == (before.picture, LONG_AGO, "2026-12-26T10:00:00Z")
    other = asyncio.run(take.take(look(taken_at="2026-12-26T10:00:00Z"), png("blue")))
    assert other.picture != before.picture and other.taken_at == "2026-12-26T10:00:00Z"


def test_a_visit_without_a_picture_or_with_a_broken_one(tmp_path):
    none = asyncio.run(looks(tmp_path).take(look(status=None, looked_at=YESTERDAY), None))
    assert (none.picture, none.fingerprint, none.looked_at) == (None, None, YESTERDAY)
    broken = asyncio.run(looks(tmp_path).take(look(taken_at=YESTERDAY), b"nonsense"))
    assert (broken.picture, broken.taken_at, broken.fingerprint) == (None, None, None) and broken.error.startswith("no picture: ")


def test_without_a_model_there_are_pictures_and_no_fingerprints(tmp_path):
    take = looks(tmp_path, fingerprints=None)
    one = asyncio.run(take.take(look(), png("red")))
    assert one.picture and one.fingerprint is None and take.model is None


def test_fingerprints_of_another_model_are_made_again(tmp_path):
    name = Pictures(tmp_path / "old", None, 80, 0.01).add(picture("red"), None)[0]

    def known():
        return [look(picture=name, fingerprint="b2xk"), look("lost", picture="lost.webp", fingerprint="b2xk"), look("none", fingerprint=None)]
    again = known()
    asyncio.run(looks(tmp_path, by="another").compare_again(again))
    assert [one.fingerprint for one in again] == [model().of(picture("red")), None, None]
    same = known()
    asyncio.run(looks(tmp_path).compare_again(same))
    assert same == known()
    without = known()
    asyncio.run(looks(tmp_path, by="another", fingerprints=None).compare_again(without))
    assert {one.fingerprint for one in without} == {None}


# --- which look alike ---

def test_lookalikes_are_together_and_the_largest_group_is_first():
    a, b = packed([1.0, 0.0, 0.0]), packed([0.0, 1.0, 0.0])
    some = [look("n0", fingerprint=a), look("n1", fingerprint=b), look("n2", fingerprint=packed([1.0, 0.1, 0.0])), look("n3", fingerprint=None), look("n4", fingerprint=b), look("n5", fingerprint=b), look("n6", fingerprint=None)]
    assert [[one.name[:2] for one in group] for group in alike(some, 0.055)] == [["n1", "n4", "n5"], ["n0", "n2"], ["n3"], ["n6"]]
    assert [len(group) for group in alike(some, 0)] == [3, 1, 1, 1, 1] and alike([], 0.1) == []


def test_a_group_doesnt_drift():
    # each looks like the one before it, and the last one nothing like the first
    steps = [look(f"n{n}", fingerprint=packed([10.0 - n, float(n)])) for n in range(11)]
    groups = alike(steps, 0.05)
    assert len(groups) > 2 and not any({"n0.example.com", "n10.example.com"} <= {one.name for one in group} for group in groups)


def test_what_cant_be_compared_is_by_itself():
    some = [look("a", fingerprint=packed([1.0, 0.0])), look("b", fingerprint=packed([1.0, 0.0, 0.0])), look("c", fingerprint="AAAA"), look("d", fingerprint=packed([1.0, 0.0]))]
    assert [[one.name[0] for one in group] for group in alike(some, 0.5)] == [["a", "d"], ["b"], ["c"]]
