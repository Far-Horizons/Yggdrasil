# Simple DNS lookups: one question to one resolver, for modules that ask a few (Charon). Huginn, which asks hundreds of thousands,
# has an engine of its own that asks the gate itself (decision BF1).
from Bifrost.BifrostGate import IN_SCOPE, OWN_CHECK, Gate, Reason
from Heimdall.HeimdallTarget import DNS
import asyncio
import dns.asyncresolver
import dns.exception
import dns.resolver

# what a lookup can say about a name
EXISTS = "exists"       # an answer, or "no records of this type": the name is there
NXDOMAIN = "nxdomain"   # it doesn't exist
FAILED = "failed"       # no answer to go by: a timeout, SERVFAIL, REFUSED, no network
NOT_SENT = "not sent"   # the gate didn't let it leave


def asking(resolver_ip: str, timeout: float, port: int = 53) -> dns.asyncresolver.Resolver:
    # dnspython, set to ask this one resolver. port: only tests change it, to reach a stub on this machine
    resolver = dns.asyncresolver.Resolver(configure=False)
    resolver.nameservers = [resolver_ip]
    resolver.port = port
    resolver.lifetime = timeout
    return resolver


async def lookup(gate: Gate, name: str, rtype: str, resolver_ip: str, timeout: float, reason: Reason = IN_SCOPE, port: int = 53) -> str:
    if gate.stops(name, DNS, reason) is not None:
        return NOT_SENT
    await gate.turn(DNS, reason)
    try:
        await asking(resolver_ip, timeout, port).resolve(name, rtype)
        return EXISTS
    except dns.resolver.NXDOMAIN:
        return NXDOMAIN
    except dns.resolver.NoAnswer:
        return EXISTS
    except (dns.exception.DNSException, OSError):
        return FAILED    # only DNS and network errors: anything else (like the test guard) is let through


async def addresses(gate: Gate, name: str, resolvers: list[str], timeout: float, reason: Reason = IN_SCOPE, port: int = 53) -> list[str]:
    """Every address of a name, IPv4 first, for the HTTP client: from the first resolver that gives an answer. An OSError says why
    there is none. The gate allowed the request this is part of; the two questions wait for the DNS limit and are counted."""
    async def ask(resolver_ip: str, rtype: str) -> list[str] | None:
        await gate.turn(DNS, reason)
        gate.record.lookup(name, str(reason), reason == OWN_CHECK)
        try:
            return [record.address for record in await asking(resolver_ip, timeout, port).resolve(name, rtype)]
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            return []           # an answer: there are none
        except (dns.exception.DNSException, OSError):
            return None
    for resolver_ip in resolvers:
        answers = await asyncio.gather(ask(resolver_ip, "A"), ask(resolver_ip, "AAAA"))
        found = [address for answer in answers if answer is not None for address in answer]
        if found:
            return found
        if None not in answers:
            raise OSError(f"{name} has no address, says {resolver_ip}")
    raise OSError(f"no resolver could say what the address of {name} is ({', '.join(resolvers)})")
