# The record of what a run sent (decisions BF7, BF12, BF13): if a program asks what I did, this is the answer. A file of JSON
# lines next to the run's results: every HTTP request and every refusal in full, DNS as counts per zone and reason
# (a full run makes hundreds of thousands of lookups, all alike). No page contents.
#
#   resolved.json -> resolved.traffic.jsonl while the run goes on, resolved.traffic.jsonl.gz once it has ended
#
# Compressed only at the end, so what a crash leaves can still be read. The format is described in the vault (BifrostRecord).
from common.domains import parse_domain
from collections import Counter
from datetime import datetime, timezone
import gzip
import json
import os
import pathlib
import shutil

FORMAT, FORMAT_VERSION = "traffic", 1
MOST_REFUSALS = 1000        # written in full; the rest is counted, so a module with a mistake can't fill the disk
COUNTS_EVERY = 10_000       # lookups between two lines with the DNS counts so far, which is what a crash can lose


def record_path(results_path) -> pathlib.Path | None:
    # next to the results, with the same name; a run that writes no results keeps no record either
    if results_path is None:
        return None
    results_path = pathlib.Path(results_path)
    return results_path.with_name(results_path.stem + ".traffic.jsonl")


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Record:
    """path None: nothing is written. about: what the first line says about the run (module, target, scope)."""

    def __init__(self, path: pathlib.Path | None = None, about: dict | None = None):
        self.path, self.about = path, about or {}
        self.requests = self.refusals = self.lookups = 0
        self.counts: Counter = Counter()        # (zone, reason) -> lookups
        self._zones: set[str] = set()           # the zones seen so far, so that finding a name's zone stays quick
        self._last_zone = ""                    # and the last one: nearly every name of a run is in the same zone
        self._file = None
        self._early: list[dict] = []            # what a check of the network did, before there is a file

    def request(self, method: str, url: str, reason: str, at: str, own_check: bool = False, **outcome) -> None:
        # at: when it was sent; it's written down when it's over, with what came of it
        self.requests += 1
        if own_check and self._file is None:
            self._early.append({"at": at, "request": method, "url": url, "reason": reason} | outcome)     # doesn't start a file, as with lookup()
            return
        self._write({"at": at, "request": method, "url": url, "reason": reason} | outcome)

    def refusal(self, why: str, own_check: bool = False, **about) -> None:
        self.refusals += 1
        if self.refusals > MOST_REFUSALS:
            return
        line = {"at": timestamp(), "refused": why} | about
        if own_check and self._file is None:
            self._early.append(line)        # a login page: the run stops here, so this doesn't start a file either
            return
        self._write(line)

    def lookup(self, name: str, reason: str, own_check: bool = False) -> None:
        # Huginn's engine comes here for every lookup it makes, so this has to be quick
        self.lookups += 1
        if not self._last_zone or not name.endswith("." + self._last_zone):
            self._last_zone = self.zone_of(name)
        self.counts[self._last_zone, reason] += 1
        # a check of the network alone doesn't start a file: when the network can't be used nothing was sent to the target,
        # and the record next to the results should stay the one of the run that made them
        if self._file is None and not own_check:
            self._start()
        if self.lookups % COUNTS_EVERY == 0 and self._file is not None:
            self._write_counts()

    def zone_of(self, name: str) -> str:
        # the registrable domain a name is under ("a.b.example.co.uk" -> "example.co.uk"), or its last two labels if it has none
        above = name
        while above:
            if above in self._zones:
                return above
            above = above.partition(".")[2]
        parsed = parse_domain(name)
        zone = parsed.apex if parsed is not None else ".".join(name.split(".")[-2:])
        self._zones.add(zone)
        return zone

    def close(self) -> None:
        if self._file is None:
            return
        self._write_counts()
        self._write({"at": timestamp(), "ended": True, "requests": self.requests, "lookups": self.lookups, "refused": self.refusals})
        self._file.close()
        self._file = None
        compressed = self.path.with_name(self.path.name + ".gz")
        half = self.path.with_name(self.path.name + ".gz.new")
        with open(self.path, "rb") as plain, gzip.open(half, "wb") as packed:
            shutil.copyfileobj(plain, packed)
        os.replace(half, compressed)        # in one go, so there is never half a record under this name
        self.path.unlink()

    # --- the file ---

    def _start(self) -> None:
        # opened by the first thing to write. buffering=1: every line is on its way to the disk at once
        if self.path is None or self._file is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = open(self.path, "w", buffering=1)
        self._write({"format": FORMAT, "format_version": FORMAT_VERSION} | self.about | {"started_at": timestamp()})
        early, self._early = self._early, []
        for line in early:
            self._write(line)

    def _write(self, line: dict) -> None:
        self._start()
        if self._file is not None:
            self._file.write(json.dumps(line, ensure_ascii=False) + "\n")

    def _write_counts(self) -> None:
        # the counts so far: the last such line in a file is the one that counts
        self._write({"at": timestamp(), "dns": [{"zone": zone, "reason": reason, "lookups": count} for (zone, reason), count in sorted(self.counts.items())]})
