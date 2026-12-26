# Which pages look alike: the same product everywhere, the same login, the same error page. For the overview, where a hundred of those are one
# thing to look at (decision SH17).
from Eidolon.EidolonResults import Look
import base64
import numpy


def alike(looks: list[Look], same_look: float) -> list[list[Look]]:
    """The looks in groups, the largest first. Everything in a group looks like its first one, so a group can't drift from one kind of page to
    another in small steps. One without a fingerprint is by itself."""
    groups: list[list[Look]] = []
    directions = numpy.empty((0, 0), numpy.float32)     # of the first one of every group that has a fingerprint
    which: list[int] = []
    for look in looks:
        direction = _direction(look.fingerprint)
        if direction is None:
            groups.append([look])
            continue
        if which and directions.shape[1] == len(direction):
            apart = 1 - directions @ direction
            nearest = int(apart.argmin())
            if apart[nearest] <= same_look:
                groups[which[nearest]].append(look)
                continue
        elif which:             # made by something else: can't be compared
            groups.append([look])
            continue
        directions = numpy.vstack([directions, direction]) if which else direction[None]
        which.append(len(groups))
        groups.append([look])
    return sorted(groups, key=len, reverse=True)        # the ones of the same size stay in order


def _direction(fingerprint: str | None) -> numpy.ndarray | None:
    if fingerprint is None:
        return None
    numbers = numpy.frombuffer(base64.b64decode(fingerprint), numpy.int8).astype(numpy.float32)
    long = float(numpy.linalg.norm(numbers))
    return numbers / long if long else None
