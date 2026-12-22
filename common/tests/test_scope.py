import pytest
from common.scope import at_or_below, clean_scope_entry, covers, entry_domain, in_scope, is_excluded, scope_apex


# --- cleaning ---

@pytest.mark.parametrize("entry, clean", [
    ("example.com", "example.com"),
    ("*.example.com", "*.example.com"),             # the star says which kind of entry it is, so it stays
    (" *.Example.COM. ", "*.example.com"),
    ("Shop.Example.com", "shop.example.com"),
    ("teapot491.messwithdns.com.", "teapot491.messwithdns.com"),
    ("api.*.example.com", "api.*.example.com"),     # a star elsewhere is left alone, so the config check rejects it
])
def test_clean_scope_entry(entry, clean):
    assert clean_scope_entry(entry) == clean


def test_the_domain_an_entry_is_about():
    assert (entry_domain("*.example.com"), entry_domain("example.com")) == ("example.com", "example.com")


# --- the rule: what an entry covers (decisions EH1, EH2) ---

@pytest.mark.parametrize("entry, name, expected", [
    ("*.example.com", "api.example.com", True),
    ("*.example.com", "a.b.example.com", True),         # any depth
    ("*.example.com", "example.com", False),            # not the bare domain: a program that means it lists it
    ("*.example.com", "badexample.com", False),         # same ending, but not below it: the dot matters
    ("*.example.com", "example.com.evil.net", False),
    ("*.api.example.com", "example.com", False),        # nothing above it
    ("example.com", "example.com", True),
    ("example.com", "api.example.com", False),          # an exact host: nothing below it
    ("api.example.com", "example.com", False),
    ("example.com", "badexample.com", False),
])
def test_covers(entry, name, expected):
    assert covers(entry, name) is expected


@pytest.mark.parametrize("entry, below, expected", [
    ("*.example.com", "*.example.com", True),           # everything below example.com
    ("*.example.com", "*.dev.example.com", True),
    ("*.dev.example.com", "*.example.com", False),      # only part of it
    ("example.com", "*.example.com", False),
    ("*.example.com", "*.badexample.com", False),
])
def test_a_name_with_a_star_asks_about_everything_below_it(entry, below, expected):
    # what a wildcard probe needs to know, and whether one entry lies inside another
    assert covers(entry, below) is expected


# --- scope_apex ---

def test_scope_apex_is_the_domain_of_the_matching_entry():
    assert scope_apex("api.shop.example.com", ["*.other.com", "*.shop.example.com"]) == "shop.example.com"
    assert scope_apex("shop.example.com", ["shop.example.com"]) == "shop.example.com"


def test_scope_apex_picks_the_broadest_of_overlapping_entries():
    # an exact host inside a wildcard entry is part of it: guesses may be built next to it
    assert scope_apex("api.shop.example.com", ["*.shop.example.com", "api.shop.example.com", "*.example.com"]) == "example.com"


def test_scope_apex_is_none_outside_every_entry():
    assert scope_apex("api.example.net", ["*.example.com", "shop.example.org"]) is None
    assert scope_apex("example.com", ["*.example.com"]) is None


# --- is_excluded and in_scope: exclusions follow the same rule (EH3) ---

def test_nothing_is_excluded_without_exclusions():
    assert is_excluded("corp.example.com", None) is False
    assert is_excluded("corp.example.com", []) is False


@pytest.mark.parametrize("exclude, corp, vpn", [
    (["corp.example.com"], False, True),                            # only the host: the names below it stay in scope
    (["*.corp.example.com"], True, False),                          # only the names below it
    (["corp.example.com", "*.corp.example.com"], False, False),     # all of corp
])
def test_an_exclusion_takes_away_what_it_says(exclude, corp, vpn):
    scope = ["*.example.com"]
    assert (in_scope("corp.example.com", scope, exclude), in_scope("vpn.corp.example.com", scope, exclude)) == (corp, vpn)
    assert in_scope("api.example.com", scope, exclude) and in_scope("notcorp.example.com", scope, exclude)


def test_in_scope_without_a_scope_only_checks_exclusions():
    assert in_scope("anything.example.net")
    assert not in_scope("corp.example.com", None, ["corp.example.com"])


def test_a_program_page_reads_as_it_is_written():
    # Monash's (Bugcrowd): exact hosts and one wildcard
    scope = ["www.monash.edu", "monash.edu", "connect.monash.edu", "*.gp.monash.edu"]
    for name in ("monash.edu", "connect.monash.edu", "vpn.gp.monash.edu", "a.b.gp.monash.edu"):
        assert in_scope(name, scope), name
    for name in ("mail.monash.edu", "dev.connect.monash.edu", "gp.monash.edu"):
        assert not in_scope(name, scope), name


# --- at_or_below: who owns a name, whatever is in scope ---

@pytest.mark.parametrize("name, expected", [
    ("example.com", True), ("a.example.com", True),                 # the wildcard's own domain too
    ("shop.example.net", True), ("x.shop.example.net", True),       # below an exact host: out of scope, but its owner's
    ("example.net", False), ("badexample.com", False),
])
def test_at_or_below(name, expected):
    assert at_or_below(name, ["*.example.com", "shop.example.net"]) is expected
