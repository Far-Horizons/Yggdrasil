# Argus's output file, changes.json (decision AG2): the changes with everything known about them, the runs the report
# covers, and the message for the desktop. The format and its versions are described in the vault (ArgusIO).
from Argus.ArgusReport import message
from Argus.ArgusResults import QUIET, Report
from datetime import datetime, timezone
import json
import os
import pathlib

CHANGES_FORMAT, CHANGES_FORMAT_VERSION = "changes", 1


def report_to_dict(report: Report) -> dict:
    return {
        "format": CHANGES_FORMAT, "format_version": CHANGES_FORMAT_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "complete": True,       # it reads the store and is done in one go: there is no half report
        "target": report.target, "first_report": report.first, "asked_since": report.asked_since,
        "runs": report.runs, "names": report.names, "message": message(report),
        "changes": [{"kind": change.kind, "name": change.name, "time": change.time, "run": change.run, "notable": change.kind not in QUIET} | change.details
                    for change in report.changes],
    }


def write_report(report: Report, path: str | pathlib.Path | None) -> None:
    if path is None:
        return
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    half = path.with_name(path.name + ".new")
    half.write_text(json.dumps(report_to_dict(report), indent=2, ensure_ascii=False) + "\n")
    os.replace(half, path)
