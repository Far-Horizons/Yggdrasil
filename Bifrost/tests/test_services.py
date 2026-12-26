import pytest
from Bifrost.BifrostServices import SERVICES, Services, why_not_own_check


@pytest.mark.parametrize("host", [*SERVICES, "Public-DNS.info.", "us.aws.cdn.hf.co"])
def test_a_listed_service_may_be_asked_over_https_only(host):
    assert Services().why_not(host) is None
    assert "only asked over https" in Services().why_not(host, https=False)


@pytest.mark.parametrize("host", ["example.org", "evil.public-dns.info", "public-dns.info.example.org", "cdn.hf.co", "evilcdn.hf.co", "x.huggingface.co", ""])
def test_anything_else_isnt_a_service(host):
    assert "isn't one of the listed services" in Services().why_not(host)


def test_registries_are_the_ones_that_were_added_also_over_http():
    services = Services()
    assert services.why_not("rdap.example.net") is not None
    services.registries.add("rdap.example.net")
    assert services.why_not("RDAP.example.net") is None and services.why_not("rdap.example.net", https=False) is None
    assert Services().why_not("rdap.example.net") is not None       # not shared between runs


@pytest.mark.parametrize("old, new, same", [
    ("rdap.example.net", "rdap2.example.net", True),
    ("rdap.example.net", "Example.net.", True),
    ("rdap.example.net", "rdap.example.org", False),
    ("rdap.other.net", "rdap2.other.net", False),       # not a registry to begin with
    ("192.0.2.1", "192.0.2.2", False),                  # no domain, so nothing to have in common
])
def test_a_registry_may_send_us_on_within_its_own_domain(old, new, same):
    services = Services()
    services.registries |= {"rdap.example.net", "192.0.2.1"}
    assert services.moved_registry(old, new) is same


@pytest.mark.parametrize("name, allowed", [
    ("o-o.myaddr.l.google.com", True), ("one.one.one.one", True), ("k3j2h1.example.com", True), ("K3J.Example.com", True),
    ("example.com", False), ("www.google.com", False), ("x.one.one.one.one", False), ("target.example.org", False),
])
def test_own_checks_ask_about_a_few_names_only(name, allowed):
    assert (why_not_own_check(name) is None) is allowed
