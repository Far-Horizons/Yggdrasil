# The kept pages (decision HP9): a zip file next to web.json, with every different page once, called by its sha256. web.json says
# which site had which page. Later modules look through them without asking the target anything.
import hashlib
import os
import pathlib
import zipfile


def pages_path(output_path) -> pathlib.Path | None:
    # web.json -> web.pages.zip; without results there are no pages either
    if output_path is None:
        return None
    output_path = pathlib.Path(output_path)
    return output_path.with_name(output_path.stem + ".pages.zip")


class KeptPages:
    """path None: nothing is kept, only counted and named."""

    def __init__(self, path: pathlib.Path | None):
        self.path, self.names = path, set()
        self._zip: zipfile.ZipFile | None = None

    def add(self, body: bytes) -> str:
        name = hashlib.sha256(body).hexdigest()
        if name not in self.names:
            self.names.add(name)
            if self.path is not None:
                if self._zip is None:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self._zip = zipfile.ZipFile(self._half, "w", zipfile.ZIP_DEFLATED)
                self._zip.writestr(name, body)
        return name

    @property
    def _half(self) -> pathlib.Path:
        return self.path.with_name(self.path.name + ".new")

    @property
    def file(self) -> str | None:
        """What the file is called; None when there is none."""
        return self.path.name if self._zip is not None else None

    def close(self, keep: bool) -> None:
        """Puts the file in place, in one go; without keep it is left out. Right before the results are written: they name these pages, so
        the old ones have to stay for as long as the old results do."""
        if self._zip is None:
            return
        self._zip.close()
        self._zip = None
        if keep:
            os.replace(self._half, self.path)
        else:
            self._half.unlink()
