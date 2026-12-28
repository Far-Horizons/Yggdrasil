# Checking the path scope of a target file or a module's config (path_scope and path_exclude), so that it is cleaned and checked the same
# way everywhere. As scope_settings does for the domain scope.
from common.domains import is_valid_domain
from common.path_scope import EVERY_SITE, decoded, split_path_entry
from common.scope import STAR, clean_scope_entry, covers, entry_domain, is_excluded
import re

SCHEME_RE = re.compile(r"https?://", re.IGNORECASE)


def clean_path_entry(setting: str, entry) -> str:
    """" https://Shop.example.com/api/* " -> "shop.example.com/api": as a program page writes it, and as it is compared."""
    if not isinstance(entry, str):
        raise ValueError(f"{setting}: {entry!r} isn't a text")
    text = SCHEME_RE.sub("", entry.strip(), count=1)
    site, path = split_path_entry(text)
    site = clean_scope_entry(site)
    if site != EVERY_SITE and not is_valid_domain(entry_domain(site)):
        raise ValueError(f"{setting}: {entry!r} has to begin with a site: a name, '*.example.com', or '*' for every site in scope (without a port)")
    if not path:
        raise ValueError(f"{setting}: {entry!r} has no path. A whole site is a matter of the domain scope; a path looks like {site}/contact")
    return site + clean_path(setting, path)


def clean_path(setting: str, path) -> str:
    """"/api/", "/api/*" and "/api" are the same: a path always covers what is below it (decision PA1)."""
    if not isinstance(path, str) or not path.strip().startswith("/"):
        raise ValueError(f"{setting}: {path!r} isn't a path; it begins with a slash, like \"/contact\"")
    path = path.strip()
    if "?" in path or "#" in path:
        raise ValueError(f"{setting}: {path!r} has a ? or a # in it, and only the path itself is looked at. Leave out what is behind it, if all of the page is meant")
    path = re.sub("/+", "/", decoded(path).replace("\\", "/"))
    path = re.sub(r"\*+", "*", path)
    if {".", ".."} & set(path.split("/")):
        raise ValueError(f"{setting}: {path!r} has a . or .. in it; write the path it leads to")
    while path != "/" and path.endswith(("/", "/*")):
        path = path.removesuffix("*").rstrip("/") or "/"
    return path


def clean_path_entries(setting: str, entries, excluding: bool = False) -> list[str]:
    if not isinstance(entries, list):
        raise ValueError(f"{setting} ({entries!r}) must be a list")
    cleaned = list(dict.fromkeys(clean_path_entry(setting, entry) for entry in entries))
    whole = [entry for entry in cleaned if excluding and split_path_entry(entry)[1] == "/"]
    if whole:
        raise ValueError(f"{setting}: {', '.join(whole)} closes off everything; to leave out a whole site, exclude its name from the scope")
    return cleaned


def check_path_settings(config) -> None:
    """The path_scope and path_exclude of a module's config: cleaned, and each about a site in its scope."""
    for setting in ("path_scope", "path_exclude"):
        entries = getattr(config, setting)
        if entries is None:
            continue
        if config.scope is None:
            raise ValueError(f"{setting} needs a scope to say something about")
        cleaned = clean_path_entries(setting, entries, excluding=setting == "path_exclude")
        check_path_sites(setting, cleaned, config.scope, config.scope_exclude)
        setattr(config, setting, cleaned)


def reaches(site: str, scope: list[str], exclude: list[str] | None) -> bool:
    """Whether a path rule for this site is about anything in the domain scope."""
    if site == EVERY_SITE:
        return True
    return not is_excluded(site, exclude) and any(covers(entry, site) or site.startswith(STAR) and covers(site, entry) for entry in scope)


def check_path_sites(setting: str, entries: list[str], scope: list[str], exclude: list[str] | None) -> None:
    # a rule about a site that isn't in scope does nothing, so it is a typo: and the page it was meant for stays open
    lost = [entry for entry in entries if not reaches(split_path_entry(entry)[0], scope, exclude)]
    if lost:
        raise ValueError(f"{setting}: {', '.join(lost)} is about a site that isn't in scope ({', '.join(scope)}), so it does nothing")
