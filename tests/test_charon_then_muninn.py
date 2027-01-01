# Muninn uses the answers Charon got a few minutes before (Gna's decisions RQ4 and RQ10). What it writes down has to be what it would have got by
# asking itself, and that hangs on how both ask: the same headers, as much of a page, the same way with a wrong certificate. So here they ask for
# real, over connections to a server on this machine, each with its own code. They don't know each other: only this test knows both.
import asyncio
import dataclasses
import datetime
import ssl
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from Bifrost import BifrostConnection
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostHTTP import HttpClient
from Charon.CharonConfig import CharonConfig
from Charon.CharonHTTP import HttpChecker
from Fulla.FullaCollection import Collection
from Fulla.FullaList import CopyList
from Gna.Gna import Gna
from Heimdall.HeimdallDecision import Rules
from Muninn import MuninnCertificate
from Muninn.MuninnAsking import Asker
from Muninn.MuninnConfig import MuninnConfig
from Muninn.MuninnResults import Host

NAME, SCOPE = "shop.example.com", ["*.example.com"]


@pytest.fixture(autouse=True)
def every_name_is_this_machine(monkeypatch):
    real = BifrostConnection.is_public

    async def here(host, port):
        return ["127.0.0.1"]
    monkeypatch.setattr(BifrostConnection, "is_public", lambda address: address == "127.0.0.1" or real(address))
    monkeypatch.setattr(BifrostConnection, "addresses_of", here)


@pytest.fixture(scope="module")
def somebody_elses(tmp_path_factory):
    # a server with a certificate for another name, by nobody we trust: what an unclaimed name gives
    key, name, now = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "intranet.example.com")]), datetime.datetime.now()
    made = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1).not_valid_before(now - datetime.timedelta(days=2)).not_valid_after(now + datetime.timedelta(days=9))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("intranet.example.com")]), critical=False).sign(key, hashes.SHA256()))
    path, pem = tmp_path_factory.mktemp("certificate") / "both.pem", serialization.Encoding.PEM
    path.write_bytes(made.public_bytes(pem) + key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(path)
    return context


def both(tmp_path, tls, answer, *, charon_first=True, headers=(), charon=None, **muninn):
    """What Muninn makes of the site, how many requests Charon sent, how many Muninn, and how many of its answers came from a copy."""
    requests, scheme = [], "https" if tls else "http"

    async def handle(reader, writer):
        try:
            while True:
                begin = await reader.readexactly(1)
                if begin == b"\x16":        # somebody who tries https on a port that only speaks http
                    break
                requests.append((begin + await reader.readuntil(b"\r\n\r\n")).decode())
                writer.write(answer)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            pass
        writer.close()

    async def go():
        server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=tls)
        port, found, copies = server.sockets[0].getsockname()[1], [], Collection(tmp_path / ("with" if charon_first else "without"))

        def gna(module, config):
            gate = Gate(Rules(scope=SCOPE, headers=list(headers)))
            return Gna(HttpClient(gate, 5, 10, as_browser=config.as_browser), copies, CopyList(None), module, None)
        if charon_first:
            config = CharonConfig(scope=SCOPE, **(charon or {}))
            one = HttpChecker(gna("Charon", config), config, [])
            async with one.client:
                result = await one.request(NAME, f"{scheme}://{NAME}:{port}/")
            assert result.status is not None and (result.tls_error is not None) is (tls is not None)
        before = len(requests)
        config = MuninnConfig(scope=SCOPE, ports=[port], **muninn)
        hers = gna("Muninn", config)

        async def on_site(site, first, last):
            site.certificate = MuninnCertificate.read(first.certificate) if first.certificate is not None else None
            found.append((site, last.body, last.cut))
        async with hers.client:
            asker = Asker(hers, config, [Host(NAME, ("127.0.0.1",))], on_site)
            await asker.ask_all()
        server.close()
        copies.close()
        [(site, body, cut)] = found
        plain = lambda text: text.replace(str(port), "PORT") if isinstance(text, str) else text
        return {name: plain(value) for name, value in dataclasses.asdict(site).items() if name != "fetched_at"}, body, cut, before, len(requests) - before, hers.reused
    return asyncio.run(go())


def page(body=b"<title>Home</title>", more=b""):
    return b"HTTP/1.1 200 OK\r\nServer: nginx\r\nSet-Cookie: a=1\r\nSet-Cookie: b=2\r\nContent-Type: text/html\r\n" + more + b"Content-Length: %d\r\n\r\n" % len(body) + body


@pytest.mark.parametrize("as_browser", [True, False])
@pytest.mark.parametrize("answer", [page(), page(more=b"Vary: User-Agent, Accept, Sec-Fetch-Site, Cookie, Accept-Encoding\r\n"), page(b"x" * 300_000), page(b"x" * 700_000), page(b"")], ids=["plain", "vary", "long", "cut", "empty"])
def test_behind_a_wrong_certificate_it_is_the_same_site_without_asking(tmp_path, somebody_elses, answer, as_browser):
    site, body, cut, charons, hers, _ = both(tmp_path, somebody_elses, answer, charon={"as_browser": as_browser}, as_browser=as_browser)
    alone, its_body, its_cut, _, asked, _ = both(tmp_path, somebody_elses, answer, charon_first=False, as_browser=as_browser)
    assert (site, body, cut) == (alone, its_body, its_cut) and (hers, asked) == (0, 1) and charons == 1
    assert site["tls_error"] is not None and site["tls_version"] is not None and "intranet.example.com" in site["certificate"]["names"] and site["cookies"] == ["a=1", "b=2"]


@pytest.mark.parametrize("headers", [(), ("User-Agent: research",), ("X-Bug-Bounty: me",)])
def test_without_a_certificate_and_with_the_programs_headers_too(tmp_path, headers):
    site, body, *_, reused = both(tmp_path, None, page(), headers=headers)
    alone, its_body, *_, without = both(tmp_path, None, page(), headers=headers, charon_first=False)
    # not by the number of requests: https on this port gives nothing, so Muninn looks once whether the target still answers
    assert (site, body) == (alone, its_body) and (reused, without) == (1, 0)


@pytest.mark.parametrize("answer, charon, muninn", [
    (b"HTTP/1.1 403 Forbidden\r\nContent-Length: 2\r\n\r\nno", {}, {}), (b"HTTP/1.1 503 Busy\r\nContent-Length: 2\r\n\r\nno", {}, {}),       # a refusal says nothing about later
    (page(more=b"Vary: *\r\n"), {}, {}), (page(), {"as_browser": False}, {}), (page(), {"headers": ["X-A: 1"]}, {"copy_minutes": 0}),
    (page(b"x" * 90_000), {"max_body": 70_000}, {})])       # Charon read less than Muninn wants
def test_what_isnt_the_same_or_not_for_later_is_asked_for(tmp_path, answer, charon, muninn):
    site, body, _, _, hers, reused = both(tmp_path, None, answer, charon=charon, **muninn)
    alone, its_body, _, _, asked, _ = both(tmp_path, None, answer, charon_first=False, **muninn)
    assert (hers, asked, reused) == (1, 1, 0) and (site, body) == (alone, its_body)
