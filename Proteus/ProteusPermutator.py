from Proteus.ProteusConfig import ProteusConfig
from Proteus.ProteusHarvester import parse_base
from common.domains import Domain, is_valid_domain, parse_domain_set
from common.scope import at_or_below, in_scope
from collections import Counter
from collections.abc import Iterable
import dataclasses
import re

WORDS_AT_A_TIME = 100       # the first words of the list are the likeliest, so the strategies with words go round this many at a time

class ProteusPermutator:
    """Expects input from ProteusHarvester. It can work without, but may miss things if not prepped properly."""
    def __init__(self,
                 config:            ProteusConfig,
                 harvested_domains: set[str],
                 common_words:      list[str] | None = None,
                 harvested_words:   Counter | None = None,
                 bases:             set[str] | None = None,
                 other_words:       Counter | None = None):
        self.config             = config
        self.harvested_domains  = parse_domain_set(harvested_domains, scope=config.scope, exclude=config.scope_exclude)
        # the harvester's bases: guessed on like the harvested domains, though out of scope themselves (so never a candidate)
        self.harvested_domains |= {parse_base(base, config.scope) for base in bases or ()}
        self.harvested_domains = sorted(self.harvested_domains, key=lambda domain: (domain.fqdn, len(domain.labels)))      # the same guesses in the same order, every run
        # by name: the same name can be parsed in two ways, as a host of the scope and as a name below a wildcard
        self.known_names        = {domain.fqdn for domain in self.harvested_domains}
        self.common_words       = common_words
        self.harvested_words    = harvested_words
        self.other_words        = other_words or Counter()     # of names that may not exist: only when there is room
        self.wordlist:          list[str] = []              # the likeliest first
        self.generated_domains: dict[str, None] = {}        # a set that keeps its order: Huginn asks the likeliest first too

    def _is_full(self) -> bool:
        return self.config.max_permutation_words is not None and len(self.wordlist) >= self.config.max_permutation_words

    def _fill_from(self, words: set[str] | list[str] | None) -> None:
        if words is None:
            return
        there = set(self.wordlist)
        for word in words:
            if self._is_full():
                break
            if word not in there:
                there.add(word)
                self.wordlist.append(word)

    def build_wordlist(self) -> None:
        # if common words are set as priority, fill with common words
        if self.config.common_word_priority:
            self._fill_from(self.common_words)

        # fill with harvested words, up to the max wordlist length, and enforcing minimum count if it exists.
        if self.harvested_words is not None:
            for words in (self.harvested_words, self.other_words):
                self._fill_from([word for word, _ in words.most_common()
                                 if self.config.min_word_occurrence is None or self.harvested_words[word] + self.other_words[word] >= self.config.min_word_occurrence])

        # if common words are not set as priority, fill with common words if there is remaining space.
        if not self.config.common_word_priority:
            self._fill_from(self.common_words)

    def _add_candidate(self, domain: Domain) -> None:
        fqdn = domain.fqdn
        # the apex keeps candidates at or below a scope entry, but an exclusion can sit below it (insert can build api.corp.example.com),
        # and below an exact host nothing is in scope
        if fqdn not in self.known_names and is_valid_domain(fqdn) and in_scope(fqdn, self.config.scope, self.config.scope_exclude):
            self.generated_domains[fqdn] = None

    def _attach_to_label(self, words: Iterable[str], *, deep: bool, separator: str) -> None:
        for domain in self.harvested_domains:
            if not domain.labels:
                continue
            positions = range(len(domain.labels)) if deep else range(1)
            for i in positions:
                before, label, after = domain.labels[:i], domain.labels[i], domain.labels[i+1:]
                for word in words:
                    for new_label in (f"{word}{separator}{label}", f"{label}{separator}{word}"):
                        self._add_candidate(dataclasses.replace(domain, labels=before+(new_label,)+after))

    def prepend(self, words: Iterable[str]) -> None:
        for domain in self.harvested_domains:
            for word in words:
                self._add_candidate(dataclasses.replace(domain, labels=(word,)+domain.labels))
                
    def insert(self, words: Iterable[str]) -> None:
        for domain in self.harvested_domains:
            if not domain.labels:
                continue
            for i in range(1, len(domain.labels)+1):
                before, after = domain.labels[:i], domain.labels[i:]
                for word in words:
                    new_labels = before+(word,)+after
                    self._add_candidate(dataclasses.replace(domain, labels=new_labels))

    def hyphenate(self, words: Iterable[str]) -> None:
        assert self.config.deep_hyphenate is not None
        self._attach_to_label(words, deep=self.config.deep_hyphenate, separator="-")

    def concat(self, words: Iterable[str]) -> None:
        assert self.config.deep_concat is not None
        self._attach_to_label(words, deep=self.config.deep_concat, separator="")

    def replace(self, words: Iterable[str]) -> None: # skip single label domains as these would only generate duplicates
        for domain in self.harvested_domains:
            for i in range(1, len(domain.labels)):
                before, after = domain.labels[:i], domain.labels[i+1:]
                for word in words:
                    new_labels = before+(word,)+after
                    self._add_candidate(dataclasses.replace(domain, labels=new_labels))

    def add_numbers(self) -> None:
        assert self.config.deep_add_numbers is not None
        separators = ["", "-"]
        for domain in self.harvested_domains:
            if not domain.labels:
                continue
            positions = range(len(domain.labels)) if self.config.deep_add_numbers else range(1)
            for i in positions:
                before, label, after = domain.labels[:i], domain.labels[i], domain.labels[i+1:]
                if self.config.numbers_zero_padding:
                    target_depth = self.config.numbers_zero_padding_depth
                else:
                    target_depth = 1
                for num in range(self.config.numbers_floor, self.config.numbers_ceiling + 1):
                    for amt in range(1, target_depth + 1):
                        for sep in separators:
                            new_label = f"{label}{sep}{str(num).zfill(amt)}"
                            self._add_candidate(dataclasses.replace(domain, labels=before+(new_label,)+after))

    def replace_numbers(self) -> None:
        for domain in self.harvested_domains:
            if not domain.labels:
                continue
            for i in range(len(domain.labels)):
                before, label, after = domain.labels[:i], domain.labels[i], domain.labels[i+1:]
                for match in re.finditer(r"[0-9]+", label):
                    head, number, tail = label[:match.start()], match.group(), label[match.end():]
                    for num in range(self.config.numbers_floor, self.config.numbers_ceiling + 1):
                        new_label = f"{head}{str(num).zfill(len(number))}{tail}"
                        self._add_candidate(dataclasses.replace(domain, labels=before+(new_label,)+after))

    def generate(self) -> None:
        """All guesses, the likeliest first. A run can take an hour and can be stopped, and most of what there is to find is in the first
        few percent. Measured on what 1.1 million guesses found at Canterbury: one name per 84 guesses with another number, per 4,500 with
        a label replaced, per 9,300 with a number added, per 14,000 with a word in front, and per 128,000 with a word attached by a hyphen."""
        if not self.wordlist:
            self.build_wordlist()
        if self.config.enable_replace_numbers:
            self.replace_numbers()
        if self.config.enable_replace:
            self.replace(self.wordlist)
        if self.config.enable_add_numbers:
            self.add_numbers()
        strategies = [(self.config.enable_prepend, self.prepend), (self.config.enable_insert, self.insert),
                      (self.config.enable_concat, self.concat), (self.config.enable_hyphenate, self.hyphenate)]
        for at in range(0, len(self.wordlist), WORDS_AT_A_TIME):
            for enabled, run in strategies:
                if enabled:
                    run(self.wordlist[at:at + WORDS_AT_A_TIME])
        if self.config.guess_last:
            # the places where a find is the least likely, after everything else (decision NG8)
            last = [name for name in self.generated_domains if at_or_below(name, self.config.guess_last)]
            for name in last:
                del self.generated_domains[name]
            self.generated_domains |= dict.fromkeys(last)
