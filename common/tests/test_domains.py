import pytest
from dataclasses import FrozenInstanceError
from common.domains import is_own_name, registrable_domain
from common.domains import clean_name, is_valid_domain, Domain, parse_domain, parse_domain_set


def make_domain(length):
    # builds a domain of exactly `length` characters out of 63-char labels,
    # so only the total length limit can be the reason it gets rejected
    labels = []
    remaining = length
    while remaining > 0:
        label_len = min(63, remaining)
        labels.append("a" * label_len)
        remaining -= label_len + 1  # +1 for the dot that joins it to the next label
    domain = ".".join(labels)
    assert len(domain) == length
    return domain


# --- Basic behaviour ---

@pytest.mark.parametrize("good", [
    "example.com",
    "api.staging.example.com",
    "dev-api.example.com",
    "a.b",                       # shortest possible labels
    "123.example.com",           # labels may be all digits
    "xn--mnchen-3ya.example.com",
])
def test_accepts_valid_domains(good):
    assert is_valid_domain(good)


@pytest.mark.parametrize("bad", [
    "",
    "a..b.example.com",          # empty label
    ".example.com",              # leading dot
    "example.com.",              # trailing dot (the harvester strips it before calling)
    "-api.example.com",          # label starts with hyphen
    "api-.example.com",          # label ends with hyphen
    "under_score.example.com",
    "API.example.com",           # uppercase (the harvester lowercases before calling)
    "münchen.example.com",
    "api example.com",
])
def test_rejects_malformed_domains(bad):
    assert not is_valid_domain(bad)


def test_single_label_is_valid_syntax():
    # is_valid_domain only checks how the text is built, not whether a real suffix is in it.
    # Throwing out names like this is parse_domain's job (see test_parse_returns_none_without_domain_or_suffix).
    assert is_valid_domain("localhost")


def test_hyphens_inside_a_label_are_valid():
    assert is_valid_domain("a-b--c.example.com")


# --- Label length limit (63) ---

def test_label_at_limit_is_valid():
    assert is_valid_domain("a" * 63 + ".example.com")


def test_label_over_limit_is_rejected():
    assert not is_valid_domain("a" * 64 + ".example.com")


def test_last_label_over_limit_is_rejected():
    assert not is_valid_domain("example." + "a" * 64)


def test_long_label_in_the_middle_is_rejected():
    # every label is checked, not just the first one
    assert not is_valid_domain("api." + "a" * 64 + ".example.com")


# --- Total length limit (253) ---

def test_domain_at_limit_is_valid():
    assert is_valid_domain(make_domain(253))


def test_domain_over_limit_is_rejected():
    assert not is_valid_domain(make_domain(254))


# --- Domain ---

def test_fqdn_joins_labels_domain_and_suffix():
    d = Domain(labels=("api", "main"), domain="example", suffix="com")
    assert d.fqdn == "api.main.example.com"


def test_fqdn_without_labels_is_the_apex():
    d = Domain(labels=(), domain="example", suffix="com")
    assert d.fqdn == "example.com"


def test_fqdn_with_multi_part_suffix():
    d = Domain(labels=("api",), domain="example", suffix="co.uk")
    assert d.fqdn == "api.example.co.uk"


def test_apex_ignores_labels():
    d = Domain(labels=("api", "main"), domain="example", suffix="co.uk")
    assert d.apex == "example.co.uk"


def test_equal_domains_are_the_same_in_a_set():
    # the permutator keeps Domains in a set and checks "domain not in harvested_domains",
    # which only works when two Domains with the same parts count as one
    a = Domain(labels=("api",), domain="example", suffix="com")
    b = Domain(labels=("api",), domain="example", suffix="com")
    assert a == b
    assert len({a, b}) == 1
    assert b in {a}


def test_domains_with_different_labels_are_different():
    a = Domain(labels=("api",), domain="example", suffix="com")
    b = Domain(labels=("dev",), domain="example", suffix="com")
    assert a != b
    assert len({a, b}) == 2


def test_label_order_matters():
    a = Domain(labels=("api", "dev"), domain="example", suffix="com")
    b = Domain(labels=("dev", "api"), domain="example", suffix="com")
    assert a != b


def test_domain_is_frozen():
    d = Domain(labels=("api",), domain="example", suffix="com")
    with pytest.raises(FrozenInstanceError):
        d.labels = ("dev",)


# --- parse_domain ---

def test_parse_splits_subdomain_into_labels_in_order():
    assert parse_domain("api.main.example.com") == Domain(labels=("api", "main"), domain="example", suffix="com")


