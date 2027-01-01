import pytest
from dataclasses import replace
from Modgud.ModgudConfig import ModgudConfig
from Modgud.ModgudLearning import Known, caught_up, day_of, held_back, refused

DAY, NOON = 86_400, 1_798_545_600.0         # 2026-12-29 12:00 UTC
CONFIG = ModgudConfig()
NEW = Known(("192.0.2.1",))
SLOW = Known(("192.0.2.1",), rate=0.4, refused_at=NOON, asked=30, name="a", refusals=1, wait=3)


def test_a_refusal_teaches_four_fifths_of_the_last_minute():
    after = refused(NEW, 30, NOON - 1, NOON, CONFIG, "www.example.com")
    assert after == Known(("192.0.2.1",), pytest.approx(0.4), NOON, 30, "www.example.com", 1, 3)
    assert refused(NEW, 30, NOON - 1, NOON, ModgudConfig(stay_below=0.5, days_before_more=7)).rate == 0.25


def test_with_too_few_requests_our_speed_wasnt_the_reason():
    after = refused(NEW, 4, NOON - 1, NOON, CONFIG)
    assert (after.rate, after.refusals, after.refused_at) == (None, 0, NOON) and refused(NEW, 5, NOON - 1, NOON, CONFIG).rate is not None
    assert refused(NEW, 4, NOON - 1, NOON, CONFIG, "www.example.com").name == "www.example.com"
    busy = replace(SLOW, busy_on="2026-12-30", good=1)
    assert refused(busy, 4, NOON + DAY - 1, NOON + DAY, CONFIG) == replace(busy, refused_at=NOON + DAY, busy_on=None)       # but that day isn't a good one


def test_what_was_on_its_way_already_is_the_same_refusal():
    assert refused(SLOW, 20, NOON, NOON + 1, CONFIG) is SLOW and refused(SLOW, 20, NOON + 0.1, NOON + 1, CONFIG) is not SLOW


def test_refused_again_it_gets_less_and_waits_twice_as_long():
    again = refused(replace(SLOW, good=2, busy_on="2026-12-30"), 20, NOON + DAY - 1, NOON + DAY, CONFIG, "b")
    assert again == Known(("192.0.2.1",), pytest.approx(0.8 * 20 / 60), NOON + DAY, 20, "b", 2, 6)
    assert refused(again, 20, NOON + 2 * DAY - 1, NOON + 2 * DAY, CONFIG).wait == 12
    # never more than it had, whatever was counted
    assert refused(SLOW, 300, NOON + 5, NOON + 6, CONFIG).rate == 0.4


def test_a_day_counts_once_it_is_over_and_only_when_the_limit_held_us_back():
    tomorrow = NOON + DAY
    assert held_back(NEW, tomorrow) is NEW and caught_up(NEW, tomorrow, CONFIG) is NEW
    assert caught_up(SLOW, NOON + 30 * DAY, CONFIG) is SLOW             # a month without a run proves nothing
    busy = held_back(SLOW, tomorrow)
    assert busy.busy_on == "2026-12-30" and held_back(busy, tomorrow + 60) is busy and caught_up(busy, tomorrow + 60, CONFIG) is busy
    assert caught_up(busy, tomorrow + DAY, CONFIG) == replace(SLOW, good=1)


def test_the_day_of_a_refusal_is_no_good_day():
    assert held_back(SLOW, NOON + 3600) is SLOW


def test_after_enough_good_days_it_gets_more_and_counting_starts_again():
    known = SLOW
    for day in range(1, 4):
        known = caught_up(held_back(known, NOON + day * DAY), NOON + (day + 1) * DAY, CONFIG)
        assert (known.good, known.rate) == ((day, 0.4) if day < 3 else (0, 0.5))
    assert (known.wait, known.refusals, known.busy_on) == (3, 1, None)


def test_days_are_the_same_everywhere():
    assert (day_of(NOON), day_of(NOON + 43_199), day_of(NOON + 43_200)) == ("2026-12-29", "2026-12-29", "2026-12-30")
