# One process at a time asks for a page (WS4 in HTTPStructure). All locks are in one file next to the copies: each key locks a byte of its own in
# it, somewhere far behind its end, so the file stays empty and no locks are left lying around. The system lets go of them when a process ends.
#
# These locks are between processes: within one, Gna itself sees to it that a key is asked for once. And closing the file anywhere in a process
# lets go of everything that process holds, so there is one GnaLock per collection in it.
from contextlib import asynccontextmanager
import asyncio
import fcntl
import hashlib
import os
import pathlib

LOCK_FILE = "asking.lock"
LOOK_AGAIN = 0.05       # seconds until somebody who waits tries once more


def place_of(key: str) -> int:
    # which byte: a number of 62 bits, so two keys that get the same one don't happen; and if they did, one would wait for nothing
    return int.from_bytes(hashlib.sha256(key.encode("utf-8", "replace")).digest()[:8], "big") >> 2


class GnaLock:
    def __init__(self, folder: pathlib.Path, sleep=asyncio.sleep):
        self.sleep = sleep
        self._file = os.open(folder / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o644)

    @asynccontextmanager
    async def of(self, key: str):
        place = place_of(key)
        while not self._taken(place):
            await self.sleep(LOOK_AGAIN)
        try:
            yield
        finally:
            fcntl.lockf(self._file, fcntl.LOCK_UN, 1, place)

    def _taken(self, place: int) -> bool:
        try:
            fcntl.lockf(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, place)
        except (BlockingIOError, PermissionError):      # which of the two the system says differs
            return False
        return True

    def close(self) -> None:
        os.close(self._file)
