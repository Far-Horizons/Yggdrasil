# From clues that fit to the software that runs somewhere. The lists each have their own names for the same product ("Nginx", "nginx
# nginx", "nginx"), software can't do without other software, and a clue can be weak: that all comes together here.
#
# The catalogue is made once per run, of every signature: which product each one is about, under one name.
from Kuebiko.KuebikoMatching import Hit
from Kuebiko.KuebikoOwn import NAME as OWN
from Kuebiko.KuebikoOwn import OwnList
from Kuebiko.KuebikoResults import Product, Sign
from Kuebiko.KuebikoSignatures import Implied, Signature
from Kuebiko.KuebikoWebappanalyzer import NAME as WEBAPPANALYZER
from collections import Counter
from dataclasses import dataclass
import dataclasses
import re

MOST_SIGNS = 10             # that are written down per product
ROUNDS = 20                 # software that needs or implies other software, and so on: more is a circle


@dataclass(frozen=True)
class About:
    """What is known about a product, wherever it is seen."""
    cpe: str | None = None
    kinds: tuple[str, ...] = ()


@dataclass
class Seen:
    """A product while it is being worked out."""
    certainty: int
    signs: list[Sign]
    versions: list[str]
    implied_by: list[str]


class Catalogue:
    def __init__(self, public: list[Signature], own: OwnList, hidden_kinds: list[str], min_certainty: int = 1):
        self.hidden, self.least = set(hidden_kinds), min_certainty
        self._same = {plainly(other): name for other, name in own.same.items()}
        self._names: dict[str, str] = {}            # plain name -> the name we use
        self._cpes: dict[str, str] = {}             # CPE -> the name we use
        self.about: dict[str, About] = {}
        # our own list first, so its names, CPEs and kinds win; then webappanalyzer, which has the most and the best names
        everything = sorted([*own.signatures, *public], key=lambda one: (one.source != OWN, one.source != WEBAPPANALYZER))
        shared = best_for_cpe([one for one in everything if one.source in (OWN, WEBAPPANALYZER)])
        named = []
        for signature in everything:
            name = self._name_for(signature, shared)
            self._names.setdefault(plainly(signature.product), name)
            if signature.cpe is not None:
                self._cpes.setdefault(signature.cpe, shared.get(signature.cpe, name))
            known = self.about.get(name, About())
            self.about[name] = About(known.cpe or signature.cpe, known.kinds or signature.kinds)
            named.append((name, signature))
        left_out = {(self.name(product), where) for product, where in own.leave_out}
        # what the clues are held against (KuebikoMatching); a Hit's number is a place in this list
        self.signatures = [dataclasses.replace(signature, product=name, clues=signature.clues if signature.source == OWN else tuple(
            clue for clue in signature.clues if not {(name, None), (name, clue.where)} & left_out)) for name, signature in named]
        self._implies: dict[str, list[Implied]] = {}
        for signature in self.signatures:
            self._implies.setdefault(signature.product, []).extend(signature.implies)

    def name(self, product: str) -> str:
        """The name we use for what a list calls product."""
        plain = plainly(product)
        return self._same.get(plain) or self._names.get(plain, product)

    def _name_for(self, signature: Signature, shared: dict[str, str]) -> str:
        said = self._same.get(plainly(signature.product)) or (self._same.get(plainly(signature.cpe)) if signature.cpe is not None else None)
        if said is not None:
            return said
        named = self._names.get(plainly(signature.product))
        # two products of webappanalyzer can have one CPE (a product and its cloud version): there the name says which it is
        if named is not None or signature.source in (OWN, WEBAPPANALYZER) or signature.cpe is None:
            return named or signature.product
        return self._cpes.get(signature.cpe, signature.product)

    # --- one place ---

    def products(self, hits: list[Hit]) -> list[Product]:
        """What runs at a place, given every clue that fits there: what is shown first, then by name."""
        ruled_out: set[str] = set()
        for _ in range(ROUNDS):
            found = self._found(hits, ruled_out)
            more = {self.name(other) for hit in hits for other in self.signatures[hit.signature].excludes
                    if self.signatures[hit.signature].product in found and hit.sign.certainty > 0}
            if more <= ruled_out:
                break
            ruled_out |= more
        products = [self._product(name, seen) for name, seen in found.items() if seen.certainty >= self.least]
        return sorted(products, key=lambda product: (not product.shown, product.name.lower()))

    def _found(self, hits: list[Hit], ruled_out: set[str]) -> dict[str, Seen]:
        # software that only counts when other software is there has to wait until that is found, which can be through what a third
        # one implies: so in rounds, until nothing is added
        found: dict[str, Seen] = {}
        waiting = [hit for hit in dict.fromkeys(hits) if self.signatures[hit.signature].product not in ruled_out]
        for _ in range(ROUNDS):
            fits = [hit for hit in waiting if self._needs_are_met(self.signatures[hit.signature], found)]
            for hit in fits:
                self._add(found, hit)
            waiting = [hit for hit in waiting if hit not in fits]
            if not self._add_implied(found, ruled_out) and not fits:
                break
        return found

    def _needs_are_met(self, signature: Signature, found: dict[str, Seen]) -> bool:
        if not signature.needs and not signature.needs_kinds:
            return True
        there = {name for name, seen in found.items() if seen.certainty > 0}
        return bool({self.name(other) for other in signature.needs} & there) or any(set(signature.needs_kinds) & set(self.about[name].kinds) for name in there if name in self.about)

    def _add(self, found: dict[str, Seen], hit: Hit) -> None:
        seen = found.setdefault(self.signatures[hit.signature].product, Seen(0, [], [], []))
        if hit.sign.certainty > 0 and hit.sign not in seen.signs:       # 0: it only knows the version
            seen.signs.append(hit.sign)
            seen.certainty = min(100, seen.certainty + hit.sign.certainty)
        if hit.version:
            seen.versions.append(hit.version)

    def _add_implied(self, found: dict[str, Seen], ruled_out: set[str]) -> bool:
        added = False
        for name, implied in self._implied(found):
            other, by = self.name(implied.product), found[name]
            certainty = min(by.certainty, implied.certainty)
            if other in ruled_out or other == name or certainty <= 0:
                continue
            seen = found.setdefault(other, Seen(0, [], [], []))
            if name not in seen.implied_by or seen.certainty < certainty:
                seen.implied_by += [name] if name not in seen.implied_by else []
                seen.certainty, added = max(seen.certainty, certainty), True
                if implied.version and implied.version not in seen.versions:
                    seen.versions.append(implied.version)
        return added

    def _implied(self, found: dict[str, Seen]) -> list[tuple[str, Implied]]:
        # by what was seen, and by what is only implied itself: WordPress implies PHP, wherever we know WordPress from
        return [(name, implied) for name in list(found) for implied in self._implies.get(name, ())]

    def _product(self, name: str, seen: Seen) -> Product:
        about = self.about.get(name, About())
        shown = about.cpe is not None or not about.kinds or any(kind not in self.hidden for kind in about.kinds)
        signs = sorted(seen.signs, key=lambda sign: -sign.certainty)[:MOST_SIGNS]
        return Product(name, best_versions(seen.versions), about.cpe, list(about.kinds), seen.certainty, shown, sorted(seen.implied_by), signs)


def plainly(name: str) -> str:
    # "Node.js", "node-js" and "NodeJS" are one; "C" and "C++" and "C#" aren't
    plain = re.sub(r"[^a-z0-9+#]", "", name.lower())
    return plain or name


def best_for_cpe(signatures: list[Signature]) -> dict[str, str]:
    """Which product a CPE is about, when several have it: the one that is called like it, or else the one with the shortest name."""
    several: dict[str, list[str]] = {}
    for signature in signatures:
        if signature.cpe is not None:
            several.setdefault(signature.cpe, []).append(signature.product)

    def order(cpe: str, name: str) -> tuple:
        vendor, product = (plainly(part) for part in cpe.split(":")[3:5])
        return plainly(name) not in (product, vendor + product), len(name), name
    return {cpe: min(names, key=lambda name: order(cpe, name)) for cpe, names in several.items()}


def best_versions(versions: list[str]) -> list[str]:
    """Each version once, the one that was seen most first, without the ones that say less: "3" next to "3.7.1"."""
    counts = Counter(versions)
    return sorted((one for one in counts if not any(other.startswith(one + ".") for other in counts)), key=lambda one: (-counts[one], one))
