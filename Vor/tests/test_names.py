import pytest
from Vor.VorNames import Names, clean, day
from Vor.VorResults import Hit, Sighting


@pytest.mark.parametrize("text, expected", [
    ("2026-09-26T22:34:35Z", "2026-09-26"), ("2026-12-24", "2026-12-24"), ("2026-02-30", None), ("soon", None), ("", None), (None, None), (5, None),
])
def test_a_day(text, expected):
    assert day(text) == expected


@pytest.mark.parametrize("raw, expected", [
    ("www.example.com", ("www.example.com", False)), (" WWW.Example.com. ", ("www.example.com", False)), ("*.dev.example.com", ("dev.example.com", True)),
    ("*.*.example.com", ("example.com", True)), ("w*.example.com", None), ("me@example.com", None), ("_dmarc.example.com", None), ("a b.example.com", None),
    ("", None), ("*.", None), ("https://www.example.com/", None), ("www.example.com\nx.example.com", None), ("a" * 64 + ".example.com", None),
])
def test_cleaning_a_name(raw, expected):
    assert clean(raw) == expected


def test_a_name_is_kept_once_with_everything_every_source_said():
    names = Names(["*.example.com"])
    assert names.add("thc", Hit("www.example.com", last_seen="2026-01-01")) is True
    assert names.add("thc", Hit("WWW.example.com", last_seen="2026-02-01")) is False
    assert names.add("certspotter", Hit("www.example.com", valid_until="2026-05-01")) is False
    assert names.sightings() == {"www.example.com": [Sighting("certspotter", False, None, None, "2026-05-01"), Sighting("thc", False, None, "2026-02-01")]}


def test_a_wildcard_says_nothing_about_the_name_itself():
    # a certificate for *.dev.example.com that is valid doesn't make dev.example.com a host in use
    names = Names(["*.example.com"])
    names.add("certspotter", Hit("*.dev.example.com", valid_until="2027-01-01"))
    names.add("certspotter", Hit("dev.example.com", valid_until="2026-01-01"))
    assert names.sightings() == {"dev.example.com": [Sighting("certspotter", False, None, None, "2026-01-01"), Sighting("certspotter", True, None, None, "2027-01-01")]}


def test_what_isnt_in_scope_or_isnt_a_name_is_counted_once():
    names = Names(["*.example.com"], ["*.corp.example.com"])
    for raw in ("www.example.net", "WWW.example.net", "x.corp.example.com", "example.com", "me@example.com", "me@example.com"):
        assert names.add("thc", Hit(raw)) is False
    assert (names.outside, names.invalid, names.sightings()) == ({"www.example.net", "x.corp.example.com", "example.com"}, {"me@example.com"}, {})


def test_the_scopes_own_wildcard_isnt_counted_as_left_out():
    names = Names(["*.example.com"])
    names.add("thc", Hit("*.example.com"))
    names.add("thc", Hit("*.example.net"))
    assert (names.outside, names.sightings()) == ({"example.net"}, {})
    both = Names(["*.example.com", "example.com"])
    both.add("thc", Hit("*.example.com"))
    assert list(both.sightings()) == ["example.com"]
