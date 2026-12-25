# All of Charon's file access: reading the resolved.json Huginn or Proteus writes into candidates, and writing the findings.
# Charon only knows that file's format (see Huginn's HuginnIO); it imports nothing from Huginn or Proteus.
from Charon.CharonResults import (Candidate, CharonResult, Evidence, Finding, HttpResult, HuginnInput, Kind, Opinion, ProviderMatch,
                                  Record, VERDICTS)
from common.exit_codes import WrongInput
from datetime import datetime, timezone
import dataclasses
import json
import os
import pathlib

# the lists every resolved.json has, and the ones Charon reads candidates from
EXPECTED_LISTS = ("resolved", "exist_without_ip", "dangling", "wildcards")
KIND_ORDER = [Kind.DANGLING, Kind.DANGLING_WILDCARD, Kind.RESOLVES]

# File formats (the project plan's decision S5). Charon reads resolved.json up to the newest version it knows; that number is Charon's own,
# since it imports nothing from Huginn, and a test in the root tests/ checks it still covers the version Huginn writes.
RESOLVED_FORMAT = "resolved"
READS_RESOLVED_UP_TO = 1
# what takeover.json says about itself; its version goes up only when a reader could misread the file otherwise
TAKEOVER_FORMAT = "takeover"
TAKEOVER_FORMAT_VERSION = 1


def chain_hops(name: str, records: list[Record]) -> list[str]:
    # the names the CNAMEs lead through from name (owner -> value), in order; empty if name has no CNAME
    aliases = {record.owner: record.value for record in records if record.rtype == "CNAME"}
    hops = []
    current = name
    seen = {name}
    while current in aliases and aliases[current] not in seen:     # seen: a CNAME loop can't make this run forever
        current = aliases[current]
        seen.add(current)
        hops.append(current)
    return hops


def chain_end(name: str, records: list[Record]) -> str | None:
    # the last name the CNAMEs lead to; None if name has no CNAME
    hops = chain_hops(name, records)
    return hops[-1] if hops else None


def _records(entry: dict) -> list[Record]:
    return [Record(owner=r["owner"], rtype=r["rtype"], value=r["value"]) for r in entry.get("records", [])]


def _resolved_format_version(data: dict, path) -> int:
    # which version of resolved.json this is (the project plan's decision V3). A file without "format" is from before versions existed
    # (version 0, the same content as version 1). Another kind of file, or a version newer than Charon knows, is refused:
    # reading it anyway could silently miss candidates
    if "format" not in data:
        return 0
    if data["format"] != RESOLVED_FORMAT:
        raise WrongInput(f"{path} is a {data['format']!r} file, not a resolved.json; Charon reads the resolved.json Huginn or Proteus writes")
    version = data.get("format_version")
    if type(version) is not int or version < 1:      # type(), not isinstance: True and False count as ints otherwise
        raise WrongInput(f"{path} has no valid format_version ({version!r}); Charon reads the resolved.json Huginn or Proteus writes")
    if version > READS_RESOLVED_UP_TO:
        raise WrongInput(f"{path} was written by a newer Huginn or Proteus (resolved.json format version {version}); "
                         f"this Charon reads up to version {READS_RESOLVED_UP_TO}: update Charon")
    return version


def read_huginn_result(path: str | pathlib.Path) -> HuginnInput:
    # the candidates in a resolved.json (decision T3):
    #   - `dangling`: names whose CNAME chain ends in a name that doesn't exist
    #   - `wildcards` with dangling_targets: one candidate per target, named "*.parent"
    #   - `resolved` and `exist_without_ip`: names with a CNAME chain (which providers they point at is checked later)
    # `unverified` names are only counted: they may be a wildcard's answer, not a real name
    try:
        with open(path, "r") as f:
            data = json.load(f)
    except json.JSONDecodeError as error:
        raise WrongInput(f"{path} isn't valid JSON ({error}); Charon reads the resolved.json Huginn or Proteus writes") from None
    if not isinstance(data, dict):
        raise WrongInput(f"{path} doesn't look like the resolved.json Huginn or Proteus writes: it needs the lists {', '.join(EXPECTED_LISTS)}")
    format_version = _resolved_format_version(data, path)
    if any(not isinstance(data.get(key), list) for key in EXPECTED_LISTS):
        raise WrongInput(f"{path} doesn't look like the resolved.json Huginn or Proteus writes: it needs the lists {', '.join(EXPECTED_LISTS)}")

    candidates = []
    for entry in data["dangling"]:
        candidates.append(Candidate(name=entry["name"], source=entry["source"], kind=Kind.DANGLING, records=_records(entry), target=entry["target"]))
    for wildcard in data["wildcards"]:
        for target in wildcard.get("dangling_targets", []):
            candidates.append(Candidate(name=f"*.{wildcard['name']}", source="wildcard", kind=Kind.DANGLING_WILDCARD, records=[], target=target))
    for list_name in ("resolved", "exist_without_ip"):
        for entry in data[list_name]:
            records = _records(entry)
            end = chain_end(entry["name"], records)
            if end is not None:
                candidates.append(Candidate(name=entry["name"], source=entry["source"], kind=Kind.RESOLVES, records=records, target=end))
    candidates.sort(key=lambda c: (KIND_ORDER.index(c.kind), c.name, c.target))

    return HuginnInput(path=str(path), candidates=candidates, generated_at=data.get("generated_at"), complete=data.get("complete", True),
                       stop_reason=data.get("stop_reason"), unverified=len(data.get("unverified", [])), format_version=format_version, from_store=bool(data.get("from_store")))


