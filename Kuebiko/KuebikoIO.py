# Kuebiko's files: reading Muninn's web.json and the pages it kept, and writing technologies.json. The formats and their versions
# are described in the vault (KuebikoIO).
from Kuebiko.KuebikoResults import Input, KuebikoResult, WebSite
from common.exit_codes import WrongInput
from datetime import datetime, timezone
import dataclasses
import json
import os
import pathlib
import zipfile
import zlib

# Kuebiko's own number: it imports nothing from Muninn. A test in the root tests/ checks it still covers what Muninn writes
WEB_FORMAT, READS_WEB_UP_TO = "web", 1
TECHNOLOGIES_FORMAT, TECHNOLOGIES_FORMAT_VERSION = "technologies", 1
MOST_OF_A_PAGE = 16 * 1024 * 1024       # far above what Muninn keeps: only a damaged or made-up file has more


def read_web(path: str | pathlib.Path) -> Input:
    path = pathlib.Path(path)
    try:
        data = json.loads(path.read_text())
    except ValueError as error:
        raise WrongInput(f"{path} isn't valid JSON ({error}); Kuebiko reads the web.json Muninn writes") from None
    if not isinstance(data, dict) or data.get("format") != WEB_FORMAT or not isinstance(data.get("sites"), list):
        raise WrongInput(f"{path} isn't a web.json, which Muninn writes")
    version = data.get("format_version")
    if type(version) is not int or not 1 <= version <= READS_WEB_UP_TO:
        raise WrongInput(f"{path} has web.json format version {version!r}; this Kuebiko reads up to version {READS_WEB_UP_TO}")
    try:
        sites = [site_of(site) for site in data["sites"] if site["status"] is not None]
        kept = data.get("pages_file")
        # next to it, whatever the file says: a name with a folder in it could be any zip file on this machine
        pages = path.with_name(pathlib.PurePath(kept).name) if kept else None
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise WrongInput(f"{path} isn't shaped like a web.json ({type(error).__name__}: {error})") from None
    return Input(str(path), sites, data.get("generated_at"), bool(data.get("complete", True)), len(data["sites"]) - len(sites),
                 str(pages) if pages is not None and pages.is_file() else None)


def site_of(site: dict) -> WebSite:
    icon, certificate = site.get("favicon") or {}, site.get("certificate") or {}
    return WebSite(name=site["name"], asked=site["url"], url=site["final_url"] or site["url"], status=site["status"], firewall=site["firewall"],
                   headers=tuple((name.lower(), value) for name, value in site["headers"].items()), cookies=tuple(site["cookies"]), title=site["title"], page=site["page"],
                   icon_md5=icon.get("md5"), icon_mmh3=icon.get("mmh3"),       # md5: since 2026-12-26
                   subject=certificate.get("subject") or None, issuer=certificate.get("issuer") or None)


class Pages:
    """The pages Muninn kept, by the name a site has for its page."""

    def __init__(self, path: str | None):
        self._zip = None
        if path is not None:
            try:
                self._zip = zipfile.ZipFile(path)
            except (zipfile.BadZipFile, OSError) as error:
                raise WrongInput(f"{path}, with the pages, can't be read: {error}") from None

    def read(self, name: str) -> bytes | None:
        """None: it isn't there, or it is damaged."""
        if self._zip is None:
            return None
        try:
            with self._zip.open(name) as page:
                return page.read(MOST_OF_A_PAGE)
        except (KeyError, zipfile.BadZipFile, zlib.error, OSError, EOFError, NotImplementedError, RuntimeError):
            return None

    def close(self) -> None:
        if self._zip is not None:
            self._zip.close()


def summary(result: KuebikoResult) -> dict[str, int]:
    shown = [{product.name for product in site.products if product.shown} for site in result.sites]
    return {"sites": len(result.sites), "recognised": sum(bool(names) for names in shown), "products": len(set().union(*shown)),
            "with_version": len({product.name for site in result.sites for product in site.products if product.shown and product.versions})}


def result_to_dict(result: KuebikoResult) -> dict:
    return {
        "format": TECHNOLOGIES_FORMAT, "format_version": TECHNOLOGIES_FORMAT_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "complete": result.complete, "stop_reason": result.stop_reason, "unchecked": result.unchecked,
        "input": {"path": result.input.path, "format": WEB_FORMAT, "generated_at": result.input.generated_at, "complete": result.input.complete,
                  "silent": result.input.silent, "out_of_scope": result.out_of_scope, "pages": result.input.pages_path is not None},
        "signatures": result.signatures, "lists": [dataclasses.asdict(one) for one in result.lists],
        "summary": summary(result),
        "sites": [dataclasses.asdict(site) for site in sorted(result.sites, key=lambda site: (site.name, site.url))],
    }


def write_result(result: KuebikoResult, path: str | pathlib.Path | None) -> None:
    if path is None:
        return
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    half = path.with_name(path.name + ".new")
    half.write_text(json.dumps(result_to_dict(result), indent=2, ensure_ascii=False) + "\n", errors="replace")
    os.replace(half, path)      # in one go, so there is never half a file under this name
