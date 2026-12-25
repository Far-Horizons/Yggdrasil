# Writing a file in one go: next to its place first, and put there when it is whole. So there is never half a file under its name,
# whatever happens in between, and until then the old one stays.
import contextlib
import json
import os
import pathlib


@contextlib.contextmanager
def whole_file(path: str | pathlib.Path):
    """with whole_file(path) as file: file.write(...). Its folder is made when it isn't there."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    half = path.with_name(path.name + ".new")
    try:
        with open(half, "w", encoding="utf-8", errors="replace") as file:        # half a character from outside doesn't cost a whole file
            yield file
    except BaseException:
        half.unlink(missing_ok=True)
        raise
    os.replace(half, path)


def write_json(path: str | pathlib.Path | None, data, ensure_ascii: bool = False) -> None:
    """A module's output file. path None: none is wanted."""
    if path is None:
        return
    with whole_file(path) as file:
        json.dump(data, file, indent=2, ensure_ascii=ensure_ascii)
        file.write("\n")