def _sort_key(finding: Finding):
    # most serious verdict first, then the highest score, then by name; findings not judged yet go last
    verdict_rank = VERDICTS.index(finding.verdict) if finding.verdict in VERDICTS else len(VERDICTS)
    score = finding.score if finding.score is not None else -1
    return verdict_rank, -score, finding.candidate.name, finding.candidate.target


def _match_to_json(match: ProviderMatch | None) -> dict | None:
    if match is None:
        return None
    provider = match.provider
    return {"service": provider.name, "status": provider.status, "takeover": provider.takeover, "host": match.host, "pattern": match.pattern,
            "matched_by": match.matched_by}


def _http_to_json(result: HttpResult) -> dict:
    # every field but the page itself (decision H3)
    return {"url": result.url, "status": result.status, "redirect": result.redirect, "tls_error": result.tls_error, "error": result.error,
            "matched": dict(result.matched)}


def _evidence_to_json(evidence: list[Evidence]) -> list[dict]:
    return [{"text": e.text, "points": e.points} for e in evidence]


def _opinion_to_json(opinion: Opinion | None) -> dict | None:
    if opinion is None:
        return None
    return {"verdict": opinion.verdict, "score": opinion.score, "evidence": _evidence_to_json(opinion.evidence), "next_step": opinion.next_step}


def _finding_to_json(finding: Finding, sources: list[str]) -> dict:
    candidate = finding.candidate
    return {
        "name": candidate.name,
        "source": candidate.source,
        "kind": candidate.kind.value,
        "target": candidate.target,
        # the headline first (decision T8): from verdict_from's opinion (null: no list knows the service, DNS alone)
        "verdict": finding.verdict,
        "score": finding.score,
        "verdict_from": finding.verdict_from,
        "disagreement": finding.disagreement,
        "next_step": finding.next_step,
        "evidence": _evidence_to_json(finding.evidence),
        # per provider list used: its own opinion (null: that list knows no service here), kept apart (decision T4b)
        "opinions": {source: _opinion_to_json(finding.opinions.get(source)) for source in sources},
        # what the checks found
        "chain": [{"owner": r.owner, "rtype": r.rtype, "value": r.value} for r in candidate.records],
        # per provider list used: the service it points at (null: that list knows none)
        "providers": {source: _match_to_json(finding.matches.get(source)) for source in sources},
        # whether the name still leads there (changed), what is at the end of its chain now; and for dangling candidates (decision N3)
        # the target's registrable domain and whether that's registered
        "dns": dataclasses.asdict(finding.dns) if finding.dns is not None else None,
        # resolves candidates only (decision H3): one entry per request, https then http
        "http": [_http_to_json(r) for r in finding.http] if finding.http is not None else None,
    }


def result_to_json(result: CharonResult) -> dict:
    summary = {"candidates": len(result.findings)}
    summary.update({verdict: sum(f.verdict == verdict for f in result.findings) for verdict in VERDICTS})
    return {
        # first, so a reader (the store) knows what it holds before reading the rest
        "format": TAKEOVER_FORMAT,
        "format_version": TAKEOVER_FORMAT_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        # a stopped run still writes what it found; these say whether it is everything (as in resolved.json)
        "complete": result.complete,
        "stop_reason": result.stop_reason,
        "unchecked": result.unchecked,
        # what was read, so a finding can be traced back to the Huginn run behind it
        "input": {
            "path": result.input.path,
            "format_version": result.input.format_version,     # of the resolved.json read (0: from before versions)
            "generated_at": result.input.generated_at,
            "from_store": result.input.from_store,     # what the store last knew, not a fresh run
            "complete": result.input.complete,
            "stop_reason": result.input.stop_reason,
            "out_of_scope": result.out_of_scope,
            "no_known_service": result.no_known_service,
            "unverified_not_checked": result.input.unverified,
        },
        # the provider lists used, and how many services each has
        "providers": dict(result.providers),
        "summary": summary,
        "findings": [_finding_to_json(f, list(result.providers)) for f in sorted(result.findings, key=_sort_key)],
    }


def write_result(result: CharonResult, path: str | pathlib.Path | None) -> None:
    # None means "don't write a file"
    if path is None:
        return
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    half = path.with_name(path.name + ".part")
    with open(half, "w") as f:
        json.dump(result_to_json(result), f, indent=2)
        f.write("\n")
    os.replace(half, path)      # in one go, so there is never half a file under this name
