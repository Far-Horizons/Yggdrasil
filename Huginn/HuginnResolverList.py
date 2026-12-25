# The list of public resolvers that the pool is made from (HuginnResolverPool): reading it, and `huginn update`, which gets a new one.
# A public list goes stale quickly. It is fetched, checked, and only then put in place: when that fails the old one stays.
#
# A list that comes back the same keeps its old file date, so the warning about an old list stays true: a source that nobody
# updates any more looks fresh otherwise.
from Bifrost.BifrostDownload import download
from Huginn.HuginnConfig import DEFAULT_LIST, HuginnConfig, check_resolvers_url
from common.exit_codes import STALLED, settings_or_exit
from common.files import whole_file
from datetime import datetime, timedelta, timezone
import argparse
import ipaddress
import json
import os
import pathlib
import sys
import time

FEWEST = 500                        # a list with fewer resolvers than this is a mistake (or a login page), not a list
WHEN = "%Y-%m-%dT%H:%M:%SZ"


# --- reading one ---

def addresses_in(text: str) -> tuple[list[str], int]:
    # one IP address per line (IPv4 or IPv6), the format of the common public lists; blank lines and # comments are
    # allowed. Returns the addresses (in the list's order, each once) and how many lines were skipped because they weren't one
    found: dict[str, None] = {}      # a dictionary to look up in, so a list of tens of thousands stays fast
    skipped = 0
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            found[str(ipaddress.ip_address(line))] = None
        except ValueError:
            skipped += 1
    return list(found), skipped


def load_resolver_list(path: str | pathlib.Path) -> tuple[list[str], int]:
    return addresses_in(pathlib.Path(path).read_text())


def file_age_days(path: str | pathlib.Path, now: float | None = None) -> float:
    # how many days ago the file was last changed
    now = now if now is not None else time.time()
    return (now - os.path.getmtime(path)) / 86_400


# --- getting a new one ---

def notes_of(path: pathlib.Path) -> pathlib.Path:
    # when it was last fetched, and from where
    return path.with_name(path.name + ".json")


def is_fresh(path: pathlib.Path, url: str, days: int, now: datetime) -> bool:
    if not path.is_file():
        return False
    try:
        notes = json.loads(notes_of(path).read_text())
        return notes["url"] == url and now - datetime.strptime(notes["fetched_at"], WHEN).replace(tzinfo=timezone.utc) < timedelta(days=days)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def update(path: str | pathlib.Path, url: str, fetch=download, older_than: int | None = None, now: datetime | None = None, say=print) -> bool:
    """Whether the list is up to date now. older_than: only when it was fetched at least so many days ago, or from somewhere else."""
    path, now = pathlib.Path(path), now or datetime.now(timezone.utc)
    if older_than is not None and is_fresh(path, url, older_than, now):
        say(f"the resolver list is less than {older_than} days old: nothing to do")
        return True
    try:
        new, _ = addresses_in(fetch(url).decode("utf-8", errors="replace"))
    except OSError as error:            # DownloadFailed is one
        say(f"not updated: {url} couldn't be fetched: {error}")
        return False
    if len(new) < FEWEST:
        say(f"not updated: {url} gave {len(new):,} resolvers, too few to be the real list")
        return False
    old = load_resolver_list(path)[0] if path.is_file() else []
    if set(new) == set(old):
        since = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
        said = f"the resolver list is still the same {len(new):,} resolvers as on {since}: its source may not be kept up any more"
    else:
        with whole_file(path) as file:      # in one go: a run never reads half a list
            file.write("\n".join(new) + "\n")
        said = f"new resolver list: {len(new):,} resolvers ({len(set(new) - set(old)):,} new, {len(set(old) - set(new)):,} gone)"
    notes_of(path).write_text(json.dumps({"fetched_at": now.strftime(WHEN), "url": url}) + "\n")
    say(said)
    return True


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="huginn update", description="Get a new list of public resolvers, for the pool (--resolvers-path). Nothing about a target goes along")
    parser.add_argument("--resolvers-path", metavar="FILE", help="where the list goes (default resolvers_path in the config file, or else the repo's targets/resolvers.txt, where Skuld looks for it)")
    parser.add_argument("--resolvers-url", metavar="URL", help="where it comes from (default public-dns.info's list)")
    parser.add_argument("--older-than", type=int, metavar="DAYS", help="only when it was longer ago than this (Skuld uses it)")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default huginn_config.json")
    args = parser.parse_args(argv)
    if args.older_than is not None and args.older_than < 1:
        parser.error("--older-than needs to be at least 1")

    def settings() -> tuple:
        # not a whole HuginnConfig: that wants the list to be there already
        own = HuginnConfig.settings_in(args.cfg_path)
        url = args.resolvers_url or own.get("resolvers_url", HuginnConfig.resolvers_url)
        check_resolvers_url(url)
        return args.resolvers_path or own.get("resolvers_path") or DEFAULT_LIST, url
    path, url = settings_or_exit("huginn update", settings)
    if not update(path, url, older_than=args.older_than):
        sys.exit(STALLED)               # the old one, if there is one, stays
