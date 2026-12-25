# All of Vor's file access: writing collected.json and the plain list of names (decision CO7), and reading where the previous
# run's sources stopped (CO8). The format and its versions are described in the vault (VorIO).
from Vor.VorResults import Previous, VorResult
from common.exit_codes import WrongInput
from datetime import datetime, timezone
import json
import os
import pathlib

COLLECTED_FORMAT, COLLECTED_FORMAT_VERSION = "collected", 1


def per_domain(value) -> bool:
    # source -> domain -> a text
    return isinstance(value, dict) and all(isinstance(of_source, dict) and all(isinstance(one, str) for one in of_source.values()) for of_source in value.values())


def read_previous(path: str | pathlib.Path | None) -> Previous:
    # what the previous run's collected.json says for this one. None: there is no previous run
    if path is None:
        return Previous()
    try:
        data = json.loads(pathlib.Path(path).read_text())
    except ValueError as error:
        raise WrongInput(f"{path} isn't valid JSON ({error}); --previous takes a collected.json") from None
    if not isinstance(data, dict) or data.get("format") != COLLECTED_FORMAT:
        raise WrongInput(f"{path} isn't a collected.json, which is what --previous takes")
    version = data.get("format_version")
    if type(version) is not int or not 1 <= version <= COLLECTED_FORMAT_VERSION:      # type(): True would count as 1
        raise WrongInput(f"{path} has collected.json format version {version!r}; this Vor reads up to version {COLLECTED_FORMAT_VERSION}")
    places, asked, scope, exclude = data.get("continue_from"), data.get("last_asked", {}), data.get("scope"), data.get("scope_exclude", [])
    if not per_domain(places):
        raise WrongInput(f"{path} has no valid continue_from, so there is nothing to go on from")
    if not per_domain(asked) or not all(isinstance(some, list) and all(isinstance(one, str) for one in some) for some in (scope or [], exclude)):
        raise WrongInput(f"{path}: last_asked, scope or scope_exclude isn't shaped as Vor writes it")
    return Previous(places, asked, scope, exclude)


def result_to_dict(result: VorResult) -> dict:
    counts = {report.source: sum(any(sighting.source == report.source for sighting in seen) for seen in result.names.values()) for report in result.sources}
    return {
        "format": COLLECTED_FORMAT, "format_version": COLLECTED_FORMAT_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "complete": result.complete, "stop_reason": result.stop_reason,
        "questions": result.questions,
        "sources": [{"source": report.source, "knows_from": report.knows_from, "outcome": report.outcome, "message": report.message,
                     "requests": report.requests, "names": counts[report.source]} for report in result.sources],
        "continue_from": result.continue_from, "last_asked": result.last_asked,
        # names outside this were left out, so a run with a wider scope can't just go on from here
        "scope": result.scope, "scope_exclude": result.scope_exclude,
        "outside_scope": result.outside_scope, "invalid": result.invalid,
        "names": [{"name": name, "found_by": [{"source": one.source, "wildcard": one.wildcard, "first_seen": one.first_seen, "last_seen": one.last_seen,
                                               "valid_until": one.valid_until} for one in result.names[name]]} for name in sorted(result.names)],
    }


def write_result(result: VorResult, output_path: str | pathlib.Path | None, names_path: str | pathlib.Path | None) -> None:
    if output_path is not None:
        write_whole(output_path, json.dumps(result_to_dict(result), indent=2, ensure_ascii=False) + "\n")
    if names_path is not None:
        write_whole(names_path, "".join(f"{name}\n" for name in sorted(result.names)))


def write_whole(path: str | pathlib.Path, text: str) -> None:
    # in one go, so there is never half a file under this name
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    half = path.with_name(path.name + ".new")
    half.write_text(text)
    os.replace(half, path)
