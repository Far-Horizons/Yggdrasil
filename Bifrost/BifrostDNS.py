# Simple DNS lookups: one question to one resolver, for modules that ask a few (Charon). Huginn, which asks hundreds of thousands,
# has an engine of its own that asks the gate itself (decision BF1).
from Bifrost.BifrostGate import IN_SCOPE, Gate, Reason
from Heimdall.HeimdallTarget import DNS
import asyncio
import dns.asyncresolver
import dns.exception
import dns.message
import dns.rdatatype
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
    resolver.lifetime = resolver.timeout = timeout      # both: with only the first, it asks again by itself after 2 seconds, uncounted
    return resolver


async def chain(gate: Gate, name: str, rtype: str, resolver_ip: str, timeout: float, reason: Reason = IN_SCOPE, port: int = 53) -> tuple[str, list[str]]:
    """What a resolver says about a name, and the names the CNAMEs lead through from it, in order. What it says is about the last of them."""
    if gate.stops(name, DNS, reason) is not None:
        return NOT_SENT, []
    await gate.turn(DNS, reason)
    gate.sending(name, reason)
    try:
        answer = await asking(resolver_ip, timeout, port).resolve(name, rtype)
        return EXISTS, hops_in(answer.response, name)
    except dns.resolver.NXDOMAIN as error:
        return NXDOMAIN, [hop for response in error.responses().values() for hop in hops_in(response, name)]
    except dns.resolver.NoAnswer as error:
        return EXISTS, hops_in(error.kwargs["response"], name)
    except (dns.exception.DNSException, OSError):
        return FAILED, []    # only DNS and network errors: anything else (like the test guard) is let through


def hops_in(response: dns.message.Message, name: str) -> list[str]:
    onward = {rrset.name.to_text().rstrip(".").lower(): rrset[0].target.to_text().rstrip(".").lower() for rrset in response.answer if rrset.rdtype == dns.rdatatype.CNAME}
    hops, at = [], name.lower()
    while at in onward and onward[at] not in (name.lower(), *hops):     # a loop of CNAMEs can't make this run for ever
        at = onward[at]
        hops.append(at)
    return hops


async def addresses(gate: Gate, name: str, resolvers: list[str], timeout: float, reason: Reason = IN_SCOPE, port: int = 53) -> list[str]:
    """Every address of a name, IPv4 first, for the HTTP client. Each of the two questions goes to the next resolver when one gives no answer: a
    lost packet for IPv4 would otherwise leave only IPv6 addresses, which not every network can reach. An OSError says why
    there is none. The gate allowed the request this is part of; the two questions wait for the DNS limit and are counted."""
    async def ask(resolver_ip: str, rtype: str) -> list[str] | None:
        await gate.turn(DNS, reason)
        gate.sending(name, reason)
        try:
            return [record.address for record in await asking(resolver_ip, timeout, port).resolve(name, rtype)]
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            return []           # an answer: there are none
        except (dns.exception.DNSException, OSError):
            return None
    answers: dict[str, list[str] | None] = {"A": None, "AAAA": None}
    for resolver_ip in resolvers:
        missing = [rtype for rtype, answer in answers.items() if answer is None]
        if not missing:
            break
        answers |= zip(missing, await asyncio.gather(*(ask(resolver_ip, rtype) for rtype in missing)))
    found = [address for answer in answers.values() if answer is not None for address in answer]
    if found:
        return found
    if None not in answers.values():
        raise OSError(f"{name} has no address")
    raise OSError(f"no resolver could say what the address of {name} is ({', '.join(resolvers)})")
