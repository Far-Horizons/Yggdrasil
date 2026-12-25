# All of Muninn's file access except the kept pages (MuninnPages): reading the names in the resolved.json Huginn or Proteus writes,
# and writing web.json. The format and its versions are described in the vault (MuninnIO).
from Muninn.MuninnResults import Host, Input, MuninnResult, Site
from common.exit_codes import WrongInput
from datetime import datetime, timezone
import dataclasses
import json
import os
import pathlib

# Muninn's own number: it imports nothing from Huginn. A test in the root tests/ checks it still covers what Huginn writes
RESOLVED_FORMAT, READS_RESOLVED_UP_TO = "resolved", 1
WEB_FORMAT, WEB_FORMAT_VERSION = "web", 1
ADDRESS_TYPES = ("A", "AAAA")


def read_hosts(path: str | pathlib.Path) -> Input:
    """The names that resolve to an address. Not the unverified ones: those may be a wildcard's answer."""
    try:
        data = json.loads(pathlib.Path(path).read_text())
    except ValueError as error:
        raise WrongInput(f"{path} isn't valid JSON ({error}); Muninn reads the resolved.json Huginn or Proteus writes") from None
    if not isinstance(data, dict) or data.get("format", RESOLVED_FORMAT) != RESOLVED_FORMAT or not isinstance(data.get("resolved"), list):
        raise WrongInput(f"{path} isn't a resolved.json, which Huginn and Proteus write")
    version = data.get("format_version", 0 if "format" not in data else None)       # from before versions: the same content as version 1
    if type(version) is not int or not 0 <= version <= READS_RESOLVED_UP_TO:
        raise WrongInput(f"{path} has resolved.json format version {version!r}; this Muninn reads up to version {READS_RESOLVED_UP_TO}")
    try:
        hosts = [Host(entry["name"], tuple(sorted({record["value"] for record in entry["records"] if record["rtype"] in ADDRESS_TYPES}))) for entry in data["resolved"]]
    except (KeyError, TypeError) as error:
        raise WrongInput(f"{path} isn't shaped like a resolved.json ({type(error).__name__}: {error})") from None
    return Input(str(path), hosts, data.get("generated_at"), bool(data.get("complete", True)), bool(data.get("from_store")))


def summary(sites: list[Site]) -> dict[str, int]:
    # how many answered, by the first digit of the status, and how many didn't
    counts = {"answered": sum(site.status is not None for site in sites), "silent": sum(site.status is None for site in sites)}
    return counts | {f"{digit}xx": sum(site.status is not None and site.status // 100 == digit for site in sites) for digit in (2, 3, 4, 5)}


def result_to_dict(result: MuninnResult) -> dict:
    return {
        "format": WEB_FORMAT, "format_version": WEB_FORMAT_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "complete": result.complete, "stop_reason": result.stop_reason, "unchecked": result.unchecked,
        "input": {"path": result.input.path, "generated_at": result.input.generated_at, "complete": result.input.complete, "from_store": result.input.from_store,
                  "names": len(result.input.hosts), "out_of_scope": result.out_of_scope},
        "summary": summary(result.sites), "pages_file": result.pages_file, "pages": result.pages,
        "certificate_names": [dataclasses.asdict(name) for name in result.certificate_names],
        "sites": [dataclasses.asdict(site) for site in sorted(result.sites, key=lambda site: (site.name, site.url))],
    }


def write_result(result: MuninnResult, path: str | pathlib.Path | None) -> None:
    if path is None:
        return
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    half = path.with_name(path.name + ".new")
    half.write_text(json.dumps(result_to_dict(result), indent=2, ensure_ascii=False) + "\n")
    os.replace(half, path)      # in one go, so there is never half a file under this name
