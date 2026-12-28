# Kuebiko's files, except the pages (KuebikoPages): reading Muninn's web.json, and writing technologies.json. The formats and their versions
# are described in the vault (KuebikoIO).
from Kuebiko.KuebikoResults import Input, KuebikoResult, WebSite
from common.exit_codes import WrongInput
from common.files import write_json
from datetime import datetime, timezone
import dataclasses
import json
import pathlib

# Kuebiko's own number: it imports nothing from Muninn. A test in the root tests/ checks it still covers what Muninn writes
WEB_FORMAT, READS_WEB_UP_TO = "web", 2
TECHNOLOGIES_FORMAT, TECHNOLOGIES_FORMAT_VERSION = "technologies", 1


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
                 str(pages) if pages is not None and pages.is_file() else None, with_fulla=version >= 2)


def site_of(site: dict) -> WebSite:
    icon, certificate = site.get("favicon") or {}, site.get("certificate") or {}
    return WebSite(name=site["name"], asked=site["url"], url=site["final_url"] or site["url"], status=site["status"], firewall=site["firewall"],
                   headers=tuple((name.lower(), value) for name, value in site["headers"].items()), cookies=tuple(site["cookies"]), title=site["title"], page=site["page"],
                   icon_md5=icon.get("md5"), icon_mmh3=icon.get("mmh3"),       # md5: since 2026-12-26
                   subject=certificate.get("subject") or None, issuer=certificate.get("issuer") or None)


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
                  "silent": result.input.silent, "out_of_scope": result.out_of_scope, "pages": result.pages},
        "signatures": result.signatures, "lists": [dataclasses.asdict(one) for one in result.lists],
        "summary": summary(result),
        "sites": [dataclasses.asdict(site) for site in sorted(result.sites, key=lambda site: (site.name, site.url))],
    }


def write_result(result: KuebikoResult, path: str | pathlib.Path | None) -> None:
    write_json(path, result_to_dict(result))
