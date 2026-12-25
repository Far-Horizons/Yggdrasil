# Which signatures fit a website: every clue of every list held against what the site shows (KuebikoClues). What that means for a
# product, seen by several lists or implied by another, is for KuebikoProducts.
#
# The signatures are sorted once, by where they look and for which header, cookie or meta tag, so a site is only held against the
# ones that can fit. A company's websites have a lot in common, so what a short text gave is remembered.
from Kuebiko.KuebikoClues import PageClues, SiteClues
from Kuebiko.KuebikoPatterns import Pattern, clean, version_from
from Kuebiko.KuebikoResults import COOKIE, ELEMENT, HEADER, HTML, ICON, INLINE, META, SCRIPT, STYLE, TEXT, Sign
from Kuebiko.KuebikoSignatures import Clue, Signature
from Kuebiko.KuebikoWebappanalyzer import is_plain
from dataclasses import dataclass
import re

NAMED = (HEADER, COOKIE, META)              # places where what is there has a name
ON_A_PAGE = (HTML, TEXT, INLINE, STYLE, SCRIPT, META)
LONGEST_FOUND = 200                         # of what was found, in the results
REMEMBERED_TEXT = 1_000                     # the longest text whose outcome is remembered, in characters
MOST_REMEMBERED = 50_000


@dataclass(frozen=True)
class Hit:
    """A clue that fits."""
    signature: int                          # its place in the list of signatures
    sign: Sign
    version: str = ""


@dataclass(frozen=True)
class Looker:
    """A clue, ready to be used."""
    signature: int
    clue: Clue
    pattern: Pattern | None                 # None: being there is enough


class Matcher:
    def __init__(self, signatures: list[Signature]):
        self.signatures = signatures
        self.refused: list[str] = []        # clues whose pattern can't be used
        self._by_name: dict[tuple[str, str], list[Looker]] = {}         # (where, name)
        self._name_patterns: list[tuple[Pattern, Looker]] = []          # cookies whose name is a pattern as well
        self._icons: dict[str, list[Looker]] = {}
        self._elements: dict[str, list[Looker]] = {}                    # by selector: several can have the same one
        self._others: dict[str, list[Looker]] = {}                      # by where
        for place, signature in enumerate(signatures):
            for clue in signature.clues:
                try:
                    self._sort(place, clue)
                except ValueError as error:
                    self.refused.append(f"{signature.source}, {signature.product}: {error}")
        self._remembered: dict[tuple, list[Hit]] = {}

    def _sort(self, place: int, clue: Clue) -> None:
        if clue.where == ICON:
            self._icons.setdefault(clue.pattern, []).append(Looker(place, clue, None))
            return
        looker = Looker(place, clue, Pattern(clue.pattern) if clue.pattern is not None else None)
        if clue.where == ELEMENT:
            self._elements.setdefault(clue.name, []).append(looker)
        elif clue.where in NAMED and clue.name is not None:
            self._by_name.setdefault((clue.where, clue.name.lower()), []).append(looker)
            if clue.where == COOKIE and not is_plain(clue.name):
                # some are a pattern ("SESS[a-f0-9]{32}") and some just a name ("mybb[lastvisit]"), so it is tried as both.
                # "_ga_*" is meant as "whatever starts with _ga_"
                self._name_patterns.append((Pattern("^(?:" + re.sub(r"_\*$", "_.*", clue.name) + ")$"), looker))
        else:
            self._others.setdefault(clue.where, []).append(looker)

    # --- looking ---

    def on_site(self, clues: SiteClues) -> list[Hit]:
        """What fits a site's headers, cookies and so on. Its page is apart (on_page): several sites can end at the same one."""
        return [hit for where, found in clues.found.items() for name, text in found for hit in self._remember(where, name, text)]

    def on_page(self, page: PageClues) -> list[Hit]:
        hits = [hit for where in ON_A_PAGE for name, text in page.found.get(where, ()) for hit in self._remember(where, name, text)]
        for selector, lookers in self._elements.items():
            elements = page.elements(selector)
            if elements:
                hits += [hit for looker in lookers if (hit := self._element(looker, elements)) is not None]
        return hits

    def _remember(self, where: str, name: str | None, text: str) -> list[Hit]:
        key = (where, name, text)
        if len(text) > REMEMBERED_TEXT:
            return self._look(*key)
        if key not in self._remembered:
            if len(self._remembered) >= MOST_REMEMBERED:
                self._remembered.clear()
            self._remembered[key] = self._look(*key)
        return self._remembered[key]

    def _look(self, where: str, name: str | None, text: str) -> list[Hit]:
        if where == ICON:
            return [Hit(looker.signature, self._sign(looker, None, text)) for looker in self._icons.get(text, ())]
        text = clean(text)
        lookers = self._others.get(where, ())
        hits = [hit for looker in lookers if (hit := self._try(looker, name, text)) is not None]
        if name is not None:
            # a cookie's name says more than its value, which is often a secret: that isn't written down
            value = text.partition("=")[2].partition(";")[0].strip() if where == COOKIE else text
            hits += [hit for looker in self._by_name.get((where, name.lower()), ()) if (hit := self._try(looker, name, value)) is not None]
            if where == COOKIE:
                hits += [hit for named, looker in self._name_patterns if named.search(clean(name)) and (hit := self._try(looker, name, value)) is not None]
        return hits

    def _try(self, looker: Looker, name: str | None, text: str) -> Hit | None:
        if looker.pattern is None:
            return Hit(looker.signature, self._sign(looker, name, text), version_from(looker.clue.version, None))
        if looker.pattern.short_only and looker.clue.where in (HTML, TEXT, INLINE, STYLE):
            return None                     # those are long
        for piece in text.split() if looker.clue.pieces else (text,):
            match = looker.pattern.search(piece)
            if match is not None:
                # of a page only the part that fits; of the rest all of it, which says more
                return Hit(looker.signature, self._sign(looker, name, match.group(0) if looker.clue.where in (HTML, TEXT, INLINE, STYLE) else text), version_from(looker.clue.version, match))
        return None

    def _element(self, looker: Looker, elements: list[tuple[dict[str, str], str]]) -> Hit | None:
        clue = looker.clue
        for attributes, text in elements:
            if clue.attribute is not None and clue.attribute not in attributes:
                continue
            about = clean(attributes[clue.attribute] if clue.attribute is not None else text)
            if looker.pattern is None:
                return Hit(looker.signature, self._sign(looker, clue.name, attributes[clue.attribute] if clue.attribute is not None else ""), version_from(clue.version, None))
            match = looker.pattern.search(about)
            if match is not None:
                return Hit(looker.signature, self._sign(looker, clue.name, match.group(0)), version_from(clue.version, match))
        return None

    def _sign(self, looker: Looker, name: str | None, found: str) -> Sign:
        if looker.clue.where == COOKIE:
            found = ""
        return Sign(looker.clue.where, name, plain(found)[:LONGEST_FOUND], self.signatures[looker.signature].source, looker.clue.certainty)


def plain(text: str) -> str:
    # on one line, without anything a terminal would act on: it comes from outside
    return "".join(character for character in " ".join(text.split()) if character.isprintable())
