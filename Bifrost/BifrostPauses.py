# When a server says "too many requests" and for how long (429 with a Retry-After), every module leaves it alone until then (Gna's decision RQ15):
# also one that starts later, or runs next to this one. A small file per address in the target's own folder, limits/rest/192.0.2.1, holds the
# moment until which. In ordinary time of day, which all processes agree on, as in BifrostLimit.
#
# How a module waits, and when it gives up on a server, is BifrostServers'. This only remembers.
from collections.abc import Callable, Iterable
import os
import pathlib
import time

REST = "rest"
RESTING = "asked to be left alone"         # in the reason a page gives that wasn't asked for because of this
LONGEST = 86400         # seconds: a server that asks for more gets a day, and is asked again after that


class Pauses:
    """folder: the target's limits; None: there is no target, so there is nobody to share with. A run keeps to its own pauses anyway."""

    def __init__(self, folder: pathlib.Path | None, clock: Callable[[], float] = time.time):
        self.folder, self.clock = folder / REST if folder is not None else None, clock

    def rest(self, who: Iterable[str], seconds: float) -> None:
        """These addresses (or names, when that is all there is) asked to be left alone for so long, from now."""
        if self.folder is None:
            return
        until = self.clock() + min(seconds, LONGEST)
        for one in who:
            path = self._path(one)
            if path is None or self._until(path) >= until:
                continue            # somebody was told to wait longer already
            self.folder.mkdir(parents=True, exist_ok=True)
            half = path.with_name(f"{path.name}.{os.getpid()}.new")
            half.write_text(f"{until:.3f}\n")
            os.replace(half, path)

    def left(self, who: Iterable[str]) -> float:
        """How many seconds until the last of them may be asked again; 0: now."""
        if self.folder is None:
            return 0.0
        until = max((self._until(path) for one in who if (path := self._path(one)) is not None), default=0.0)
        left = until - self.clock()
        return left if 0 < left <= LONGEST else 0.0         # further away than anybody was told: the clock was changed

    def _path(self, one: str) -> pathlib.Path | None:
        # a name comes from a file or a page, and becomes the name of a file here
        return self.folder / one if one and pathlib.PurePath(one).name == one and one not in (".", "..") else None

    @staticmethod
    def _until(path: pathlib.Path) -> float:
        try:
            until = float(path.read_text())
        except (OSError, ValueError):       # there is none, or it isn't ours
            return 0.0
        return until if until == until else 0.0      # not a number ("nan") is no moment
