# What Yggdrasil may contact that has nothing to do with a target (decision BF2): a few services, and the names its own
# checks ask about. A request with one of these reasons goes nowhere else, so a reason alone never opens the gate.
from common.domains import parse_domain
from common.scope import covers, in_scope

# Adding a service is adding it here: its host, and what it's for. "*.x" is every host below x
SERVICES = {
    "data.iana.org": "IANA's list of the domain registries (Charon's RDAP lookups)",
    "public-dns.info": "the list of public DNS resolvers (Huginn)",
    "raw.githubusercontent.com": "lists kept on GitHub: Charon's community provider list, Trickest's resolvers",
    "api.github.com": "which version of such a list it is",
    # which names they know under a domain (Vor's decision CO2)
    "api.certspotter.com": "Cert Spotter: certificate logs",
    "api.hexawatch.eu": "Hexawatch: certificate logs",
    "ip.thc.org": "THC: names seen in DNS",
    "dns.projectdiscovery.io": "Chaos: ProjectDiscovery's names seen in DNS",
    "www.virustotal.com": "VirusTotal: names seen in DNS",
    "otx.alienvault.com": "OTX: names seen in DNS",
    "huggingface.co": "the model that compares pictures (Eidolon's decision SH24)",
    "*.cdn.hf.co": "where Hugging Face sends us on to for the file itself: which server differs per place",
}

# The names Yggdrasil's own checks ask DNS about, written like a scope
OWN_CHECKS = [
    "o-o.myaddr.l.google.com",      # the network check: answers with the address that asked
    "one.one.one.one",              # Huginn's canaries: a name whose addresses are known
    "*.example.com",                # and one that can't exist
]


# And the one web page they ask for: it has nothing in it, on purpose, so anything that comes back instead was made on the way
# (a hotel's login page). Over http, since https can't be answered by somebody else
EMPTY_PAGE = "http://connectivitycheck.gstatic.com/generate_204"
OWN_CHECK_HOSTS = frozenset({"connectivitycheck.gstatic.com"})


class Services:
    """The listed services, and the registries IANA lists. Those are a few hundred and change, so they aren't written down
    here: the HTTP client adds the ones in IANA's own file, right after downloading it (BifrostHTTP.registries)."""

    def __init__(self):
        self.registries: set[str] = set()

    def why_not(self, host: str, https: bool = True) -> str | None:
        host = host.lower().rstrip(".")
        if host in self.registries:
            return None         # some registries only have http://
        if not any(covers(entry, host) for entry in SERVICES):
            return f"{host} isn't one of the listed services (BifrostServices)"
        # lists that decide what a run does: nobody on the way may change them
        return None if https else f"{host} is only asked over https"

    def moved_registry(self, old: str, new: str) -> bool:
        # a registry that sends us on to another address of its own ("rdap.example.net" -> "rdap2.example.net") is still that
        # registry. Anywhere else isn't
        if old not in self.registries:
            return False
        before, after = parse_domain(old.lower()), parse_domain(new.lower().rstrip("."))
        return before is not None and after is not None and before.apex == after.apex


def why_not_own_request(host: str) -> str | None:
    return None if host.lower().rstrip(".") in OWN_CHECK_HOSTS else f"{host} isn't a host Yggdrasil's own checks ask for a page (BifrostServices)"


def why_not_own_check(name: str) -> str | None:
    return None if in_scope(name.lower(), OWN_CHECKS) else f"{name} isn't a name Yggdrasil's own checks ask about (BifrostServices)"
