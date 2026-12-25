import pytest
from Bifrost.BifrostAddresses import is_public


@pytest.mark.parametrize("address", ["1.1.1.1", "8.8.8.8", "2606:4700:4700::1111", "::ffff:1.1.1.1", "64:ff9b::101:101", "2002:101:101::1", "100.63.255.255"])
def test_public_addresses(address):
    assert is_public(address)


@pytest.mark.parametrize("address", [
    "10.0.0.5", "172.16.0.1", "192.168.1.1", "127.0.0.1", "0.0.0.0", "169.254.169.254",     # the last: a cloud's metadata service
    "100.64.0.1",                   # inside a provider's network (carrier-grade NAT)
    "192.0.2.1", "240.0.0.1", "255.255.255.255", "224.0.0.1",
    "::1", "::", "fe80::1", "fe80::1%eth0", "fd00::1", "2001:db8::1", "ff02::1",
])
def test_addresses_that_arent_on_the_internet(address):
    assert not is_public(address)


@pytest.mark.parametrize("address", ["::ffff:192.168.1.1", "64:ff9b::c0a8:101", "2002:c0a8:101::1", "::ffff:127.0.0.1"])
def test_a_private_ipv4_address_inside_an_ipv6_one_is_still_private(address):
    assert not is_public(address)
