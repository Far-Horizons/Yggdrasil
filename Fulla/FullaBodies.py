# The bodies of the copies: every different one once, as a compressed file called by the sha256 of what is in it. So the same page never
# takes space twice, and a file that was damaged shows: what is in it doesn't fit its name any more.
#
#   bodies/ab/abcdef....gz
import gzip
import hashlib
import os
import pathlib
import re
import zlib

NAME_RE = re.compile(r"[0-9a-f]{64}")
HALF = ".new"           # how the name of a file ends that is still being written


def name_of(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


class Bodies:
    def __init__(self, folder: pathlib.Path):
        self.folder = folder

    def path(self, name: str) -> pathlib.Path:
        # a name comes from a file sometimes, and one with a folder in it could be any file on this machine
        if not NAME_RE.fullmatch(name):
            raise ValueError(f"{name!r} isn't the name of a body")
        return self.folder / name[:2] / f"{name}.gz"

    def keep(self, body: bytes) -> str:
        name = name_of(body)
        if self.read(name) is not None:
            return name
        path = self.path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        half = path.with_name(f"{path.name}.{os.getpid()}{HALF}")       # two processes can be writing the same one
        try:
            with open(half, "wb") as file:
                file.write(gzip.compress(body, 6, mtime=0))
                file.flush()
                os.fsync(file.fileno())     # the index will say that it is there, also after the power went off
            os.replace(half, path)
        except BaseException:
            half.unlink(missing_ok=True)
            raise
        return name

    def read(self, name: str) -> bytes | None:
        """None: it isn't there, or it is damaged."""
        try:
            body = gzip.decompress(self.path(name).read_bytes())
        except (OSError, EOFError, zlib.error):     # OSError: also what gzip says of a file that isn't one
            return None
        return body if name_of(body) == name else None

    def size(self, name: str) -> int:
        """What it takes on the disk; 0 when it isn't there."""
        try:
            return self.path(name).stat().st_size
        except FileNotFoundError:
            return 0

    def remove(self, name: str) -> int:
        """How many bytes that gave back."""
        size = self.size(name)
        self.path(name).unlink(missing_ok=True)
        return size

    def halves(self) -> list[pathlib.Path]:
        """What a process left behind that was killed while it wrote."""
        return list(self.folder.glob(f"*/*{HALF}"))
