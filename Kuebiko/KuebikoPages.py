# The pages Muninn's sites ended at, by the name each site has for its page. Since web.json version 2 they are with Fulla, in the collection of the
# target; an older run has its own file with pages next to its web.json, and that is still read.
from Fulla.FullaCollection import Collection
from Fulla.FullaIndex import TROUBLE, Unusable
from Kuebiko.KuebikoResults import Input
from common.exit_codes import WrongInput
import pathlib
import zipfile
import zlib

MOST_OF_A_PAGE = 16 * 1024 * 1024       # far above what Muninn keeps: only a damaged or made-up file has more


class NoPages:
    """problem: why there are none, when some were kept."""
    any = False

    def __init__(self, problem: str | None = None):
        self.problem = problem

    def read(self, name: str) -> bytes | None:
        """None: it isn't there, or it is damaged."""
        return None

    def close(self) -> None:
        pass


class FilePages(NoPages):
    """The file with pages next to an older web.json."""
    any = True

    def __init__(self, path: str):
        super().__init__()
        try:
            self._zip = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError) as error:
            raise WrongInput(f"{path}, with the pages, can't be read: {error}") from None

    def read(self, name: str) -> bytes | None:
        try:
            with self._zip.open(name) as page:
                return page.read(MOST_OF_A_PAGE)
        except (KeyError, zipfile.BadZipFile, zlib.error, OSError, EOFError, NotImplementedError, RuntimeError):
            return None

    def close(self) -> None:
        self._zip.close()


class KeptPages(NoPages):
    """The ones Fulla keeps."""
    any = True

    def __init__(self, copies: Collection):
        super().__init__()
        self._copies = copies

    def read(self, name: str) -> bytes | None:
        try:
            page = self._copies.read(name)
        except (ValueError, *TROUBLE):      # ValueError: a name that no body has
            return None
        return page[:MOST_OF_A_PAGE] if page is not None else None

    def close(self) -> None:
        self._copies.close()


def open_pages(read: Input, copies_folder: pathlib.Path) -> NoPages:
    """copies_folder: where Fulla's collection is, for a web.json since version 2."""
    if not any(site.page is not None for site in read.sites):
        return NoPages()
    if not read.with_fulla:
        return FilePages(read.pages_path) if read.pages_path is not None else NoPages(f"the pages Muninn kept aren't next to {read.path}")
    try:
        return KeptPages(Collection(copies_folder, create=False))
    except Unusable as error:
        return NoPages(f"the pages Muninn kept can't be read: {error} (they are with the target that Muninn ran for, --target, or where --copies-path says)")
