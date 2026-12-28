# Mimir's files: reading a module's output file (which format, which version), and the run folders that keep every
# imported file as the record (decisions ST3, MP1, MP2, and S1b in the project plan).
from Mimir.MimirFormats import FORMATS
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
import pathlib
import shutil

READS_UP_TO = {name: known.version for name, known in FORMATS.items()}
RUN_FILE = "run.json"
# a run folder whose run isn't finished starts with a dot: a module is still writing in it (MimirImport.import_in_place).
# A rebuild doesn't look at those
UNFINISHED = "."

# How a file from before format versions (2026-12-22) is recognised: it has every one of these, with this type
BEFORE_VERSIONS = {
    "resolved": {"resolved": list, "exist_without_ip": list, "dangling": list, "wildcards": list},
    "takeover": {"input": dict, "summary": dict, "findings": list},
}


@dataclass
class OutputFile:
    path: pathlib.Path
    raw: bytes                  # the file as it is: hashed, and copied into the run folder unchanged
    data: dict
    format: str
    format_version: int
    sha256: str
    generated_at: str | None    # as the file says it, e.g. "2026-12-19T03:35:13Z"


def read_output(path: str | pathlib.Path) -> OutputFile:
    # a module's output file, with its format and version checked
    path = pathlib.Path(path)
    raw = path.read_bytes()
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError(f"{path} isn't valid JSON ({error})") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path} isn't an output file Mimir knows (a JSON object with a format)")
    file_format, version = format_of(data, path)
    if data.get("from_store"):
        # what the store last knew, handed out by `mimir export`: importing it would turn old sightings into new ones
        raise ValueError(f"{path} was made from this store itself (`mimir export`); it isn't a new run")
    return OutputFile(path=path, raw=raw, data=data, format=file_format, format_version=version,
                      sha256=hashlib.sha256(raw).hexdigest(), generated_at=data.get("generated_at"))


def format_of(data: dict, path) -> tuple[str, int]:
    # which format and version a file is. A file from before format versions has no "format": it is version 0, recognised
    # by its shape, with the same content as version 1
    if "format" not in data:
        for file_format, shape in BEFORE_VERSIONS.items():
            if all(isinstance(data.get(key), kind) for key, kind in shape.items()):
                return file_format, 0
        raise ValueError(f"{path} has no \"format\" and doesn't look like a file from before format versions; Mimir imports {sorted(READS_UP_TO)}")
    file_format = data["format"]
    if not isinstance(file_format, str) or file_format not in READS_UP_TO:
        raise ValueError(f"{path} is a {file_format!r} file; Mimir imports {sorted(READS_UP_TO)}")
    version = data.get("format_version")
    if type(version) is not int or version < 1:     # type(), not isinstance: True would count as 1
        raise ValueError(f"{path} has no valid format_version ({version!r})")
    if version > READS_UP_TO[file_format]:
        raise ValueError(f"{path} is {file_format} format version {version}; this Mimir reads up to version "
                         f"{READS_UP_TO[file_format]}: update Mimir")
    return file_format, version


def folder_name(generated_at: str | None, file_format: str, now: datetime) -> str:
    # decision MP1: "<when the file was written>-<format>", e.g. 20261219-033513-resolved, so the folders sort by time.
    # A file without its time gets the import time
    when = now
    if generated_at:
        try:
            when = datetime.strptime(generated_at, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            raise ValueError(f"generated_at ({generated_at!r}) isn't a time like 2026-12-19T03:35:13Z") from None
    return f"{when:%Y%m%d-%H%M%S}-{file_format}"


def free_name(runs_dir: pathlib.Path, name: str) -> pathlib.Path:
    # where a run called this can go; a second run with the same name gets -2, -3, ...
    folder, n = runs_dir / name, 1
    while folder.exists():
        n += 1
        folder = runs_dir / f"{name}-{n}"
    return folder


def make_run_folder(runs_dir: pathlib.Path, name: str) -> pathlib.Path:
    runs_dir.mkdir(parents=True, exist_ok=True)
    folder = free_name(runs_dir, name)
    folder.mkdir()
    return folder


def keep(output: OutputFile, folder: pathlib.Path, imported_at: str, left_out: list[str] = ()) -> None:
    # the file, unchanged, under its format's name (resolved.json), and run.json with what only the import knows
    # (decision MP2), so a rebuild from the folders loses nothing
    (folder / f"{output.format}.json").write_bytes(output.raw)
    describe_run(output, folder, imported_at, str(output.path.resolve()), left_out)


def keep_what_goes_with(output: OutputFile, folder: pathlib.Path) -> str | None:
    # what is next to an output file and belongs to it: the list of the copies a run used (the pages themselves are with Fulla), the file with pages
    # of a web.json before version 2, and the folder with Eidolon's pictures (the project plan's decision S1d: large files stay files). Returns
    # what there is to say when it can't be kept
    for field, called in (("pages_file", "the pages"), ("copies_file", "the list of copies"), ("pictures_folder", "the pictures")):
        name = output.data.get(field)
        if not name:
            continue
        if not isinstance(name, str) or pathlib.Path(name).name != name:        # only ever something next to it
            raise ValueError(f"{output.path}: {field} ({name!r}) needs to be the name of a {'folder' if field == 'pictures_folder' else 'file'} next to it")
        beside = output.path.parent / name
        if field != "pictures_folder" and beside.is_file():
            shutil.copyfile(beside, folder / name)
        elif field == "pictures_folder" and beside.is_dir():
            shutil.copytree(beside, folder / name, copy_function=link_or_copy)
        else:
            return f"without {called}: {name} wasn't next to it"
    return None


def link_or_copy(source: str, there: str) -> None:
    # a picture never changes, so one that is on this disk already takes no space again
    try:
        os.link(source, there, follow_symlinks=False)
    except OSError:
        shutil.copyfile(source, there)


def describe_run(output: OutputFile, folder: pathlib.Path, imported_at: str, source_path: str, left_out: list[str] = ()) -> None:
    # left_out: the names in the file that weren't in scope when it was imported, so a rebuild leaves them out as well
    info = {"imported_at": imported_at, "source_path": source_path, "sha256": output.sha256} | ({"left_out": list(left_out)} if left_out else {})
    (folder / RUN_FILE).write_text(json.dumps(info, indent=2) + "\n")


def kept_run(folder: pathlib.Path) -> tuple[OutputFile, dict]:
    # what keep() stored, read back for a rebuild: the output file and run.json. The hash has to match still: the kept
    # files are the record, so one that was changed since is refused rather than believed
    files = [folder / f"{file_format}.json" for file_format in READS_UP_TO if (folder / f"{file_format}.json").is_file()]
    if not (folder / RUN_FILE).is_file() or len(files) != 1:
        raise ValueError(f"{folder} isn't a complete run folder (one output file and its {RUN_FILE}); "
                         f"if an import was cut off there, remove the folder and import the file again")
    try:
        info = json.loads((folder / RUN_FILE).read_text())
        imported_at, source_path, sha256 = info["imported_at"], info["source_path"], info["sha256"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise ValueError(f"{folder / RUN_FILE} can't be read ({type(error).__name__}: {error})") from None
    output = read_output(files[0])
    if output.sha256 != sha256:
        raise ValueError(f"{files[0]} was changed after it was imported (its hash isn't the one in {RUN_FILE})")
    return output, {"imported_at": imported_at, "source_path": source_path, "left_out": info.get("left_out", [])}


def remove_run_folder(folder: pathlib.Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def timestamp(when: datetime) -> str:
    return f"{when:%Y-%m-%dT%H:%M:%SZ}"
