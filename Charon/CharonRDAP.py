# RDAP (decision N1): asking a domain's registry whether a domain DNS calls unregistered really is. RDAP is the registries'
# own lookup service (the successor of WHOIS), over HTTPS with JSON answers. Which registry serves which top-level domain
# comes from IANA's bootstrap file, downloaded when a run needs it (decision H4). These are requests to registries,
# never to the target. Bifrost's HTTP client sends them, and knows a registry by IANA's file.
from Bifrost.BifrostGate import SERVICE, Gate
from Bifrost.BifrostHTTP import HttpClient
from Charon.CharonResults import FAILED, RDAP_FOUND, RDAP_NO_SERVER, RDAP_NOT_FOUND, UNREGISTERED, Finding
import asyncio

MOST_REDIRECTS = 20     # registries may send us on to their current address, unlike the names the HTTP checks ask


def rdap_base(bootstrap: dict, domain: str) -> str | None:
    # the RDAP service for a domain: the bootstrap entry with the longest matching suffix ("example.co.uk" -> the "uk"
    # registry), https preferred. None when no registry lists one
    best, best_length = None, 0
    for suffixes, urls in bootstrap.get("services", []):
        for suffix in suffixes:
            suffix = suffix.lower()
            if (domain == suffix or domain.endswith("." + suffix)) and len(suffix) > best_length and urls:
                best = next((url for url in urls if url.startswith("https://")), urls[0])
                best_length = len(suffix)
    return best


class RdapChecker:
    """Fills in dns.rdap for every finding whose domain DNS calls unregistered. stand_in replaces the network in tests."""

    def __init__(self, gate: Gate, timeout: float, resolvers: list[str] | None = None, dns_timeout: float = 2.0, stand_in=None):
        self.client = HttpClient(gate, timeout, resolvers=resolvers, dns_timeout=dns_timeout, stand_in=stand_in)

    @property
    def requests(self) -> int:
        return self.client.requests     # sent so far, for the summary

    async def ask(self, base: str, domain: str) -> str:
        # 404: the registry doesn't know the domain; 200: it does; anything else: no answer
        page = await self.client.get(f"{base.rstrip('/')}/domain/{domain}", reason=SERVICE, redirects=MOST_REDIRECTS, headers={"Accept": "application/rdap+json"})
        return {404: RDAP_NOT_FOUND, 200: RDAP_FOUND}.get(page.status, FAILED)

    @staticmethod
    def domains(findings: list[Finding]) -> list[str]:
        # the domains to ask about: DNS calls them unregistered. Each once, even when several targets share one
        return sorted({f.dns.domain for f in findings if f.dns is not None and f.dns.domain_status == UNREGISTERED})

    async def check_all(self, findings: list[Finding], on_done=None) -> None:
        # on_done(domain, answer), when given, is called as each domain is answered
        checks = [f.dns for f in findings if f.dns is not None and f.dns.domain_status == UNREGISTERED]
        if not checks:
            return      # nothing to confirm: not even the bootstrap file is asked for
        async with self.client:
            bootstrap = await self.client.registries()
            answers = {}
            for domain in self.domains(findings):
                base = rdap_base(bootstrap, domain) if bootstrap is not None else None
                if bootstrap is None:
                    answers[domain] = FAILED
                elif base is None:
                    answers[domain] = RDAP_NO_SERVER
                else:
                    answers[domain] = await self.ask(base, domain)
                for check in checks:        # as each answer comes in, so a stopped run keeps the ones it has
                    if check.domain == domain:
                        check.rdap = answers[domain]
                if on_done is not None:
                    on_done(domain, answers[domain])

    def run(self, findings: list[Finding], on_done=None) -> None:
        asyncio.run(self.check_all(findings, on_done))
