# `kuebiko update`: getting the public lists of signatures from GitHub, through Bifrost. The only part of Kuebiko that uses the
# network, and never during a run (decision TC7): what is recognised only changes when the lists are updated.
#
# Every list is fetched whole, from one commit, read, and compared with the one we have. Only then does it take its place. When
# that fails the old one stays, and the other lists still go on.
from Bifrost.BifrostHTTP import download
from Kuebiko import KuebikoLists
from Kuebiko.KuebikoConfig import KuebikoConfig
from Kuebiko.KuebikoLists import LISTS_FILE, LISTS_FORMAT, LISTS_FORMAT_VERSION, UNREADABLE, WHEN, Kept, PublicList, fetched, read_list, read_notes
from Kuebiko.KuebikoSignatures import ReadList
from common.exit_codes import STALLED, settings_or_exit
from datetime import datetime, timedelta, timezone
import argparse
import dataclasses
import json
import os
import pathlib
import re
import shutil
import sys

COMMIT_URL = "https://api.github.com/repos/{repo}/commits/{branch}"
FILE_URL = "https://raw.githubusercontent.com/{repo}/{commit}/{file}"
COMMIT = re.compile(r"[0-9a-f]{40}")
SHRUNK = 0.7        # a list with less than this part of what it had is a mistake, more likely than a clean-up


class Refused(ValueError):
    """A list that came, and isn't what it should be."""


def update(lists_path: str | pathlib.Path, fetch=download, older_than: int | None = None, write: bool = True, now: datetime | None = None, say=print) -> bool:
    """Whether every list is up to date now. older_than: only when one of them wasn't looked at for so many days."""
    lists_path, now = pathlib.Path(lists_path), now or datetime.now(timezone.utc)
    notes = read_notes(lists_path)
    if older_than is not None and all(one.name in notes and now - fetched(notes[one.name]) < timedelta(days=older_than) for one in KuebikoLists.PUBLIC_LISTS):
        say(f"the lists are less than {older_than} days old: nothing to do")
        return True
    fresh, worked = dict(notes), True
    for one in KuebikoLists.PUBLIC_LISTS:
        try:
            fresh[one.name], said = update_one(one, notes.get(one.name), lists_path, fetch, write, now)
            say(f"{one.name}: {said}")
        except (OSError, Refused) as error:         # DownloadFailed is an OSError
            worked = False
            say(f"{one.name}: not updated: {error}" + ("; the one we have stays" if one.name in notes else ""))
    if write and fresh:
        write_notes(lists_path, fresh)
        clean_up(lists_path, {kept.folder for kept in (*notes.values(), *fresh.values())})
    return worked


def update_one(one: PublicList, had: Kept | None, lists_path: pathlib.Path, fetch, write: bool, now: datetime) -> tuple[Kept, str]:
    commit, date = newest(one, fetch)
    kept = Kept(f"{one.folder}-{commit[:12]}", commit, date, now.strftime(WHEN))
    old = readable(one, lists_path / had.folder) if had is not None else None
    if old is not None and had.version == commit:
        return dataclasses.replace(kept, folder=had.folder), f"no newer version than {had.date} ({len(old.signatures):,} signatures)"

    files = {pathlib.PurePath(file).name: fetch(FILE_URL.format(repo=one.repo, commit=commit, file=file)) for file in one.files}
    try:
        new = one.read(files)
    except UNREADABLE as error:
        raise Refused(f"what came isn't its list ({type(error).__name__}: {error})") from None
    count, before = len(new.signatures), len(old.signatures) if old is not None else 0
    if count < one.fewest or count < before * SHRUNK:
        raise Refused(f"it has only {count:,} signatures" + (f", and had {before:,}" if before else ""))
    if write:
        put_in_place(lists_path / kept.folder, files)
    return kept, f"{'version of' if write else 'there is a version of'} {date}: {difference(old, new)}" + (f"; {len(new.refused):,} entries couldn't be read" if new.refused else "")


def newest(one: PublicList, fetch) -> tuple[str, str]:
    # one commit for all of a list's files: between two downloads somebody may change them
    try:
        said = json.loads(fetch(COMMIT_URL.format(repo=one.repo, branch=one.branch)))
        commit, date = said["sha"], said["commit"]["committer"]["date"][:10]
    except (ValueError, KeyError, TypeError) as error:
        raise Refused(f"GitHub didn't say which version is the newest ({type(error).__name__})") from None
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        raise Refused("GitHub didn't say which version is the newest")
    return commit, date


def readable(one: PublicList, folder: pathlib.Path) -> ReadList | None:
    try:
        return read_list(one, folder)
    except (OSError, *UNREADABLE):
        return None


def difference(old: ReadList | None, new: ReadList) -> str:
    text = f"{len(new.signatures):,} signatures"
    if old is None:
        return text
    before, after = {one.product for one in old.signatures}, {one.product for one in new.signatures}
    changed = len(set(new.signatures) - set(old.signatures)) - len(after - before)
    return f"{text} ({len(after - before):,} products new, {len(before - after):,} gone, {max(changed, 0):,} signatures changed)"


def put_in_place(folder: pathlib.Path, files: dict[str, bytes]) -> None:
    half = folder.with_name(folder.name + ".new")
    shutil.rmtree(half, ignore_errors=True)         # of an update that was killed
    half.mkdir(parents=True)
    for name, content in files.items():
        (half / name).write_bytes(content)
    shutil.rmtree(folder, ignore_errors=True)       # it was there and couldn't be read
    half.rename(folder)


def write_notes(lists_path: pathlib.Path, notes: dict[str, Kept]) -> None:
    lists_path.mkdir(parents=True, exist_ok=True)
    half = lists_path / (LISTS_FILE + ".new")
    half.write_text(json.dumps({"format": LISTS_FORMAT, "format_version": LISTS_FORMAT_VERSION, "lists": {name: dataclasses.asdict(kept) for name, kept in notes.items()}}, indent=2) + "\n")
    os.replace(half, lists_path / LISTS_FILE)


def clean_up(lists_path: pathlib.Path, keep: set[str]) -> None:
    # older versions. The one before stays: a run may be reading it. Only what an update made is ever removed
    for one in KuebikoLists.PUBLIC_LISTS:
        for folder in lists_path.glob(f"{one.folder}-*"):
            if folder.name not in keep and re.fullmatch(re.escape(one.folder) + r"-[0-9a-f]{12}(\.new)?", folder.name):
                shutil.rmtree(folder, ignore_errors=True)


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="kuebiko update", description="Get the newest public lists of signatures from GitHub: webappanalyzer, Recog and nuclei's icons. Nothing about a target goes along")
    parser.add_argument("--check", action="store_true", help="only say what is new; replace nothing")
    parser.add_argument("--older-than", type=int, metavar="DAYS", help="only when it was longer ago than this (Skuld uses it)")
    parser.add_argument("--lists-path", metavar="FOLDER", help="where the lists go (default Kuebiko/lists)")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default kuebiko_config.json")
    args = parser.parse_args(argv)
    if args.older_than is not None and args.older_than < 1:
        parser.error("--older-than needs to be at least 1")
    config = settings_or_exit("kuebiko update", lambda: KuebikoConfig.from_json(args.cfg_path, {"lists_path": args.lists_path} if args.lists_path else None))
    if not update(config.lists_path, older_than=args.older_than, write=not args.check):
        sys.exit(STALLED)       # not everything came; what did is in place