def test_parse_apex_domain_has_no_labels():
    # "".split(".") gives [""], so an apex domain must not end up with one empty label
    assert parse_domain("example.com") == Domain(labels=(), domain="example", suffix="com")


def test_parse_multi_part_suffix():
    # co.uk is one suffix, so "example" is the domain and not a label
    assert parse_domain("api.example.co.uk") == Domain(labels=("api",), domain="example", suffix="co.uk")


@pytest.mark.parametrize("domain", [
    "example.com",
    "api.example.com",
    "api.main.example.co.uk",
])
def test_parse_then_fqdn_gives_back_the_input(domain):
    assert parse_domain(domain).fqdn == domain


@pytest.mark.parametrize("bad", [
    "",
    "localhost",         # no suffix at all
    "foo.invalidtld",    # unknown suffix
    "co.uk",             # a bare suffix with no domain in front of it
])
def test_parse_returns_none_without_domain_or_suffix(bad):
    assert parse_domain(bad) is None


def test_parse_keeps_hyphens_and_digits_in_labels():
    assert parse_domain("dev-api1.example.com") == Domain(labels=("dev-api1",), domain="example", suffix="com")


def test_parse_does_not_repair_malformed_input():
    # validation is the caller's job (is_valid_domain); parse_domain must not hide broken input
    assert parse_domain("a..b.example.com").labels == ("a", "", "b")


# --- parse_domain_set ---

def test_parse_set_parses_every_domain():
    assert parse_domain_set({"api.example.com", "example.co.uk"}) == {
        Domain(labels=("api",), domain="example", suffix="com"),
        Domain(labels=(), domain="example", suffix="co.uk"),
    }


def test_parse_set_drops_unparseable_domains():
    # a mix: only the domains parse_domain can handle survive, the rest are skipped without an error
    assert parse_domain_set({"api.example.com", "localhost", "foo.invalidtld", ""}) == {
        Domain(labels=("api",), domain="example", suffix="com"),
    }


def test_parse_set_merges_duplicates():
    # the input is a set, so real duplicates can't come in, but the result must be a set as well
    result = parse_domain_set({"api.example.com"})
    assert isinstance(result, set)
    assert len(result) == 1


def test_parse_set_of_nothing_is_empty():
    assert parse_domain_set(set()) == set()


# --- scope: parse_domain with a scope ---

MESSWITHDNS = ["teapot491.messwithdns.com", "*.teapot491.messwithdns.com"]


def test_scope_entry_becomes_the_apex():
    d = parse_domain("sub1.teapot491.messwithdns.com", scope=MESSWITHDNS)
    assert d == Domain(labels=("sub1",), domain="teapot491", suffix="messwithdns.com")
    assert d.apex == "teapot491.messwithdns.com"
    assert d.fqdn == "sub1.teapot491.messwithdns.com"


def test_without_a_scope_the_same_name_has_the_public_suffix_apex():
    # the reason scope exists: here teapot491 is just a label, free to be permuted
    assert parse_domain("sub1.teapot491.messwithdns.com").apex == "messwithdns.com"


def test_scope_entry_itself_has_no_labels():
    assert parse_domain("teapot491.messwithdns.com", scope=MESSWITHDNS).labels == ()


def test_scope_keeps_every_label_below_the_apex():
    d = parse_domain("real.wild.teapot491.messwithdns.com", scope=MESSWITHDNS)
    assert d.labels == ("real", "wild")


@pytest.mark.parametrize("name", [
    "messwithdns.com",                    # above the scope
    "sandbox.messwithdns.com",            # someone else's zone
    "sub1.sandbox.messwithdns.com",
    "xteapot491.messwithdns.com",         # same ending, but not below the scope entry
    "example.com",
])
def test_names_outside_the_scope_give_none(name):
    assert parse_domain(name, scope=MESSWITHDNS) is None


def test_scope_with_several_entries():
    scope = ["*.example.com", "*.shop.example.org"]
    assert parse_domain("api.example.com", scope=scope).apex == "example.com"
    assert parse_domain("cdn.shop.example.org", scope=scope).apex == "shop.example.org"
    assert parse_domain("example.org", scope=scope) is None


def test_overlapping_scope_entries_use_the_broadest_as_apex():
    d = parse_domain("api.shop.example.com", scope=["*.shop.example.com", "*.example.com"])
    assert d == Domain(labels=("api", "shop"), domain="example", suffix="com")


