# Connecting: the only place where an HTTP connection is opened (BifrostHTTP). Only to an address on the public internet (decision
# BF3), checked on the very connection that is made. And what a connection says about the server: its address and its certificate.
from Bifrost.BifrostAddresses import is_public
import asyncio
import socket
import ssl
import httpx

MAX_ERROR = 200             # the most of an error's text that is kept
HEAD_START = 0.25           # seconds one address gets before the next one is tried next to it (RFC 8305)


class NotPublic(Exception):
    """A name that only points at addresses that aren't on the public internet."""


async def addresses_of(host: str, port: int) -> list[str]:
    # every address of a name, from this machine's own DNS server: for a client without resolvers of its own (tests put a stand-in here)
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(address[0] for *_, address in found))


async def first_connection(addresses: list[str], connect):
    # a name often has several addresses, and one that doesn't work shouldn't cost the whole timeout: each next one is
    # tried when the one before fails, or takes longer than HEAD_START. The first connection that's made is used
    waiting, trying, first_error = list(addresses), set(), None
    try:
        while waiting or trying:
            if waiting:
                trying.add(asyncio.create_task(connect(waiting.pop(0))))
            done, trying = await asyncio.wait(trying, timeout=HEAD_START if waiting else None, return_when=asyncio.FIRST_COMPLETED)
            made = [task.result() for task in done if task.exception() is None]
            if made:
                for extra in made[1:]:
                    await extra.aclose()
                return made[0]
            first_error = first_error or next((task.exception() for task in done), None)
        raise first_error
    finally:
        for task in trying:
            task.cancel()
        for late in await asyncio.gather(*trying, return_exceptions=True):
            if not isinstance(late, BaseException):
                await late.aclose()     # made a connection just as another one won


class PublicOnly:
    """Goes around httpx's own way of opening connections (its "network backend"). The address is checked here, on the very
    connection that is made, so a name that answers differently a moment later can't get around it.
    look_up(host, port) gives a name's addresses (HttpClient)."""

    def __init__(self, inner, look_up):
        self.inner, self.look_up = inner, look_up

    async def connect_tcp(self, host: str, port: int, timeout: float | None = None, local_address: str | None = None, socket_options=None):
        if port > 65535:        # a server can redirect to any number; further down that would be a crash
            raise httpx.ConnectError(f"{port} isn't a port")
        try:
            # not held to the connection's timeout: it may first have to wait for a program's DNS limit, and has a limit of its own
            found = await self.look_up(host, port)
            public = [address for address in found if is_public(address)]
            if not public:
                raise NotPublic(f"{host} points at an address that isn't on the internet ({', '.join(found)})")
            return await first_connection(public, lambda address: self.inner.connect_tcp(
                address, port, timeout=timeout, local_address=local_address, socket_options=socket_options))
        except TimeoutError as error:
            raise httpx.ConnectTimeout(f"no connection to {host}") from error
        except OSError as error:        # the name has no address, for one
            raise httpx.ConnectError(str(error)) from error

    async def sleep(self, seconds: float) -> None:
        await self.inner.sleep(seconds)


def transport(verify: bool, look_up, connections: int) -> httpx.AsyncHTTPTransport:
    # httpx has no setting for its network backend. If a new version keeps it elsewhere this stops with an
    # AttributeError, instead of sending unchecked
    # without limits of its own httpx never opens more than 100 connections, and the rest would time out waiting for one
    made = httpx.AsyncHTTPTransport(verify=verify, trust_env=False, limits=httpx.Limits(max_connections=connections, max_keepalive_connections=connections))
    made._pool._network_backend = PublicOnly(made._pool._network_backend, look_up)
    return made


def certificate_problem(error: BaseException) -> str | None:
    # why the certificate was refused, if that's what went wrong; None for any other connection problem.
    # httpx wraps the ssl error, so the chain of causes is followed
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLCertVerificationError):
            return (getattr(current, "verify_message", None) or str(current))[:MAX_ERROR]
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return None


def server_address(response: httpx.Response) -> str | None:
    # None when there was no connection (a stand-in in the tests)
    stream = response.extensions.get("network_stream")
    address = stream.get_extra_info("server_addr") if stream is not None else None
    return address[0] if address else None


def tls_of(response: httpx.Response) -> dict:
    # the certificate and the TLS version of the connection an answer came over; nothing for http, or a stand-in in the tests
    stream = response.extensions.get("network_stream")
    connection = stream.get_extra_info("ssl_object") if stream is not None else None
    return {"certificate": connection.getpeercert(binary_form=True), "tls_version": connection.version()} if connection is not None else {}
