# From a scope to the domains the sources are asked about: every wildcard entry's own domain, the broadest only, since an answer
# about example.com also has what is below dev.example.com. An exact host isn't asked about: it is one name, and known.
# The entry's domain and not the registrable one above it: with scope *.dev.example.com, the rest of example.com is none of ours.
from common.scope import at_or_below, wildcard_domains


def questions_for(scope: list[str], exclude: list[str] | None = None) -> list[str]:
    domains = sorted(set(wildcard_domains(scope, exclude)), key=lambda domain: (domain.count("."), domain))
    questions = []
    for domain in domains:      # the shortest first, so a broader one is there before what lies below it
        if not at_or_below(domain, questions):
            questions.append(domain)
    return sorted(questions)
