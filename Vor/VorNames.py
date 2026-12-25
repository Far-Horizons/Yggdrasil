# From what the sources send to clean names in scope, each once, with everything every source said about it. The answers come from
# outside, so nothing in them is trusted: what isn't a name a host can have, or lies outside the scope, is counted and dropped.
from Vor.VorResults import Hit, Sighting
from common.domains import is_valid_domain
from common.scope import STAR, in_scope, wildcard_domains
from datetime import date


def day(text) -> str | None:
    # "2026-09-26T22:34:35Z" -> "2026-09-26"; None for anything that doesn't start with a day
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except (TypeError, ValueError):
        return None


def clean(raw: str) -> tuple[str, bool] | None:
    """The name, and whether it was a wildcard ("*.dev.example.com" is about what is below dev.example.com); None when it isn't one."""
    name = raw.strip().lower().rstrip(".")
    wildcard = name.startswith(STAR)
    while name.startswith(STAR):
        name = name.removeprefix(STAR)
    return (name, wildcard) if is_valid_domain(name) else None


class Names:
    """Collects what the sources find."""

    def __init__(self, scope: list[str], exclude: list[str] | None = None):
        self.scope, self.exclude = scope, exclude
        self.bases = set(wildcard_domains(scope, exclude))
        self.found: dict[str, dict[tuple[str, bool], Sighting]] = {}    # name -> (source, wildcard) -> what it says
        self.outside: set[str] = set()
        self.invalid: set[str] = set()

    def add(self, source: str, hit: Hit) -> bool:
        """Whether it is a name nobody gave before."""
        cleaned = clean(hit.name)
        if cleaned is None:
            self.invalid.add(hit.name)
            return False
        name, wildcard = cleaned
        if not in_scope(name, self.scope, self.exclude):
            # "*.example.com" with only "*.example.com" in scope says what the scope says already: nothing was left out
            if not (wildcard and name in self.bases):
                self.outside.add(name)
            return False
        new = name not in self.found
        self.found.setdefault(name, {}).setdefault((source, wildcard), Sighting(source, wildcard)).add(hit)
        return new

    def sightings(self) -> dict[str, list[Sighting]]:
        return {name: [seen[key] for key in sorted(seen)] for name, seen in self.found.items()}
