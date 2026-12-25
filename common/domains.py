# Domain names: what a valid name looks like, and splitting a name into its labels, its registrable domain and suffix.
# Used by every module that handles names (Proteus, Huginn).
import functools
import re
from common.scope import STAR, at_or_below, scope_apex, is_excluded
from dataclasses import dataclass
import tldextract

LABEL = r'[a-z0-9]([a-z0-9-]*[a-z0-9])?'
LABEL_RE = re.compile(LABEL)
DOMAIN_RE = re.compile(rf'{LABEL}(\.{LABEL})*')

PUNYCODE_PREFIX = "xn--"

DOMAIN_CHAR_LIMIT = 253
LABEL_CHAR_LIMIT = 63

def is_valid_domain(domain: str) -> bool:
    if len(domain) > DOMAIN_CHAR_LIMIT:
        return False
    for label in domain.split("."):
        if len(label) > LABEL_CHAR_LIMIT:
            return False
    return DOMAIN_RE.fullmatch(domain) is not None

def clean_name(raw: str) -> tuple[str, bool] | None:
    """A name as a certificate or an outside source writes it: the name, and whether it was a wildcard ("*.dev.example.com" is about
    what is below dev.example.com). None when it isn't a name a host can have. For Vor and Muninn."""
    name = raw.strip().lower().rstrip(".")
    wildcard = name.startswith(STAR)
    while name.startswith(STAR):
        name = name.removeprefix(STAR)
    return (name, wildcard) if is_valid_domain(name) else None

@dataclass(frozen=True)
class Domain:
    labels: tuple[str, ...] 
    domain: str
    suffix: str

    @property
    def fqdn(self) -> str:
        return ".".join(self.labels + (self.domain, self.suffix))

    @property
    def apex(self) -> str:
        return ".".join((self.domain, self.suffix))

_extract = tldextract.TLDExtract(suffix_list_urls=())

def parse_domain(domain: str, scope: list[str] | None = None, exclude: list[str] | None = None) -> Domain | None:
    if is_excluded(domain, exclude):
        return None
    if scope is None:
        # no scope: the apex is the registrable domain from the public suffix list
        ext = _extract(domain)
        if not ext.suffix or not ext.domain:
            return None
        if ext.subdomain:
            labels = tuple(ext.subdomain.split("."))
        else:
            labels = tuple()
        return Domain(labels=labels, domain=ext.domain, suffix=ext.suffix)

    # with a scope, the scope entry's domain is the apex, so nothing above it is ever permuted or probed. For
    # "*.example.com" that is example.com, which may not be in scope itself; for an exact host it is the name itself (no labels).
    # Its first label goes in domain and the rest in suffix, so apex and fqdn work as usual;
    # suffix is then not always a public suffix (scope teapot491.messwithdns.com: suffix messwithdns.com)
    apex = scope_apex(domain, scope)
    if apex is None:
        return None
    if domain == apex:
        labels = tuple()
    else:
        labels = tuple(domain[:-len("." + apex)].split("."))
    first_label, _, rest = apex.partition(".")
    return Domain(labels=labels, domain=first_label, suffix=rest)

@functools.lru_cache(maxsize=100_000)       # comparing runs asks about the same names thousands of times
def registrable_domain(name: str) -> str | None:
    # "x.oldcdn-company.co.uk" -> "oldcdn-company.co.uk", from the public suffix list; None for a bare suffix or an odd name
    parsed = parse_domain(name)
    return parsed.apex if parsed is not None else None

@functools.lru_cache(maxsize=100_000)
def holder(name: str) -> tuple[str | None, bool]:
    # who holds a name: the part one customer or owner gets, and whether that is at a shared provider. "x.acme.azurewebsites.net" ->
    # ("acme.azurewebsites.net", True): the public suffix list also has the domains below which anybody can get a name
    found = _extract(name, include_psl_private_domains=True)
    return (f"{found.domain}.{found.suffix}" if found.domain and found.suffix else None), found.is_private

def is_own_name(host: str, name: str, scope: list[str]) -> bool:
    # whether host belongs to whoever has name, a target's: under the same registrable domain, or below any domain of the
    # scope (Charon's decision N2). About who owns it, not about scope: what is excluded is still the target's. A host at a
    # shared provider is only as much the target's as its account there, also when the scope lists it: once that is gone,
    # anybody can take the name (the logic review's decision RV4)
    mine, (its, shared) = holder(name)[0], holder(host)
    return (mine is not None and mine == its) or (not shared and at_or_below(host, scope))

def follow(name, onward) -> list:
    """The names a chain of CNAMEs leads through from name on, in order; empty when it has none. onward: name -> what it is an alias
    of. A chain that comes back to where it was ends there: a mistake in somebody's DNS can't make this run forever."""
    hops, seen, at = [], {name}, name
    while at in onward and onward[at] not in seen:
        at = onward[at]
        seen.add(at)
        hops.append(at)
    return hops


def parse_domain_set(domains: set[str], scope: list[str] | None = None, exclude: list[str] | None = None) -> set[Domain]:
    parsed_domains = set()
    for domain in domains:
        pd = parse_domain(domain, scope=scope, exclude=exclude)
        if pd is not None:
            parsed_domains.add(pd)
    return parsed_domains
