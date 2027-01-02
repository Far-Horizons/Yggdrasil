# mentions.json: writing it, and reading back which copies a run read, for `seshat mark`. The format and its versions are described in the
# vault (SeshatIO).
from Seshat.SeshatResults import FORM, NAME, Mention, Read, Reading, SeshatResult
from common.exit_codes import WrongInput
from common.files import write_json
from datetime import datetime, timezone
import dataclasses
import json
import pathlib

MENTIONS_FORMAT, MENTIONS_FORMAT_VERSION = "mentions", 1
# Raise it when Seshat finds more, or finds it in another way: every copy is then read again (decision RD5), and Argus says that we know more
READER_VERSION = 1


def mention_to_dict(mention: Mention) -> dict:
    # what has nothing in it is left out: there can be a hundred thousand of them
    return {name: list(value) if isinstance(value, tuple) else value for name, value in dataclasses.asdict(mention).items() if value not in (None, ())}


def reading_to_dict(reading: Reading) -> dict:
    return {name: value for name, value in dataclasses.asdict(reading).items() if name != "mentions"} | {"mentions": [mention_to_dict(one) for one in reading.mentions]}


def in_ranges(read: list[Read]) -> list[list[int]]:
    """[first copy, last copy, pages that used each] for every row of copies with the same number of pages: 5,000 copies are a few lines."""
    ranges: list[list[int]] = []
    for one in sorted(read, key=lambda one: one.copy):
        if ranges and ranges[-1][1] == one.copy - 1 and ranges[-1][2] == one.pages:
            ranges[-1][1] = one.copy
        else:
            ranges.append([one.copy, one.copy, one.pages])
    return ranges


def summary(result: SeshatResult) -> dict[str, int]:
    found = [mention for reading in result.readings for mention in reading.mentions]
    return {"copies": len(result.read), "texts": len(result.readings), "mentions": len(found),
            "addresses": len({one.value for one in found if one.what not in (NAME, FORM)}), "in_scope": len({one.value for one in found if one.what not in (NAME, FORM) and one.in_scope}),
            "forms": len({(one.value, one.method, one.parameters) for one in found if one.what == FORM}), "names": len({one.value for one in found if one.what == NAME}),
            "not_whole": sum(bool(reading.notes) for reading in result.readings)}


def result_to_dict(result: SeshatResult) -> dict:
    return {
        "format": MENTIONS_FORMAT, "format_version": MENTIONS_FORMAT_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "complete": result.complete, "stop_reason": result.stop_reason, "unread": result.unread,
        "reader_version": READER_VERSION, "copies": result.copies, "out_of_scope": result.out_of_scope,
        "summary": summary(result),
        "read": in_ranges(result.read),
        "texts": [reading_to_dict(reading) for reading in sorted(result.readings, key=lambda one: (one.url, one.kind, one.text or ""))],
    }


def write_result(result: SeshatResult, path: str | pathlib.Path | None) -> None:
    write_json(path, result_to_dict(result))


def read_marks(path: str | pathlib.Path) -> tuple[list[Read], int, str]:
    """Which copies the run behind this file read, with which version of the reader, and in which collection."""
    path = pathlib.Path(path)
    try:
        data = json.loads(path.read_text())
    except ValueError as error:
        raise WrongInput(f"{path} isn't valid JSON ({error}); this takes the mentions.json Seshat writes") from None
    if not isinstance(data, dict) or data.get("format") != MENTIONS_FORMAT:
        raise WrongInput(f"{path} isn't a mentions.json, which Seshat writes")
    version = data.get("format_version")
    if type(version) is not int or not 1 <= version <= MENTIONS_FORMAT_VERSION:
        raise WrongInput(f"{path} has mentions.json format version {version!r}; this Seshat reads up to version {MENTIONS_FORMAT_VERSION}")
    try:
        read = [Read(copy, pages) for first, last, pages in data["read"] for copy in range(first, last + 1)]
        return read, int(data["reader_version"]), str(data["copies"])
    except (KeyError, TypeError, ValueError) as error:
        raise WrongInput(f"{path} isn't shaped like a mentions.json ({type(error).__name__}: {error})") from None
