# From a scope to the domains the sources are asked about: every wildcard entry's own domain, the broadest only, since an answer
# about example.com also has what is below dev.example.com. An exact host isn't asked about: it is one name, and known.
# The entry's domain and not the registrable one above it: with scope *.dev.example.com, the rest of example.com is none of ours.
from common.scope import at_or_below, covers, entry_domain, wildcard_domains


def questions_for(scope: list[str], exclude: list[str] | None = None) -> list[str]:
    domains = sorted(set(wildcard_domains(scope, exclude)), key=lambda domain: (domain.count("."), domain))
    questions = []
    for domain in domains:      # the shortest first, so a broader one is there before what lies below it
        if not at_or_below(domain, questions):
            questions.append(domain)
    return sorted(questions)


def more_in_scope(domain: str, before: tuple[list[str], list[str]], now: tuple[list[str], list[str]]) -> bool:
    # whether a name about this domain can be in scope now that wasn't: an entry was added, or an exclusion is gone. Names that were
    # out of scope were left out, and a source that goes on from its last place never gives those again.
    # before, now: the scope and the exclusions
    def about(entry: str) -> bool:
        # of the domain itself or something below it, or of everything around it
        return at_or_below(entry_domain(entry), [domain]) or covers(entry, f"x.{domain}")
    (scope, exclude), (new_scope, new_exclude) = before, now
    return (any(about(entry) and not any(covers(old, entry) for old in scope) for entry in new_scope)
            or any(about(entry) and not any(covers(new, entry) for new in new_exclude) for entry in exclude))
