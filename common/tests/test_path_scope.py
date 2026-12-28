import pytest
from common.path_scope import PathScope, about_site, decoded, in_path_scope, name_and_path, path_covers, path_excluded_by, readings, split_path_entry, start_paths

SHOP = "shop.example.com"


def closed(*entries):
    return PathScope(exclude=entries)


def opened(*entries):
    return PathScope(include=entries)


# --- what an entry says ---

def test_an_entry_is_a_site_and_a_path():
    assert split_path_entry("shop.example.com/api/v1") == ("shop.example.com", "/api/v1")
    assert split_path_entry("*/contact") == ("*", "/contact")
    assert split_path_entry("shop.example.com") == ("shop.example.com", "")


def test_an_address_is_a_name_and_a_path():
    assert name_and_path("https://Shop.example.com:8443/api?x=1#top") == ("shop.example.com", "/api?x=1")
    assert name_and_path("http://shop.example.com.") == ("shop.example.com", "/") and name_and_path("nothing") == ("", "nothing")


@pytest.mark.parametrize("site, name, expected", [
    ("*", "anything.example.net", True),
    ("shop.example.com", "shop.example.com", True),
    ("shop.example.com", "www.shop.example.com", False),        # sites read like the domain scope (decision EH1)
    ("*.example.com", "shop.example.com", True),
    ("*.example.com", "example.com", False),
])
def test_which_sites_an_entry_is_about(site, name, expected):
    assert about_site(site, name) is expected


@pytest.mark.parametrize("pattern, path, expected", [
    ("/api", "/api", True),
    ("/api", "/api/users/7", True),             # what is below it too (decision PA1)
    ("/api", "/apis", False),
    ("/api", "/", False),
    ("/api", "/v1/api", False),
    ("/api/v1", "/api", False),
    ("/", "/", True),                           # the whole site
    ("/", "/anything/at/all", True),
    ("/*contact*", "/contact", True),
    ("/*contact*", "/en/contact-us.aspx", True),
    ("/*contact*", "/about", False),
    ("/*/settings", "/en/settings", True),
    ("/*/settings", "/en/settings/profile", True),
    ("/*/settings", "/a/b/settings", True),     # a star is any text, slashes too
    ("/*/settings", "/settings", False),
    ("/*/settings", "/en/settingsx", False),
    ("/*/settings", "/en/settingsx/settings", True),        # not the first place it occurs, but a later one
    ("/a*b*c", "/a-b-c", True),
    ("/a*b*c", "/a-c-b", False),
    ("/a*b*c", "/abc", True),
    ("/a*a", "/a", False),                      # each part needs a text of its own
    ("/a*aa*a", "/aaa", False),                 # and not one that another part has already
    ("/*.php", "/index.php", True),
    ("/*.php", "/index.php5", False),
])
def test_what_a_path_covers(pattern, path, expected):
    assert path_covers(pattern, path) is expected


def test_a_long_address_doesnt_keep_it_busy():
    assert path_covers("/*a*a*a*a*b", "/" + "a" * 200_000) is False


# --- one page, written in many ways ---

ODD = ["/%63ontact", "/a/../contact", "/a/%2e%2e/contact", "/a/%2E./contact", "//contact", "/x/..//contact", "/./contact", "/contact/", "/contact/.", "/contact%2Fus",
       "/contact%5Cus", "/%2563ontact", "/%252563ontact", "/CONTACT", "/Contact/us", "/contact;session=1", "/contact;a=1/us", "/a/..;/contact", "/a/..;x=1/contact", "/contact.", "/contact%20",
       "/a\\..\\contact", "/\\contact", "/contact?from=/home", "/contact#top", "/contact/us?x=1"]


@pytest.mark.parametrize("path", ["/contact", *ODD])
def test_an_exclusion_holds_however_the_address_is_written(path):
    assert closed("*/contact").excluded_by(SHOP, path) == "*/contact"
    assert not in_path_scope((closed("*/contact"),), SHOP, path)


def test_an_exclusion_is_only_about_its_own_sites():
    assert closed("www.example.com/contact").excluded_by(SHOP, "/contact") is None


def test_an_exclusion_with_capitals_in_it_holds_too():
    assert closed("*/Service/EmailUs.aspx").excluded_by(SHOP, "/service/emailus.aspx") is not None


@pytest.mark.parametrize("path", ["/contacts", "/", "", "/about", "/about?next=/contact", "/about#/contact", "/contact/../about", "/my-contact"])
def test_and_doesnt_close_what_it_isnt_about(path):
    # "/contact/../about" is closed as well: a server that doesn't undo the ".." would see something below /contact
    assert (closed("*/contact").excluded_by(SHOP, path) is not None) is (path == "/contact/../about")


