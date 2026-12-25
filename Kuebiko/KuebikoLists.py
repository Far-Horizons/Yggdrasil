# The public lists of signatures as they are on this machine, and reading them all. `kuebiko update` puts them there (KuebikoUpdate).
#
# The folder (lists_path) has a folder per list and version, and lists.json that says which one counts. An update adds a folder and
# then replaces lists.json, so a run always finds whole lists that belong together. None of it is in git: webappanalyzer is
# under the GPL, and this repo is public.
from Kuebiko import KuebikoIcons, KuebikoOwn, KuebikoRecog, KuebikoWebappanalyzer
from Kuebiko.KuebikoOwn import OwnList
from Kuebiko.KuebikoResults import ListUsed
from Kuebiko.KuebikoSignatures import ReadList, Signature
from common.exit_codes import WrongInput
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable
import hashlib
import json
import pathlib
import string
import xml.etree.ElementTree as ElementTree

LISTS_FILE = "lists.json"
LISTS_FORMAT, LISTS_FORMAT_VERSION = "signature_lists", 1
WHEN = "%Y-%m-%dT%H:%M:%SZ"
# goes up when Kuebiko itself starts to recognise things differently, so a change in what is found isn't taken for a change on a site
RECOGNISER = 1
UPDATE_FIRST = "run `kuebiko update` first: it gets the public lists of signatures"


@dataclass(frozen=True)
class PublicList:
    name: str
    folder: str                     # what its folders start with
    repo: str                       # on GitHub
    branch: str
    files: tuple[str, ...]          # in the repo
    fewest: int                     # with fewer signatures than this it is a mistake, not the list
    read: Callable[[dict[str, bytes]], ReadList]       # file name -> content


def _read_webappanalyzer(files: dict[str, bytes]) -> ReadList:
    technologies = {}
    for name, content in files.items():
        if name != "categories.json":
            technologies |= json.loads(content)
    return KuebikoWebappanalyzer.read(technologies, json.loads(files["categories.json"]))


PUBLIC_LISTS = (
    PublicList(KuebikoWebappanalyzer.NAME, "webappanalyzer", "enthec/webappanalyzer", "main",
               ("src/categories.json", *(f"src/technologies/{letter}.json" for letter in "_" + string.ascii_lowercase)), 4000, _read_webappanalyzer),
    PublicList(KuebikoRecog.NAME, "recog", "rapid7/recog", "main", tuple(f"xml/{file}" for file in KuebikoRecog.FILES), 1000, KuebikoRecog.read),
    PublicList(KuebikoIcons.NAME, "nuclei-icons", "projectdiscovery/nuclei-templates", "main", (f"http/technologies/{KuebikoIcons.FILE}",), 300,
               lambda files: KuebikoIcons.read(files[KuebikoIcons.FILE].decode("utf-8", errors="replace"))),
)
UNREADABLE = (ValueError, KeyError, TypeError, AttributeError, ElementTree.ParseError)      # what a list that isn't one can raise


@dataclass(frozen=True)
class Kept:
    """One list as lists.json knows it."""
    folder: str
    version: str                    # the commit
    date: str                       # of that commit
    fetched_at: str                 # when we last looked whether there is a newer one


@dataclass
class Loaded:
    signatures: list[Signature]     # of the public lists, in the order of PUBLIC_LISTS
    own: OwnList
    used: list[ListUsed]
    fetched: datetime               # the list that wasn't looked at for the longest time
    refused: list[str] = field(default_factory=list)

    @property
    def identity(self) -> str:
        """Changes when anything that recognises software does."""
        return hashlib.sha256(json.dumps([RECOGNISER, [(one.name, one.version) for one in self.used]]).encode()).hexdigest()[:16]


def read_notes(lists_path: str | pathlib.Path) -> dict[str, Kept]:
    """Which lists are there; empty when there are none, or when lists.json can't be read: an update puts that right."""
    try:
        data = json.loads((pathlib.Path(lists_path) / LISTS_FILE).read_text())
        if (data["format"], data["format_version"]) != (LISTS_FORMAT, LISTS_FORMAT_VERSION):
            return {}
        kept = {name: Kept(**one) for name, one in data["lists"].items()}
        for one in kept.values():
            fetched(one)
        return kept
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def fetched(kept: Kept) -> datetime:
    return datetime.strptime(kept.fetched_at, WHEN).replace(tzinfo=timezone.utc)


def read_list(one: PublicList, folder: pathlib.Path) -> ReadList:
    return one.read({pathlib.PurePath(file).name: (folder / pathlib.PurePath(file).name).read_bytes() for file in one.files})


def load(lists_path: str | pathlib.Path, own_list: str | pathlib.Path) -> Loaded:
    """Every signature there is. Without the public lists there is little to recognise anything by, so that is a WrongInput."""
    notes, own = read_notes(lists_path), KuebikoOwn.read(own_list)
    missing = [one.name for one in PUBLIC_LISTS if one.name not in notes]
    if missing:
        raise WrongInput(f"there are no signatures from {', '.join(missing)} in {lists_path}: {UPDATE_FIRST}")
    signatures, used, refused = [], [], []
    for one in PUBLIC_LISTS:
        kept = notes[one.name]
        try:
            of_list = read_list(one, pathlib.Path(lists_path) / kept.folder)
        except (OSError, *UNREADABLE) as error:
            raise WrongInput(f"{one.name}'s signatures in {lists_path} can't be read ({type(error).__name__}: {error}): {UPDATE_FIRST}") from None
        signatures += of_list.signatures
        refused += [f"{one.name}: {entry}" for entry in of_list.refused]
        used.append(ListUsed(one.name, kept.version, kept.date, len(of_list.signatures)))
    used.append(ListUsed(KuebikoOwn.NAME, own.version, None, len(own.signatures)))
    return Loaded(signatures, own, used, min(fetched(notes[one.name]) for one in PUBLIC_LISTS), refused)
