# Who has the real list of a domain's names: which zone a name is in, which nameservers have that zone, and whether Huginn asks those
# directly (decisions NG2 and NG3). It only finds out; asking about the names themselves is HuginnLookup's, and how fast is HuginnGroups'.
#
# A zone is found in two ways. For every domain of the scope: "who are your nameservers?", asked of the trusted resolvers. And a part of a
# zone that was handed to other nameservers shows itself while the names are asked: the nameserver above it answers with a referral.
# Asked directly are nameservers that aren't at a large DNS company (dns_companies), have a public address, and answer for the zone
# themselves (AA). In every other case the zone stays with the resolvers, and `why` says why.
from Huginn.HuginnEngine import EngineResult, Outcome
from collections.abc import Awaitable, Callable, Iterable
from common.domains import registrable_domain
from common.scope import at_or_below
from dataclasses import dataclass
import dns.rdatatype
import asyncio

NS, SOA, A = dns.rdatatype.NS, dns.rdatatype.SOA, dns.rdatatype.A


@dataclass(frozen=True)
class Zone:
    name: str
    nameservers: tuple[str, ...]        # their names
    addresses: tuple[str, ...] = ()     # of the ones that are asked directly. None: through the resolvers
    why: str = ""                       # why not directly


class Once:
    """Work that many wait for at the same time, done once: who comes later gets the same result."""

    def __init__(self):
        self.tasks: dict[object, asyncio.Task] = {}

    async def do(self, key, work: Callable[[], Awaitable], keep: Callable[[object], bool] = lambda result: True):
        # keep: whether this result is for the next one too. What went wrong never is
        if (task := self.tasks.get(key)) is None:
            task = self.tasks[key] = asyncio.ensure_future(work())

            def done(task: asyncio.Task) -> None:
                if task.cancelled() or task.exception() is not None or not keep(task.result()):
                    self.tasks.pop(key, None)
            task.add_done_callback(done)
        return await asyncio.shield(task)       # one that is stopped while it waits doesn't take the others along

    async def stop(self) -> None:
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def at_a_company(nameserver: str, companies: Iterable[str]) -> str | None:
    """The large DNS company a nameserver is at, or None. companies: domains ("cloudflare.com"); one that ends in "*" stands for every
    domain that starts so ("awsdns-*": awsdns-01.org and hundreds more)."""
    labels = nameserver.lower().rstrip(".").split(".")
    domains = [".".join(labels[at:]) for at in range(len(labels))]
    for company in companies:
        if company.endswith("*") and any(domain.startswith(company[:-1]) for domain in domains) or company in domains:
            return company
    return None


class Zones:
    """ask(name, rtype, because_of, server): one question. server None: to the trusted resolvers, otherwise directly to that address.
    because_of: the name in scope that it is about, for the gate: a nameserver's own name is somebody else's."""

    def __init__(self, ask: Callable[..., Awaitable[EngineResult]], companies: Iterable[str], public: Callable[[str], bool]):
        self.ask, self.companies, self.public = ask, list(companies), public
        self.zones: dict[str, Zone] = {}
        self.once = Once()

    def zone_of(self, name: str) -> Zone | None:
        # the zone closest to the name: a part that was handed to others goes before the zone it was in
        while name:
            if (zone := self.zones.get(name)) is not None:
                return zone
            name = name.partition(".")[2]
        return None

    async def find(self, domain: str, because_of: str) -> Zone | None:
        """The zone a domain of the scope is in. None: nobody could say, so it stays with the resolvers."""
        # a name in the middle of a zone has no nameservers of its own; then the one above it is asked. Also when nobody answers: if the name
        # is in a part that others have after all, the nameserver above it says so. Never above the registered domain: co.uk has nameservers
        # too, and those are the registry's
        at, top = domain, registrable_domain(domain)
        while top is not None and at_or_below(at, [top]):
            if at in self.zones:
                return self.zones[at]
            nameservers = self._values(await self.ask(at, NS, because_of), at, NS)
            if nameservers:
                return await self.add(at, nameservers, because_of)
            at = at.partition(".")[2]
        return None

    async def add(self, name: str, nameservers: Iterable[str], because_of: str) -> Zone:
        """A zone whose nameservers are known: from find, or from a referral. Many names below a new part are asked at once, and each gets
        that referral; only the first one looks into it."""
        await self.once.do(name, lambda: self._look_into(name, nameservers, because_of))
        return self.zones[name]

    async def _look_into(self, name: str, nameservers: Iterable[str], because_of: str) -> None:
        nameservers = tuple(sorted(each.lower().rstrip(".") for each in nameservers))
        companies = [company for each in nameservers if (company := at_a_company(each, self.companies)) is not None]
        if companies:
            self.zones[name] = Zone(name, nameservers, why=f"at {companies[0].rstrip('-.*')}")
        else:
            self.zones[name] = await self._try_directly(name, nameservers, because_of)

    async def _try_directly(self, name: str, nameservers: tuple[str, ...], because_of: str) -> Zone:
        answers = await asyncio.gather(*[self.ask(nameserver, A, because_of) for nameserver in nameservers])
        found = {address: nameserver for nameserver, answer in zip(nameservers, answers) for address in self._values(answer, nameserver, A)}
        public = [address for address in found if self.public(address)]
        # a home network can answer DNS in everybody's place, and a list of nameservers can be old: only one that says "I am the one who
        # knows" takes part
        answers = await asyncio.gather(*[self.ask(name, SOA, because_of, server=address) for address in public])
        addresses = tuple(address for address, answer in zip(public, answers) if answer.outcome == Outcome.NOERROR)
        if addresses:
            return Zone(name, nameservers, addresses)
        if public:
            why = "its nameservers don't answer when they are asked directly"
        elif found:
            why = "its nameserver {1} is at an address that isn't on the internet ({0})".format(*next(iter(found.items())))
        else:
            why = "the addresses of its nameservers weren't found"
        return Zone(name, nameservers, why=why)

    @staticmethod
    def _values(result: EngineResult, name: str, rtype: int) -> list[str]:
        # the records of this type; a CNAME on the way is followed by the resolver, and its end counts
        if result.message is None:
            return []
        return [rdata.to_text() for rrset in result.message.answer if rrset.rdtype == rtype and (rtype != NS or rrset.name.to_text().lower().rstrip(".") == name)
                for rdata in rrset]
