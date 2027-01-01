# Where it is kept what is known about the servers of one target, for every process and every run:
#
#   limits/servers/192.0.2.1.json      what is known (Known), the same file for each address of a server. Only of servers that refused us
#   limits/asked/192.0.2.1             when it got its requests of the last minute, a line each
#
# Everything is read, changed and written while nobody else does (a lock on limits/servers.lock). The format is described in the vault.
from Modgud.ModgudLearning import MINUTE, Known
from collections.abc import Iterable
import contextlib
import dataclasses
import fcntl
import json
import os
import pathlib

FORMAT, FORMAT_VERSION = "server", 1
FIELDS = {field.name for field in dataclasses.fields(Known)}


def plain(one: str) -> bool:
    # a name can come from a file or a page, and becomes the name of a file here
    return bool(one) and pathlib.PurePath(one).name == one and one not in (".", "..")


class Memory:
    def __init__(self, folder: pathlib.Path):
        self.folder, self.servers, self.asked = folder, folder / "servers", folder / "asked"

    @contextlib.contextmanager
    def alone(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.folder / "servers.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    # --- what is known ---

    def read(self, who: Iterable[str]) -> Known | None:
        """What is known about the server with any of these addresses; of several, the one that gets the least."""
        found = [known for one in who if plain(one) and (known := self._read(self.servers / f"{one}.json")) is not None]
        return min(found, key=lambda known: known.rate if known.rate is not None else float("inf"), default=None)

    @staticmethod
    def _read(path: pathlib.Path) -> Known | None:
        try:
            data = json.loads(path.read_text())
            if data["format"] != FORMAT or data["format_version"] > FORMAT_VERSION:
                return None
            known = Known(**{name: value for name, value in data.items() if name in FIELDS} | {"addresses": tuple(data["addresses"])})
            return known if known.rate is None or known.rate > 0 else None
        except (OSError, ValueError, TypeError, KeyError):      # there is none, or it isn't ours
            return None

    def write(self, known: Known) -> None:
        self.servers.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"format": FORMAT, "format_version": FORMAT_VERSION} | dataclasses.asdict(known), indent=2) + "\n"
        for one in filter(plain, known.addresses):
            half = self.servers / f"{one}.json.new"
            half.write_text(text)
            os.replace(half, self.servers / f"{one}.json")

    def every(self) -> list[Known]:
        """Each server once."""
        found = [known for path in sorted(self.servers.glob("*.json")) if (known := self._read(path)) is not None]
        return list({known.addresses: known for known in found}.values())

    def forget(self, known: Known) -> None:
        for one in filter(plain, known.addresses):
            (self.servers / f"{one}.json").unlink(missing_ok=True)

    # --- what it got in the last minute ---

    def count(self, who: Iterable[str], now: float) -> int:
        return sum(len(self._moments(self.asked / one, now)) for one in who if plain(one))

    def add(self, one: str, now: float) -> None:
        if not plain(one):
            return
        self.asked.mkdir(parents=True, exist_ok=True)
        path = self.asked / one
        moments = [*self._moments(path, now), now]
        half = path.with_name(f"{one}.new")
        half.write_text("".join(f"{moment:.3f}\n" for moment in moments))
        os.replace(half, path)

    @staticmethod
    def _moments(path: pathlib.Path, now: float) -> list[float]:
        try:
            return [moment for moment in map(float, path.read_text().split()) if now - MINUTE < moment <= now + 1]
        except (OSError, ValueError):
            return []


class InThisRun(Memory):
    """Without a target there is no folder to keep it in: then it lasts as long as the run."""

    def __init__(self):
        self._known: dict[str, Known] = {}
        self._asked: dict[str, list[float]] = {}

    @contextlib.contextmanager
    def alone(self):
        yield

    def read(self, who: Iterable[str]) -> Known | None:
        return min((self._known[one] for one in who if one in self._known), key=lambda known: known.rate if known.rate is not None else float("inf"), default=None)

    def write(self, known: Known) -> None:
        self._known |= dict.fromkeys(known.addresses, known)

    def count(self, who: Iterable[str], now: float) -> int:
        return sum(now - MINUTE < moment <= now + 1 for one in who for moment in self._asked.get(one, []))

    def add(self, one: str, now: float) -> None:
        self._asked[one] = [moment for moment in self._asked.get(one, []) if now - MINUTE < moment] + [now]
