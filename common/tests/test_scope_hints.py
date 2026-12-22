import pytest
from common.scope import exact_hosts, wildcard_domains
from common.scope_hints import bare_domains, below_exact_hosts, half_closed, short_scope

SCOPE = ["www.example.com", "example.com", "*.example.net"]


def test_exact_hosts_and_wildcard_domains():
    assert (exact_hosts(SCOPE), wildcard_domains(SCOPE)) == (["www.example.com", "example.com"], ["example.net"])
    assert (exact_hosts(None), wildcard_domains(None)) == ([], [])
    # what is excluded is neither
    assert exact_hosts(SCOPE, ["www.example.com"]) == ["example.com"]
    assert wildcard_domains(["*.a.example.net", "*.example.org"], ["*.a.example.net"]) == ["example.org"]


def test_names_below_an_exact_host_are_counted_under_the_nearest_one():
    names = ["a.www.example.com", "b.www.example.com", "mail.example.com", "example.org", "badexample.com"]
    first, second = below_exact_hosts(names, SCOPE)
    assert first.startswith("1 of them lies below example.com, ") and first.endswith("add '*.example.com' to the scope")
    assert second.startswith("2 of them lie below www.example.com, ")


def test_a_name_left_out_by_an_exclusion_is_no_forgotten_star():
    assert below_exact_hosts(["vpn.corp.example.com"], SCOPE, ["*.corp.example.com"]) == []


def test_nothing_to_point_out():
    assert below_exact_hosts([], SCOPE) == [] and below_exact_hosts(["x.example.org"], SCOPE) == [] and below_exact_hosts(["x.example.org"], None) == []


@pytest.mark.parametrize("exclude, named", [
    (None, None), (["*.corp.example.net"], None),
    (["corp.example.net", "*.corp.example.net"], None),         # all of it
    (["corp.example.net", "*.example.net"], None),              # closed off by a broader one
    (["www.example.com"], None),                                # an exact host: nothing below it is in scope anyway
    (["corp.example.net", "vpn.example.net", "*.vpn.example.net"], "corp.example.net"),
])
def test_an_exclusion_that_leaves_names_below_it_in_scope(exclude, named):
    hints = half_closed(SCOPE, exclude)
    assert hints == ([] if named is None else [f"Excluded without the names below: {named} (to close those off too, also exclude '*.{named}')"])


def test_wildcards_whose_own_domain_isnt_in_scope():
    assert bare_domains(["*.example.com", "example.com", "*.example.net"]) == ["Not in scope itself, only the names below it: example.net"]
    assert bare_domains(["*.example.com", "*.dev.example.com", "example.com"]) == []        # dev.example.com is below *.example.com


def test_a_long_scope_is_shortened():
    assert short_scope(["a.com", "b.com", "c.com"]) == "a.com, b.com, c.com"
    assert short_scope(["a.com", "b.com", "c.com", "d.com", "e.com"]) == "a.com, b.com, c.com and 2 more"
