# Lines that point out what a scope setting does and doesn't cover, where a star is easily forgotten (step 3b). None of
# them is an error: every one of these scopes can be exactly what a program means.
from collections import Counter
from collections.abc import Iterable
from common.scope import STAR, exact_hosts, in_scope, wildcard_domains


def below_exact_hosts(names: Iterable[str], scope: list[str] | None, exclude: list[str] | None = None) -> list[str]:
    # for the names a run skipped: how many lie below an exact host of the scope, so a star would have covered them
    hosts = exact_hosts(scope, exclude)
    below = Counter()
    for name in names:
        # the nearest host above it; an excluded name was left out on purpose
        above = [host for host in hosts if name.endswith(f".{host}")]
        if above and in_scope(name, None, exclude):
            below[max(above, key=len)] += 1
    return [f"{count:,} of them {'lies' if count == 1 else 'lie'} below {host}, which covers only itself; "
            f"if the program means those too, add '{STAR}{host}' to the scope" for host, count in sorted(below.items())]


def half_closed(scope: list[str] | None, exclude: list[str] | None) -> list[str]:
    # an exclusion like "corp.example.com" closes off one name; the names below it stay in scope
    open_below = [entry for entry in exclude or [] if not entry.startswith(STAR) and in_scope(f"{STAR}{entry}", scope, exclude)]
    if not open_below:
        return []
    stars = ", ".join(f"'{STAR}{entry}'" for entry in open_below)
    return [f"Excluded without the names below: {', '.join(open_below)} (to close those off too, also exclude {stars})"]


def bare_domains(scope: list[str] | None, exclude: list[str] | None = None) -> list[str]:
    # a wildcard whose own domain isn't in scope
    missing = [domain for domain in wildcard_domains(scope, exclude) if not in_scope(domain, scope, exclude)]
    return [f"Not in scope itself, only the names below it: {', '.join(missing)}"] if missing else []


def short_scope(scope: list[str], most: int = 3) -> str:
    # for a title: a program's list of exact hosts can be long
    return ", ".join(scope[:most]) + (f" and {len(scope) - most} more" if len(scope) > most else "")
