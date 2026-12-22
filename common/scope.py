# A scope entry is written the way a program page writes it, and covers what it says (decisions EH1, EH2):
#   "*.example.com"  every name below example.com, at any depth, but not example.com itself
#   "example.com"    only that one name (an "exact host")
# Exclusions follow the same rule (EH3): to close off a whole part, exclude both "corp.example.com" and "*.corp.example.com".
#
# Every function here also takes a "*.name" where it takes a name: it stands for everything below that name, so
# in_scope("*.dev.example.com", ...) asks whether names below dev.example.com are in scope, which dev.example.com itself
# may not be. That is the question to ask before probing for a wildcard.
STAR = "*."


def clean_scope_entry(entry: str) -> str:
    # so entries can be pasted as written on a program page: " *.Example.com. " -> "*.example.com"
    return entry.strip().lower().rstrip(".")


def entry_domain(entry: str) -> str:
    # the domain an entry is about, whichever kind it is: "*.example.com" and "example.com" -> "example.com"
    return entry.removeprefix(STAR)


def covers(entry: str, name: str) -> bool:
    # entry[1:] keeps the dot: "*.example.com" covers names ending in ".example.com", so not "badexample.com"
    return name == entry or (entry.startswith(STAR) and name.endswith(entry[1:]))


def scope_apex(name: str, scope: list[str]) -> str | None:
    # the domain of the broadest scope entry that covers name: the point above which nothing is in scope through it
    matches = [entry_domain(entry) for entry in scope if covers(entry, name)]
    if not matches:
        return None
    return min(matches, key=len)


def is_excluded(name: str, exclude: list[str] | None) -> bool:
    return exclude is not None and any(covers(entry, name) for entry in exclude)


def in_scope(name: str, scope: list[str] | None = None, exclude: list[str] | None = None) -> bool:
    # scope None means no scope was given: only the exclusions count
    if is_excluded(name, exclude):
        return False
    return scope is None or scope_apex(name, scope) is not None


def at_or_below(name: str, scope: list[str]) -> bool:
    # whether name is the domain of a scope entry or anywhere below it. Not a question about scope but about ownership:
    # whoever has example.com also decides about everything below it, whether or not a program lets us touch that
    return any(name == domain or name.endswith(f".{domain}") for domain in map(entry_domain, scope))


def exact_hosts(scope: list[str] | None, exclude: list[str] | None = None) -> list[str]:
    # the names a scope lists one by one: known names, whatever file of names a run gets (decision EH4)
    return [entry for entry in scope or [] if not entry.startswith(STAR) and not is_excluded(entry, exclude)]


def wildcard_domains(scope: list[str] | None, exclude: list[str] | None = None) -> list[str]:
    # the domains a scope opens to guessing: "*.example.com" -> "example.com" (decision EX1)
    return [entry_domain(entry) for entry in scope or [] if entry.startswith(STAR) and not is_excluded(entry, exclude)]
