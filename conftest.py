import ipaddress
import urllib.request
import dns.asyncquery
import dns.asyncresolver
import dns.resolver
import curl_cffi
import httpcore._backends.auto
import httpx
import pytest
from Bifrost import BifrostConnection, BifrostCurl, BifrostNetworkCheck, BifrostPage
from Huginn.HuginnLookup import Lookups
from Huginn.HuginnEngine import HuginnEngine
from Modgud import ModgudConfig

# pytest loads this file before every test, in every module.


def is_local_stub(host: str, port: int) -> bool:
    # on this machine (127.x.x.x or ::1) AND not on port 53, where a forwarder to the internet may listen (see below)
    if port == 53:
        return False
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def only_a_local_stub(resolver) -> bool:
    # every DNS server the resolver would ask is on this machine (127.x.x.x or ::1) AND not on port 53.
    # Loopback alone isn't enough: many machines run a forwarder on 127.0.0.53:53 (systemd-resolved, dnsmasq) that
    # passes queries on to the internet. A test stub listens on a random high port, a real DNS server on 53
    if resolver.port == 53:
        return False
    try:
        return all(ipaddress.ip_address(str(server)).is_loopback for server in resolver.nameservers)
    except ValueError:
        return False        # not an IP address (a DoH URL, for example): not on this machine as far as we know


@pytest.fixture(autouse=True)
def no_real_dns(monkeypatch):
    # runs before every test: a DNS query that could leave this machine fails loudly instead of sending traffic.
    # Queries to a stub server on 127.0.0.1, on a port other than 53 (Huginn/tests/test_bench.py), are allowed: they never leave the machine.
    # Most tests that resolve replace the engine (test_resolver.py) or Lookups.lookup (test_proteus.py, test_huginn.py).
    real_async_resolve = dns.asyncresolver.Resolver.resolve
    real_resolve = dns.resolver.Resolver.resolve

    def refuse():
        raise AssertionError("a test tried to send a real DNS query")

    async def guarded_async_resolve(self, *args, **kwargs):
        if not only_a_local_stub(self):
            refuse()
        return await real_async_resolve(self, *args, **kwargs)

    def guarded_resolve(self, *args, **kwargs):
        if not only_a_local_stub(self):
            refuse()
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(dns.asyncresolver.Resolver, "resolve", guarded_async_resolve)
    monkeypatch.setattr(dns.resolver.Resolver, "resolve", guarded_resolve)

    # dnspython's own way of sending one UDP question, which the resolvers above use too and the network check directly
    real_udp = dns.asyncquery.udp

    async def guarded_udp(q, where, timeout=None, port=53, *args, **kwargs):
        if not is_local_stub(where, port):
            refuse()
        return await real_udp(q, where, timeout, port, *args, **kwargs)

    monkeypatch.setattr(dns.asyncquery, "udp", guarded_udp)

    # Huginn's engine has its own sockets; every packet it sends goes through one of these two, so they're guarded too
    real_send_udp = HuginnEngine._send_udp
    real_tcp_exchange = HuginnEngine._tcp_exchange

    def guarded_send_udp(self, transport, packet, address):
        if not is_local_stub(address[0], address[1]):
            refuse()
        return real_send_udp(self, transport, packet, address)

    async def guarded_tcp_exchange(self, packet, address):
        if not is_local_stub(address[0], address[1]):
            refuse()
        return await real_tcp_exchange(self, packet, address)

    monkeypatch.setattr(HuginnEngine, "_send_udp", guarded_send_udp)
    monkeypatch.setattr(HuginnEngine, "_tcp_exchange", guarded_tcp_exchange)


@pytest.fixture(autouse=True)
def modguds_own_settings(monkeypatch, tmp_path_factory):
    # every gate reads Modgud's settings: what I set in the real modgud_config.json can never change the outcome of a test
    monkeypatch.setattr(ModgudConfig, "MODGUD_CONFIG", tmp_path_factory.getbasetemp() / "no_modgud_config.json")


