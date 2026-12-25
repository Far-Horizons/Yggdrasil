from Proteus.ProteusConfig import ProteusConfig
from common.domains import PUNYCODE_PREFIX, Domain, is_valid_domain, parse_domain
from common.scope import exact_hosts, in_scope, wildcard_domains
from collections import Counter
from collections.abc import Iterable
import dataclasses

def parse_base(name: str, scope: list[str] | None) -> Domain:
    # a name that isn't in scope itself, but has names below it that are: parsed like any name in scope, by way of one below it,
    # with that name's own label taken off again
    below = parse_domain(f"x.{name}", scope=scope)
    assert below is not None, f"{name} has nothing below it in scope"
    return dataclasses.replace(below, labels=below.labels[1:])


class ProteusHarvester:
    def __init__(self, config: ProteusConfig):
        self.config = config
        self.seen_domains: set[str] = set()
        self.harvested_words: Counter = Counter()
        self.other_words: Counter = Counter()       # of names that only give their words (harvest_words): they come after those
        self.malformed: list[str] = []              # what isn't a name at all
        self.harvested_domains: set[str] = set()
        # names that aren't in scope themselves, but have names below them that are (example.com, with scope *.example.com):
        # guesses are built on them, they are never looked up
        self.bases: set[str] = set()

    def harvest(self, known_domains: Iterable[str]) -> None:
        for domain in known_domains:
            domain = domain.strip().lower().rstrip(".")
            # reject malformed or seen domains
            if not is_valid_domain(domain):
                self.malformed.append(domain)
                continue
            if domain in self.seen_domains:
                continue
            self.seen_domains.add(domain)
            # None for names outside the scope, excluded names, and names without a registrable domain
            parsed = parse_domain(domain, scope=self.config.scope, exclude=self.config.scope_exclude)
            registrable = parse_domain(domain)
            if registrable is None or (parsed is None and not self._below_in_scope(domain)):
                continue

            # Add the (sub)domain words to the counter. Words come from the name as the public suffix list splits it,
            # so they are the same with or without a scope: with scope teapot491.messwithdns.com, "messwithdns" is still a word.
            # That is safe: words only end up below the apex, so a word from above the scope can't take a name out of it.
            self._count_words(registrable, self.harvested_words)

            # Add the domain and every parent of it down from the apex
            if parsed is None:
                parsed = parse_base(domain, self.config.scope)      # not in scope itself, but its parents can be
            for i in range(len(parsed.labels)+1):
                self._add(".".join((*parsed.labels[i:], parsed.apex)))

    def harvest_words(self, names: Iterable[str]) -> int:
        # only the words of these names, by the same rules (Vor's decision CO10): names an outside source knows say how this
        # target calls things, but many don't exist any more, and guessing on every one would grow with their square.
        # Returns how many were used. Call it after harvest(): a name it had already isn't counted twice
        used = set()
        for name in names:
            name = name.strip().lower().rstrip(".")
            if not is_valid_domain(name) or name in self.seen_domains or name in used:
                continue
            registrable = parse_domain(name)
            if registrable is None or (not in_scope(name, self.config.scope, self.config.scope_exclude) and not self._below_in_scope(name)):
                continue
            used.add(name)
            self._count_words(registrable, self.other_words)
        return len(used)

    def _count_words(self, registrable: Domain, words: Counter) -> None:
        for sw in registrable.labels:
            words[sw] += 1
            if self.config.harvest_split_hyphens and "-" in sw and not sw.startswith(PUNYCODE_PREFIX): # harvest individual words in a word with hyphens
                split_words = sw.split("-")
                for split_word in split_words:
                    if split_word:
                        words[split_word] += 1
        words[registrable.domain] += 1

    def harvest_scope(self) -> list[str]:
        # what the scope itself says, whatever the known file holds: its exact hosts are known names like any other (their
        # words included), and the domains of its wildcards are bases, so there are always guesses right below them.
        # Returns the exact hosts that weren't in the known file. Call it after harvest()
        scope, exclude = self.config.scope, self.config.scope_exclude
        added = [host for host in exact_hosts(scope, exclude) if host not in self.seen_domains]
        self.harvest(added)
        for domain in wildcard_domains(scope, exclude):
            self._add(domain)
        return added

    def _below_in_scope(self, name: str) -> bool:
        return in_scope(f"*.{name}", self.config.scope, self.config.scope_exclude)

    def _add(self, name: str) -> None:
        # a parent isn't in scope just because the name below it is: the apex of a wildcard entry, or an excluded host
        if in_scope(name, self.config.scope, self.config.scope_exclude):
            self.harvested_domains.add(name)
        elif self._below_in_scope(name):
            self.bases.add(name)
