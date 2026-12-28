# Eidolon's files, except the pictures: reading Muninn's web.json, and writing looks.json. The formats and their versions are described
# in the vault (EidolonIO).
from Eidolon.EidolonResults import EidolonResult, Input, Look, NotGot, Place
from common.exit_codes import WrongInput
from common.files import write_json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit
import dataclasses
import json
import pathlib

# Eidolon's own number: it imports nothing from Muninn. A test in the root tests/ checks it still covers what Muninn writes
WEB_FORMAT, READS_WEB_UP_TO = "web", 2
LOOKS_FORMAT, LOOKS_FORMAT_VERSION = "looks", 1


def read_places(path: str | pathlib.Path) -> Input:
    """Every place where a page came from, once, however many addresses end there. An answer that only sends on to somewhere that wasn't
    read has no page."""
    try:
        data = json.loads(pathlib.Path(path).read_text())
    except ValueError as error:
        raise WrongInput(f"{path} isn't valid JSON ({error}); Eidolon reads the web.json Muninn writes") from None
    if not isinstance(data, dict) or data.get("format") != WEB_FORMAT or not isinstance(data.get("sites"), list):
        raise WrongInput(f"{path} isn't a web.json, which Muninn writes")
    version = data.get("format_version")
    if type(version) is not int or not 1 <= version <= READS_WEB_UP_TO:
        raise WrongInput(f"{path} has web.json format version {version!r}; this Eidolon reads up to version {READS_WEB_UP_TO}")
    try:
        sites = [site for site in data["sites"] if site["status"] is not None and site["redirect"] is None]
        answers: dict[str, list[dict]] = {}
        for site in sites:
            answers.setdefault(site["final_url"] or site["url"], []).append(site)
        places = [place_of(url, of_url) for url, of_url in sorted(answers.items())]
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise WrongInput(f"{path} isn't shaped like a web.json ({type(error).__name__}: {error})") from None
    return Input(str(path), places, data.get("generated_at"), bool(data.get("complete", True)), len(data["sites"]) - len(sites))


def place_of(url: str, answers: list[dict]) -> Place:
    # a firewall may have answered one of them and the site itself another: the site's own counts
    best = next((answer for answer in answers if answer["firewall"] is None), answers[0])
    return Place(url, (urlsplit(url).hostname or best["name"]).lower(), best["status"], best["title"], best["firewall"], best["address"], tuple(sorted({answer["url"] for answer in answers})))


@dataclass(frozen=True)
class Previous:
    """What the run before knew, for going on from."""
    looks: dict[str, Look] = field(default_factory=dict)        # by the place's address
    pictures: pathlib.Path | None = None                        # the folder with its pictures
    model: str | None = None                                    # what made its fingerprints


def read_previous(path: str | pathlib.Path | None) -> Previous:
    """An earlier looks.json. None: there is no run before."""
    if path is None:
        return Previous()
    path = pathlib.Path(path)
    try:
        data = json.loads(path.read_text())
    except ValueError as error:
        raise WrongInput(f"{path} isn't valid JSON ({error}); --previous takes a looks.json") from None
    if not isinstance(data, dict) or data.get("format") != LOOKS_FORMAT or not isinstance(data.get("sites"), list):
        raise WrongInput(f"{path} isn't a looks.json, which is what --previous takes")
    version = data.get("format_version")
    if type(version) is not int or not 1 <= version <= LOOKS_FORMAT_VERSION:
        raise WrongInput(f"{path} has looks.json format version {version!r}; this Eidolon reads up to version {LOOKS_FORMAT_VERSION}")
    known = {one.name for one in dataclasses.fields(Look)}
    try:
        looks = {site["url"]: Look(**{name: value for name, value in site.items() if name in known} | {"missing": [NotGot(**one) for one in site["missing"]]}) for site in data["sites"]}
        folder = data.get("pictures_folder")
        # next to it, whatever the file says: a name with a folder in it could be any folder on this machine
        pictures = path.with_name(pathlib.PurePath(folder).name) if folder else None
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise WrongInput(f"{path} isn't shaped like a looks.json ({type(error).__name__}: {error})") from None
    return Previous(looks, pictures, data.get("model"))


def summary(result: EidolonResult) -> dict[str, int]:
    return {"places": len(result.looks), "visited": sum(look.visited for look in result.looks), "pictures": sum(look.picture is not None for look in result.looks),
            "incomplete": sum(bool(look.marks) for look in result.looks), "without_page": sum(look.visited and look.status is None for look in result.looks)}


def result_to_dict(result: EidolonResult) -> dict:
    return {
        "format": LOOKS_FORMAT, "format_version": LOOKS_FORMAT_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "complete": result.complete, "stop_reason": result.stop_reason, "unchecked": result.unchecked,
        "input": {"path": result.input.path, "format": WEB_FORMAT, "generated_at": result.input.generated_at, "complete": result.input.complete, "without_page": result.input.without_page,
                  "out_of_scope": result.out_of_scope},
        "summary": summary(result), "copies_file": result.copies_file, "pictures_folder": result.pictures_folder, "model": result.model, "same_look": result.same_look,
        "sites": [dataclasses.asdict(look) for look in sorted(result.looks, key=lambda look: (look.name, look.url))],
    }


def write_result(result: EidolonResult, path: str | pathlib.Path | None) -> None:
    write_json(path, result_to_dict(result))
