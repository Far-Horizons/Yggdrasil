# Can this network be used for a run? (Skuld's decision OR10). Asked before a run sends anything, by Huginn and Charon, and by Skuld
# before it starts one. Two hotels and a phone's hotspot showed why: on all three, something on the way answered DNS in
# place of the resolvers that were asked, so a run would have looked normal and been worth nothing.
#
# MADE TO BE EXTENDED: a check is one entry in CHECKS, with a name, the kinds of traffic it matters for, and a function that
# returns what it found wrong. A module that needs another one adds an entry;
# nothing else changes. Checks run side by side, so another one doesn't make a run start later.
from Bifrost.BifrostGate import DNS, HTTP, OWN_CHECK, Gate
from Bifrost.BifrostHTTP import HttpClient
from Bifrost.BifrostPage import Page
from Bifrost.BifrostServices import EMPTY_PAGE
from Heimdall.HeimdallDecision import Rules
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from common.networks import CLOUDFLARE_NETWORKS, GOOGLE_NETWORKS
import asyncio
import dns.asyncquery
import dns.exception
import dns.message
import dns.rcode
import dns.rdatatype
import ipaddress

OFFLINE = "offline"             # nothing gets through
TAMPERED = "tampered"           # something gets through, but not to where it was sent

TIMEOUT = 2.0                   # seconds a question waits for its answer
PAGE_TIMEOUT = 5.0              # and a page
TRIES = 2                       # a single packet can get lost on a bad connection

# Google's name server answers this name with the address that asked it: whoever really did the lookup
WHO_IS_ASKING = "o-o.myaddr.l.google.com"
# an address set aside for documentation (RFC 5737): nothing exists there, so nothing can answer
NOBODY = "192.0.2.1"
# the answer of a resolver that couldn't find out just now (SERVFAIL): something is there, and it says nothing about who
IN_TROUBLE = ["SERVFAIL"]


@dataclass(frozen=True)
class Provider:
    name: str
    resolvers: frozenset[str]           # its public resolvers
    networks: tuple[str, ...]           # where its lookups come from


PROVIDERS = (
    Provider("Cloudflare", frozenset({"1.1.1.1", "1.0.0.1", "2606:4700:4700::1111", "2606:4700:4700::1001"}), tuple(CLOUDFLARE_NETWORKS)),
    Provider("Google", frozenset({"8.8.8.8", "8.8.4.4", "2001:4860:4860::8888", "2001:4860:4860::8844"}), tuple(GOOGLE_NETWORKS)),
)


@dataclass(frozen=True)
class Problem:
    kind: str       # OFFLINE or TAMPERED
    text: str


