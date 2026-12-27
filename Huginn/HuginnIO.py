# All of Huginn's file access: reading name lists, and writing a run's result as JSON.
# The JSON writer takes the path as an argument, so Proteus (with its own resolved_path) and Huginn on its own both use it.
from common.files import write_json
from Huginn.HuginnResults import ResolverResult, ResolvedDomain, DanglingDomain
from datetime import datetime, timezone
import dns.rdatatype
import pathlib

# What resolved.json says about itself (the project plan's decision S5): which kind of file it is, and which version of that format. The
# version goes up only when a reader could misread the file otherwise: a field removed or renamed, or its meaning changed.
# Adding a field doesn't (readers ignore fields they don't know). Files from before 2026-12-22 have neither field: version 0,
# the same content as version 1. The history is in the vault (HuginnIO).
RESOLVED_FORMAT = "resolved"
RESOLVED_FORMAT_VERSION = 1


def load_names(path: str | pathlib.Path) -> set[str]:
    # one name per line; stripped, lowercased, a trailing dot removed, empty lines skipped. Checking the names is up to the caller
    names = set()
    with open(path, "r") as f:
        for line in f:
            name = line.strip().lower().rstrip(".")
            if name:
                names.add(name)
    return names


def _domain_to_json(domain: ResolvedDomain | DanglingDomain) -> dict:
    return {
        "name": domain.name,
        "source": domain.source.value,
        # records keep the order dnspython gave them, so a CNAME chain reads top to bottom (the chain itself follows from owner -> value)
        "records": [{"owner": r.owner, "rtype": dns.rdatatype.to_text(r.rtype), "value": r.value} for r in domain.records],
    }


def result_to_json(result: ResolverResult) -> dict:
    # JSON has no sets and no enums: ips becomes a sorted list, rtype its text ("A" instead of 1), source its value.
    # Every list is sorted, because the workers finish in a random order and identical runs should give identical files.
    resolved = sorted(result.resolved, key=lambda d: d.name)
    exist_without_ip = sorted(result.exist_without_ip, key=lambda d: d.name)
    dangling = sorted(result.dangling, key=lambda d: d.name)
    failed = sorted(result.failed, key=lambda f: (f.name, dns.rdatatype.to_text(f.rtype)))
    wildcards = sorted(result.wildcards.values(), key=lambda w: w.name)
    unverified = sorted(result.unverified, key=lambda d: d.name)
    return {
        # first, so a reader (Charon, the store) knows what it holds before reading the rest
        "format": RESOLVED_FORMAT,
        "format_version": RESOLVED_FORMAT_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        # a stopped run still writes what it found; these say whether it is everything
        "complete": result.complete,
        "stop_reason": result.stop_reason.value if result.stop_reason is not None else None,
        "unchecked": result.unchecked,
        "resolved": [_domain_to_json(d) for d in resolved],
        "exist_without_ip": [_domain_to_json(d) for d in exist_without_ip],
        # CNAME chains that end in a name that doesn't exist: subdomain-takeover candidates
        "dangling": [_domain_to_json(d) | {"target": d.target} for d in dangling],
        # known and collected names that don't exist (anymore): with a resolver pool, confirmed by the trusted resolvers
        "gone": sorted(result.gone),
        "failed": [{"name": f.name, "source": f.source.value, "rtype": dns.rdatatype.to_text(f.rtype), "fails": f.fails} for f in failed],
        # whether every parent was probed for a wildcard: without it, an empty list of wildcards says nothing
        "wildcards_checked": result.wildcards_checked,
        # dangling_targets: a wildcard that is itself a CNAME into a name that doesn't exist. empty: names below it that don't exist
        # get "it exists", with nothing there
        "wildcards": [{"name": w.name, "ips": sorted(w.ips), "dangling_targets": sorted(w.dangling_targets), "empty": w.empty, "rejected": w.rejected}
                      for w in wildcards],
        # parents whose wildcard check never got an answer; and the names that are real or a wildcard's answer, there is no telling:
        # the ones under such a parent, and the collected and inferred ones that only got the wildcard's answer
        "unknown_parents": sorted(result.unknown_parents),
        "unverified": [_domain_to_json(d) for d in unverified],
        # every claim a pool resolver made that the trusted resolvers contradicted (decision P1), by address, then name
        "liars": [{"server": lie.server, "name": lie.name, "claim": lie.claim} for lie in sorted(result.liars, key=lambda lie: (lie.server, lie.name))],
    }


def write_result(result: ResolverResult, path: str | pathlib.Path | None) -> None:
    write_json(path, result_to_json(result), ensure_ascii=True)