def test_apex_scope_entry_parses_like_the_public_suffix_list():
    # a scope entry that is a registrable domain gives the same Domain as no scope at all
    assert parse_domain("api.example.co.uk", scope=["*.example.co.uk"]) == parse_domain("api.example.co.uk")


@pytest.mark.parametrize("name", ["corp.example.com", "vpn.corp.example.com"])
def test_excluded_names_give_none(name):
    assert parse_domain(name, scope=["*.example.com"], exclude=["corp.example.com", "*.corp.example.com"]) is None


def test_names_next_to_an_exclusion_still_parse():
    assert parse_domain("api.example.com", scope=["*.example.com"], exclude=["corp.example.com", "*.corp.example.com"]).labels == ("api",)


def test_exclusions_work_without_a_scope():
    assert parse_domain("vpn.corp.example.com", exclude=["*.corp.example.com"]) is None
    assert parse_domain("api.example.com", exclude=["corp.example.com"]).apex == "example.com"


def test_parse_domain_set_passes_scope_and_exclusions_on():
    names = {"api.example.com", "corp.example.com", "api.example.net"}
    parsed = parse_domain_set(names, scope=["*.example.com"], exclude=["corp.example.com", "*.corp.example.com"])
    assert {d.fqdn for d in parsed} == {"api.example.com"}


def test_a_wildcard_entrys_own_domain_is_the_apex_but_not_in_scope_itself():
    assert parse_domain("api.example.com", scope=["*.example.com"]).apex == "example.com"
    assert parse_domain("example.com", scope=["*.example.com"]) is None


def test_an_exact_host_has_no_labels_to_permute():
    # its name is the apex, so nothing next to it or above it is ever built or probed
    d = parse_domain("connect.example.com", scope=["connect.example.com"])
    assert (d.labels, d.apex) == ((), "connect.example.com")
    assert parse_domain("dev.connect.example.com", scope=["connect.example.com"]) is None


# --- whose name it is ---

@pytest.mark.parametrize("name, expected", [("x.oldcdn-company.net", "oldcdn-company.net"), ("a.b.example.co.uk", "example.co.uk"), ("co.uk", None)])
def test_registrable_domain(name, expected):
    assert registrable_domain(name) == expected


@pytest.mark.parametrize("host, own", [("gone.example.com", True), ("x.provider.net", False), ("a.shop.example-cdn.net", True), ("other.example-cdn.net", False)])
def test_the_targets_own_names(host, own):
    # under the same registrable domain, or below any domain of the scope
    assert is_own_name(host, "www.example.com", ["dev.example.com", "shop.example-cdn.net"]) is own


def test_two_names_without_a_registrable_domain_arent_each_others():
    assert not is_own_name("co.uk", "org.uk", [])


# --- names as a certificate or an outside source writes them ---

@pytest.mark.parametrize("raw, expected", [
    ("www.example.com", ("www.example.com", False)), (" WWW.Example.com. ", ("www.example.com", False)), ("*.dev.example.com", ("dev.example.com", True)),
    ("*.*.example.com", ("example.com", True)), ("w*.example.com", None), ("me@example.com", None), ("_dmarc.example.com", None), ("a b.example.com", None),
    ("", None), ("*.", None), ("https://www.example.com/", None), ("www.example.com\nx.example.com", None), ("a" * 64 + ".example.com", None),
])
def test_cleaning_a_name(raw, expected):
    assert clean_name(raw) == expected


@pytest.mark.parametrize("host, name, scope, own", [
    ("acme.azurewebsites.net", "www.example.com", ["*.example.com", "acme.azurewebsites.net"], False),       # deleted, anybody can take it (RV4)
    ("x.acme.github.io", "www.acme.github.io", ["*.acme.github.io"], True),                                 # the same account there
    ("other.github.io", "acme.github.io", ["acme.github.io"], False),
    ("github.io", "acme.github.io", ["acme.github.io"], False),
    ("shop.example.net", "www.example.com", ["*.example.com", "*.example.net"], True)])
def test_a_host_at_a_shared_provider_is_only_its_accounts(host, name, scope, own):
    assert is_own_name(host, name, scope) is own


@pytest.mark.parametrize("onward, hops", [
    ({}, []), ({"x": "y"}, []), ({"a": "b"}, ["b"]), ({"a": "b", "b": "c"}, ["b", "c"]), ({"a": "a"}, []), ({"a": "b", "b": "a"}, ["b"]), ({"a": "b", "b": "c", "c": "b"}, ["b", "c"]),
])
def test_following_a_chain_also_when_it_goes_round(onward, hops):
    from common.domains import follow
    assert follow("a", onward) == hops