@pytest.mark.parametrize("path", ["/api/../admin", "/api/%2e%2e/admin", "/api/..%2Fadmin", "/api/..;/admin", "/api%2F..%2Fadmin", "/api/%252e%252e/admin", "/API", "/apis", "/admin",
                                  "/admin/../api", "/api\\..\\admin", "//api", "/api%2Fv1", "/api;x=1", "/api."])
def test_an_inclusion_needs_every_reading_to_be_inside(path):
    assert not opened(f"{SHOP}/api").opens(SHOP, path)


@pytest.mark.parametrize("path", ["/api", "/api/", "/api/v1", "/api?x=/admin", "/%61pi", "/api/caf%C3%A9", "/api/v1;x=1", "/api/a%20b"])
def test_and_ordinary_addresses_inside_are_open(path):
    assert opened(f"{SHOP}/api").opens(SHOP, path)


def test_a_path_with_other_letters_is_compared_as_it_reads():
    assert opened(f"{SHOP}/café").opens(SHOP, "/caf%C3%A9/menu") and closed(f"{SHOP}/café").excluded_by(SHOP, "/CAF%C3%89")


def test_undoing_the_encoding_comes_to_an_end():
    assert decoded("/%252563") == "/c" and decoded("/100%") == "/100%"
    assert "/" in readings("") and readings("/a/") == {"/a"}
    assert "/../x" in readings("/../x") and "/x" in readings("/../x")          # above the top is the top


# --- sites, and several rules ---

def test_a_site_without_an_included_path_is_open():
    rules = opened(f"{SHOP}/api", "*.dev.example.com/")
    assert rules.opens("www.example.com", "/anything") and not rules.opens(SHOP, "/anything")
    assert rules.included("www.example.com") == [] and rules.included(SHOP) == ["/api"]


def test_what_is_included_for_one_site_adds_up():
    rules = opened("*/api", f"{SHOP}/cart")
    assert rules.opens(SHOP, "/api") and rules.opens(SHOP, "/cart") and not rules.opens("www.example.com", "/cart")


def test_every_reading_may_be_inside_another_included_path():
    assert opened(f"{SHOP}/a", f"{SHOP}/b").opens(SHOP, "/a/../b")      # /b to one server, below /a to the other


def test_an_exclusion_always_wins():
    rules = (PathScope(include=(f"{SHOP}/api",), exclude=("*/api/internal",)),)
    assert in_path_scope(rules, SHOP, "/api/v1") and not in_path_scope(rules, SHOP, "/api/internal/x")
    assert path_excluded_by(rules, SHOP, "/api/internal") == "*/api/internal" and path_excluded_by(rules, SHOP, "/admin") is None


def test_rules_from_two_places_both_have_to_say_yes():
    target, flags = opened(f"{SHOP}/api"), PathScope(include=(f"{SHOP}/api/v1", "www.example.com/x"), exclude=("*/api/v1/old",))
    for rules in ((target, flags), (flags, target)):
        assert in_path_scope(rules, SHOP, "/api/v1/users")
        assert not in_path_scope(rules, SHOP, "/api/v2") and not in_path_scope(rules, SHOP, "/api/v1/old")
        assert path_excluded_by(rules, SHOP, "/api/v1/old") == "*/api/v1/old"
    assert not in_path_scope((target, opened(f"{SHOP}/admin")), SHOP, "/admin")     # a flag can't open what the target closes


def test_without_rules_everything_is_open():
    assert in_path_scope((), SHOP, "/x") and in_path_scope((PathScope(),), SHOP, "/x") and path_excluded_by((), SHOP, "/x") is None


# --- where to begin (decision PA3) ---

@pytest.mark.parametrize("rules, expected", [
    ((), ["/"]),
    ((opened("www.example.com/api"),), ["/"]),                                  # about another site
    ((opened(f"{SHOP}/settings", f"{SHOP}/dashboard"),), ["/settings", "/dashboard"]),
    ((opened(f"{SHOP}/*/settings"),), []),                                      # no address to ask
    ((opened(f"{SHOP}/*/settings", f"{SHOP}/api"),), ["/api"]),
    ((closed(f"{SHOP}/contact"),), ["/"]),
    ((closed(f"{SHOP}/*"),), []),
    ((PathScope(include=(f"{SHOP}/a", f"{SHOP}/b"), exclude=("*/a",)),), ["/b"]),
    ((opened(f"{SHOP}/api"), opened(f"{SHOP}/api/v1")), ["/api/v1"]),           # /api itself is closed by the second
    ((opened(f"{SHOP}/api"), closed("*/x")), ["/api"]),
    ((opened(f"{SHOP}/api", "*/api"),), ["/api"]),
    ((opened(f"{SHOP}/caf\u00e9/a b"),), ["/caf%C3%A9/a%20b"]),                  # as an address writes it
])
def test_where_a_site_is_begun(rules, expected):
    assert start_paths(rules, SHOP) == expected
