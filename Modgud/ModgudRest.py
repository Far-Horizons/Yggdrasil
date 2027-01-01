# When a server says "too many requests" and for how long (429 with a Retry-After), every module leaves it alone until then (Gna's decision RQ15):
# also one that starts later, or runs next to this one. A small file per address in the target's own folder, limits/rest/192.0.2.1, holds two
# moments: when it said so, and until when. In ordinary time of day, which all processes agree on, as in BifrostLimit.
#
# The file has what the server asked for. How much of that it gets at most (the setting max_rest_hours) is looked at when it is read, so
# another setting counts for a pause that is going on too. How a module waits, and when it gives up on a server, is BifrostServers'.
from collections.abc import Callable, Iterable
import math
import os
import pathlib
import time

REST = "rest"
ROUNDED = 1.0           # seconds: a moment in a file can be this little ahead of the clock


class Rest:
    """folder: the target's limits; None: there is no target, so there is nobody to share with. A run keeps to its own pauses anyway.
    longest: how many seconds a server gets at most."""

    def __init__(self, folder: pathlib.Path | None, longest: float, clock: Callable[[], float] = time.time):
        self.folder, self.longest, self.clock = folder / REST if folder is not None else None, longest, clock

    def rest(self, who: Iterable[str], seconds: float) -> None:
        """These addresses (or names, when that is all there is) asked to be left alone for so long, from now."""
        if self.folder is None:
            return
        now = self.clock()
        for one in who:
            path = self._path(one)
            if path is None or self._left(path, now) >= min(seconds, self.longest):
                continue            # somebody was told to wait longer already
            self.folder.mkdir(parents=True, exist_ok=True)
            half = path.with_name(f"{path.name}.{os.getpid()}.new")
            half.write_text(f"{now:.3f} {now + seconds:.3f}\n")
            os.replace(half, path)

    def left(self, who: Iterable[str]) -> float:
        """How many seconds until the last of them may be asked again; 0: now."""
        if self.folder is None:
            return 0.0
        now = self.clock()
        return max((self._left(path, now) for one in who if (path := self._path(one)) is not None), default=0.0)

    def every(self) -> dict[str, float]:
        """Everybody who wants to be left alone now, and for how many seconds."""
        now = self.clock()
        return {path.name: left for path in (self.folder.iterdir() if self.folder is not None and self.folder.is_dir() else ()) if path.suffix != ".new" and (left := self._left(path, now))}

    def _path(self, one: str) -> pathlib.Path | None:
        # a name comes from a file or a page, and becomes the name of a file here
        return self.folder / one if one and pathlib.PurePath(one).name == one and one not in (".", "..") else None

    def _left(self, path: pathlib.Path, now: float) -> float:
        try:
            since, until = map(float, path.read_text().split())
        except (OSError, ValueError):       # there is none, or it isn't ours
            return 0.0
        # something else than two moments; or it was said in the future: the clock was put back since
        if not math.isfinite(since) or since > now + ROUNDED:
            return 0.0
        return max(0.0, min(until, since + self.longest) - now)
