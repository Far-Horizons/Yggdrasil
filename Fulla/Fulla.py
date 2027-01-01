# Running Fulla: `fulla show NAME` says which copies there are, `fulla delete NAME` deletes some of them. What it says about the copies goes to
# stdout, everything else to stderr. The collection itself, which other modules use, is FullaCollection.
from Fulla import FullaCLI
from Fulla.FullaCollection import Collection
from Fulla.FullaConfig import FullaConfig
from Fulla.FullaCopy import ANSWER
from Fulla.FullaDelete import Amount, Choice, amount, chosen, delete, older_than
from Fulla.FullaIndex import TROUBLE, Unusable
from Fulla.FullaList import as_time
from common import exit_codes
from common.exit_codes import settings_or_exit, usage_error
from common.text import safe
import sys


def say(text: str, file=None) -> None:
    # an address can hold what a target made of it
    print(safe(text), file=file)


def in_mb(space: int) -> str:
    return f"{space / 1_000_000:,.1f} MB"


def counted(many: int, what: str, more: str | None = None) -> str:
    return f"{many:,} {what if many == 1 else more or what + 's'}"


def in_words(there: Amount) -> str:
    return f"{counted(there.copies, 'copy', 'copies')} and {counted(there.bodies, 'different body', 'different bodies')}, {in_mb(there.space)}"


def show(copies: Collection, site: str | None) -> None:
    where, values = chosen(copies, Choice(site=site))
    if site is None:
        for row in copies.index.ask("SELECT site, count(*) AS many, min(fetched_at) AS first, max(fetched_at) AS last FROM copies GROUP BY site ORDER BY site"):
            say(f"{row['site'] or '(no name)'}  {counted(row['many'], 'copy', 'copies')}  {as_time(row['first'])[:16]} to {as_time(row['last'])[:16]}")
    else:
        for copy in copies.index.find(where, *values, order="site, url, number"):
            say(f"{copy.number}  {as_time(copy.fetched_at)[:19]}  {copy.status if copy.status is not None else copy.error or 'no answer'}  {copy.method} {copy.url}  {counted(copy.size, 'byte')}{'' if copy.whole else ' (not kept)'}{'' if copy.kind == ANSWER else f' ({copy.kind})'}")
    say(in_words(amount(copies, Choice(site=site))), file=sys.stderr)


def run_delete(copies: Collection, choice: Choice, sure: bool) -> None:
    there = amount(copies, choice)
    if not there.copies:
        say("there is nothing to delete", file=sys.stderr)
        return
    if not sure:
        say(f"This deletes {in_words(there)}, from {copies.folder}. It can't be undone.", file=sys.stderr)
        if not agreed():
            say("nothing was deleted", file=sys.stderr)
            return
    say(f"deleted {in_words(delete(copies, choice))}")
    say(f"Only copies were deleted. What was made of them is still there: Eidolon's pictures and the pages in older run folders ({copies.folder.parent / 'runs'}), and what the store knows", file=sys.stderr)


def agreed() -> bool:
    if not sys.stdin.isatty():
        usage_error("fulla", "there is nobody to ask whether this is right; --yes deletes without asking")
    print("Delete them? Type yes: ", end="", file=sys.stderr, flush=True)
    return sys.stdin.readline().strip().lower() == "yes"


def main() -> None:
    args = FullaCLI.parse_args()
    config: FullaConfig = settings_or_exit("fulla", lambda: FullaCLI.build_config(args))
    folder = settings_or_exit("fulla", lambda: FullaCLI.folder_of(args))
    try:
        with Collection(folder, create=False) as copies:
            if args.command == "show":
                show(copies, args.site)
            else:
                run_delete(copies, Choice(None if args.expire_days is None else older_than(config.expire_days), args.site), args.yes)
    except (Unusable, *TROUBLE) as error:
        usage_error("fulla", error)
    except KeyboardInterrupt:
        sys.exit(exit_codes.STOPPED)


if __name__ == "__main__":
    main()