@pytest.fixture(autouse=True)
def good_network(monkeypatch):
    # runs before every test: the network check at the start of a run (BifrostNetworkCheck) finds a good network,
    # without asking anyone: every resolver of a known provider looks things up from its provider's own address, and nobody
    # answers where nobody is. Tests about the check itself set BifrostNetworkCheck.ask to what they need
    async def ask(gate, server, name, rtype):
        if server == BifrostNetworkCheck.NOBODY:
            return None
        provider = BifrostNetworkCheck.provider_of(server)
        return [provider.networks[0].split("/")[0]] if provider is not None else ["192.0.2.99"]
    monkeypatch.setattr(BifrostNetworkCheck, "ask", ask)

    async def fetch(gate, url, resolvers):
        return BifrostPage.Page(url, status=204)        # no login page in front of the web
    monkeypatch.setattr(BifrostNetworkCheck, "fetch", fetch)


def is_this_machine(host: str) -> bool:
    # an HTTP request may only go to this machine: a loopback address or "localhost"
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def no_real_http(monkeypatch):
    # runs before every test: an HTTP request that could leave this machine fails loudly instead of being sent.
    # Everything goes through Bifrost's client (httpx); tests either hand it a stand-in (httpx.MockTransport, which sends
    # nothing and isn't touched here) or a server on 127.0.0.1. Any other way (urllib, plain httpx) is refused outright
    real_async = httpx.AsyncHTTPTransport.handle_async_request
    real_sync = httpx.HTTPTransport.handle_request

    def refuse():
        raise AssertionError("a test tried to send a real HTTP request")

    async def guarded_async(self, request):
        # Bifrost's client may be asked for any name: what counts is where the connection goes, which is guarded below
        by_bifrost = isinstance(self._pool._network_backend, BifrostConnection.PublicOnly)
        if not by_bifrost and not is_this_machine(request.url.host):
            refuse()
        return await real_async(self, request)

    # the lowest place httpx has: every connection it opens, by whatever client
    real_connect = httpcore._backends.auto.AutoBackend.connect_tcp

    async def guarded_connect(self, host, port, *args, **kwargs):
        if not is_this_machine(host):
            refuse()
        return await real_connect(self, host, port, *args, **kwargs)

    # and looking a name up, which asks this machine's own DNS server. A test that needs a name puts its own in this place
    async def no_lookup(host, port):
        if not is_this_machine(host):
            raise AssertionError("a test tried to look up a real name")
        return ["127.0.0.1" if host == "localhost" else host]

    def guarded_sync(self, request):
        if not is_this_machine(request.url.host):
            refuse()
        return real_sync(self, request)

    def guarded_urlopen(*args, **kwargs):
        refuse()

    # curl, which connects outside of Python's sight. Bifrost opens its sockets itself, in one place; any other curl is refused
    real_open_socket, real_add_handle = BifrostCurl.open_socket, curl_cffi.AsyncCurl.add_handle

    def guarded_open_socket(address, port):
        if not is_this_machine(address):
            refuse()
        return real_open_socket(address, port)

    def guarded_add_handle(self, curl):
        if not getattr(curl, "opened_by_bifrost", False):
            refuse()
        return real_add_handle(self, curl)

    monkeypatch.setattr(BifrostCurl, "open_socket", guarded_open_socket)
    monkeypatch.setattr(curl_cffi.AsyncCurl, "add_handle", guarded_add_handle)
    monkeypatch.setattr(curl_cffi.Curl, "perform", lambda self, *args, **kwargs: refuse())
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", guarded_async)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", guarded_sync)
    monkeypatch.setattr(httpcore._backends.auto.AutoBackend, "connect_tcp", guarded_connect)
    monkeypatch.setattr(BifrostConnection, "addresses_of", no_lookup)
    monkeypatch.setattr(urllib.request, "urlopen", guarded_urlopen)
