# Where a run's collection and its list of copies are (Gna's decision RQ7).
import pathlib

COPIES = "copies"


def folder_for(copies_path: str | pathlib.Path | None, target_folder: str | pathlib.Path | None, output_path: str | pathlib.Path | None) -> pathlib.Path | None:
    """The folder of the collection: the one that was asked for, the target's, or one next to the run's output file (web.json -> web.copies).
    None: there is no place for one."""
    if copies_path is not None:
        return pathlib.Path(copies_path)
    if target_folder is not None:
        return pathlib.Path(target_folder) / COPIES
    if output_path is None:
        return None
    output_path = pathlib.Path(output_path)
    return output_path.with_name(f"{output_path.stem}.{COPIES}")


def check_copies_path(config) -> None:
    """For the config class of every module that has this setting."""
    path = config.copies_path
    if path is not None and (not isinstance(path, str | pathlib.Path) or not str(path) or pathlib.Path(path).is_file()):
        raise ValueError(f"copies_path ({str(path)!r}) needs to be a folder, where Fulla keeps the copies of what websites answered")


def list_path(output_path: str | pathlib.Path | None) -> pathlib.Path | None:
    """web.json -> web.copies.jsonl.gz, next to it. Without results there is no list either."""
    if output_path is None:
        return None
    output_path = pathlib.Path(output_path)
    return output_path.with_name(f"{output_path.stem}.{COPIES}.jsonl.gz")
