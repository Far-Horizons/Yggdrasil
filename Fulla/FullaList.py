# Which copies a run used: a file of JSON lines next to its results, web.copies.jsonl.gz. The collection is shared by every run, so this is
# how a run's own pages are found back. The format is described in the vault (FullaList).
from Fulla.FullaCopy import Copy
from datetime import datetime, timezone
import gzip
import json
import os
import pathlib

FORMAT, FORMAT_VERSION = "copies", 1


def as_time(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class CopyList:
    """path None: nothing is written. about: what the first line says about the run (its module, its target)."""

    def __init__(self, path: pathlib.Path | None, about: dict | None = None):
        self.path, self.about = path, about or {}
        self.used = self.not_kept = 0
        self._numbers: set[int] = set()
        self._file = None

    @property
    def _half(self) -> pathlib.Path:
        return self.path.with_name(self.path.name + ".new")

    def add(self, copy: Copy, reused: bool) -> None:
        """reused: it was there already. Off: this run asked for it. Used more than once it is in the list once."""
        if copy.number in self._numbers:
            return
        self._numbers.add(copy.number)
        self.used += 1
        self._write({"copy": copy.number, "method": copy.method, "url": copy.url, "fetched_at": as_time(copy.fetched_at), "reused": reused, "status": copy.status, "body": copy.body, "whole": copy.whole,
                     "began": copy.began, "kind": copy.kind})

    def without(self, url: str) -> None:
        """This answer was used, and couldn't be kept (decision RQ11)."""
        self.not_kept += 1

    @property
    def file(self) -> str | None:
        """What the file is called; None when there is none."""
        return self.path.name if self._file is not None else None

    def close(self, keep: bool = True) -> None:
        """Puts the file in place, in one go; without keep it is left out. Right before the results are written, since those name it."""
        if self._file is None:
            return
        self._write({"ended": True, "used": self.used, "not_kept": self.not_kept, "complete": self.not_kept == 0})
        self._file.close()
        self._file = None
        if keep:
            os.replace(self._half, self.path)
        else:
            self._half.unlink()

    def _write(self, line: dict) -> None:
        if self.path is None:
            return
        if self._file is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._file = gzip.open(self._half, "wt", encoding="utf-8", errors="replace")
            self._write({"format": FORMAT, "format_version": FORMAT_VERSION} | self.about)
        self._file.write(json.dumps(line, ensure_ascii=False) + "\n")