@dataclass
class Findings:
    """What the checks found. problems: reasons not to use this network; notes: worth knowing, no reason to stop."""
    problems: list[Problem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return not self.problems

    @property
    def kind(self) -> str | None:
        # when several things are wrong, being offline explains the rest
        kinds = {problem.kind for problem in self.problems}
        return OFFLINE if OFFLINE in kinds else TAMPERED if kinds else None


class NetworkUnusable(Exception):
    """This network can't be used; the text says why (exit code NETWORK)."""


async def ask(gate: Gate, server: str, name: str, rtype: str) -> list[str] | None:
    # one question over UDP, as the runs themselves ask: the texts of the answer, [] for a reply without any (whatever its
    # code: something is there), None for silence. The one place here that sends anything
    if gate.stops(name, DNS, OWN_CHECK) is not None:
        return None
    gate.sending(name, OWN_CHECK)
    query = dns.message.make_query(name, rtype)
    try:
        reply = await dns.asyncquery.udp(query, server, timeout=TIMEOUT)
    except (OSError, dns.exception.DNSException):
        return None
    if reply.rcode() == dns.rcode.SERVFAIL:
        return IN_TROUBLE
    return [text.decode(errors="replace") for rrset in reply.answer if rrset.rdtype == dns.rdatatype.TXT for record in rrset for text in record.strings]


async def ask_patiently(gate: Gate, server: str, name: str, rtype: str) -> list[str] | None:
    for _ in range(TRIES):
        answer = await ask(gate, server, name, rtype)
        if answer is not None and answer != IN_TROUBLE:
            return answer
    return None         # silent, or in trouble every time: either way it told nothing


async def fetch(gate: Gate, url: str, resolvers: list[str]) -> Page:
    # the one place here that asks for a page
    async with HttpClient(gate, PAGE_TIMEOUT, resolvers=resolvers, dns_timeout=TIMEOUT) as client:
        return await client.get(url, OWN_CHECK)


# --- the checks: each gets the gate, the resolvers the run is going to use, and adds to findings ---

async def resolvers_are_real(gate: Gate, resolvers: list[str], findings: Findings) -> None:
    # every resolver looks a name up that tells who looked it up: that has to be an address of its own provider. "Some known
    # provider" isn't enough: one hotel passed everything on to Google, so 1.1.1.1 answered with Google's address
    answers = await asyncio.gather(*(ask_patiently(gate, server, WHO_IS_ASKING, "TXT") for server in resolvers))
    if resolvers and all(answer is None for answer in answers):
        findings.problems.append(Problem(OFFLINE, f"no internet: none of the resolvers answers ({', '.join(resolvers)})"))
        return
    for server, answer in zip(resolvers, answers):
        provider = provider_of(server)
        if answer is None:
            findings.notes.append(f"{server} doesn't answer; the other resolvers do")
        elif provider is None:
            findings.notes.append(f"{server} can't be checked: its provider's addresses aren't known here")
        else:
            seen = addresses(answer)
            if not seen:
                findings.problems.append(Problem(TAMPERED, f"{server} answers, but not as {provider.name}'s resolver does: something else may answer in its place"))
            elif not any(inside(address, provider.networks) for address in seen):
                findings.problems.append(Problem(TAMPERED, f"{server} isn't {provider.name}'s resolver on this network: "
                                                           f"its lookups come from {', '.join(seen)}, which isn't {provider.name}'s"))


async def nobody_answers_for_nobody(gate: Gate, resolvers: list[str], findings: Findings) -> None:
    # a question to an address where nothing exists. An answer means something catches every DNS question, whoever it's
    # sent to: the whole resolver pool would be one and the same
    if await ask(gate, NOBODY, WHO_IS_ASKING, "TXT") is not None:
        findings.problems.append(Problem(TAMPERED, f"something answers DNS on {NOBODY}, an address where nothing exists: "
                                                   f"this network answers every DNS question itself, whoever it's meant for"))


async def no_login_page(gate: Gate, resolvers: list[str], findings: Findings) -> None:
    # an empty page has to be empty. A hotel that wants a login first answers for every website, over http at least, and every
    # site of a target would look like that login page
    page = await fetch(gate, EMPTY_PAGE, resolvers)
    if page.refused:
        # its name points into this network: the usual way to a login page
        findings.problems.append(Problem(TAMPERED, f"this network sends web requests to itself ({page.error}): log in to the network first"))
    elif page.status is None:
        findings.notes.append(f"couldn't check for a login page: {page.error}")
    elif page.status != 204 or page.body:
        where = f", which sends us to {page.redirect}" if page.redirect else ""
        findings.problems.append(Problem(TAMPERED, f"something on this network answers web requests itself ({page.status}{where}): log in to the network first"))


@dataclass(frozen=True)
class Check:
    name: str
    kinds: frozenset[str]       # the kinds of traffic it matters for
    run: Callable[[Gate, list[str], Findings], Awaitable[None]]


CHECKS: list[Check] = [
    Check("resolvers are real", frozenset({DNS, HTTP}), resolvers_are_real),
    Check("nobody answers for nobody", frozenset({DNS, HTTP}), nobody_answers_for_nobody),
    Check("no login page", frozenset({HTTP}), no_login_page),
]


async def check_network(kinds: set[str], resolvers: list[str], gate: Gate | None = None) -> Findings:
    # every check that matters for these kinds of traffic, side by side. gate: the run's; without one (Skuld, before it starts
    # a run) one that only lets these checks through
    gate = gate if gate is not None else Gate(Rules(scope=[]))
    findings = Findings()
    await asyncio.gather(*(check.run(gate, resolvers, findings) for check in CHECKS if check.kinds & kinds))
    return findings


async def require_network(kinds: set[str], resolvers: list[str], display, gate: Gate) -> None:
    # for a module, at the start of a run: raises when this network can't be used, before anything is sent to a target
    findings = await check_network(kinds, resolvers, gate)
    for note in findings.notes:
        display.info(f"network check: {note}")
    if not findings.usable:
        reasons = "; ".join(problem.text for problem in findings.problems)
        raise NetworkUnusable(f"this network can't be used: {reasons}. Nothing was sent to the target. "
                              f"(--no-network-check skips this check)")


# --- helpers ---

def provider_of(server: str) -> Provider | None:
    address = str(ipaddress.ip_address(server))
    return next((provider for provider in PROVIDERS if address in provider.resolvers), None)


def addresses(texts: list[str]) -> list[str]:
    # the IP addresses among an answer's texts (Google adds others, like "edns0-client-subnet ...")
    found = []
    for text in texts:
        try:
            found.append(str(ipaddress.ip_address(text)))
        except ValueError:
            pass
    return found


def inside(address: str, networks: tuple[str, ...]) -> bool:
    ip = ipaddress.ip_address(address)
    return any(ip in network for network in map(ipaddress.ip_network, networks) if network.version == ip.version)
