# Reading webappanalyzer's list (https://github.com/enthec/webappanalyzer), the open continuation of Wappalyzer: thousands of
# technologies, each with the headers, cookies, scripts and so on it is recognised by. Our own list uses the same fields.
#
# A pattern can carry more: "jquery-([\\d.]+)\\;version:\\1\\;confidence:50". What needs a browser that runs the page
# (js, xhr), other requests (probe, robots) or DNS isn't used: Kuebiko only has what Muninn kept.
from Kuebiko.KuebikoResults import ADDRESS, COOKIE, ELEMENT, HEADER, HTML, INLINE, ISSUER, META, SCRIPT, STYLE, TEXT
from Kuebiko.KuebikoSignatures import Clue, Implied, ReadList, Signature, product_cpe
import re

NAME = "webappanalyzer"
NAMED = {"headers": HEADER, "cookies": COOKIE, "meta": META}                                    # name -> pattern
PATTERNS = {"scriptSrc": SCRIPT, "scripts": INLINE, "html": HTML, "text": TEXT, "css": STYLE, "url": ADDRESS, "certIssuer": ISSUER}


def read(technologies: dict[str, dict], categories: dict[str, dict]) -> ReadList:
    kinds = {int(number): category["name"] for number, category in categories.items()}
    found = ReadList()
    for name, entry in technologies.items():
        try:
            found.signatures.append(signature_of(name, entry, NAME, tuple(kinds[number] for number in entry.get("cats", ()) if number in kinds),
                                                 tuple(kinds[number] for number in entry.get("requiresCategory", ()) if number in kinds)))
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            found.refused.append(f"{name}: {type(error).__name__}: {error}")
    return found


def signature_of(name: str, entry: dict, source: str, kinds: tuple[str, ...], needs_kinds: tuple[str, ...] = ()) -> Signature:
    clues = [clue(where, about.strip().rstrip(":"), pattern) for field, where in NAMED.items() for about, patterns in entry.get(field, {}).items() for pattern in listed(patterns)]
    clues += [clue(where, None, pattern) for field, where in PATTERNS.items() for pattern in listed(entry.get(field, []))]
    clues += element_clues(entry.get("dom", []))
    implies = [tagged(implied) for implied in listed(entry.get("implies", []))]
    return Signature(name, source, tuple(clues), product_cpe(entry.get("cpe")), kinds, tuple(Implied(product, certainty, version) for product, version, certainty in implies),
                     needs=tuple(listed(entry.get("requires", []))), needs_kinds=needs_kinds, excludes=tuple(listed(entry.get("excludes", []))))


def listed(value) -> list:
    return value if isinstance(value, list) else [value]


def tagged(text: str) -> tuple[str, str, int]:
    """What is before the first "\\;", and the version and certainty after it."""
    said, *tags = text.split("\\;")
    tags = dict(tag.split(":", 1) for tag in tags if ":" in tag)
    return said, tags.get("version", ""), max(0, min(100, int(tags.get("confidence", 100))))


def clue(where: str, name: str | None, text: str, attribute: str | None = None) -> Clue:
    pattern, version, certainty = tagged(text)
    return Clue(where, name, pattern or None, version, certainty, attribute, name_pattern=pattern_for(name) if where == COOKIE and not is_plain(name) else None)


def element_clues(dom) -> list[Clue]:
    # a selector ("link[href*='/wp-content/']") that has to be on the page, or with conditions: {selector: {"text": pattern}}
    clues = []
    for one in listed(dom):
        if isinstance(one, str):
            one = {one: {"exists": ""}}
        for selector, conditions in one.items():
            selector, version, certainty = tagged(selector)
            if "exists" in conditions:
                _, own_version, own_certainty = tagged(conditions["exists"])
                clues.append(Clue(ELEMENT, selector, None, own_version or version, min(certainty, own_certainty)))
            if "text" in conditions:
                clues.append(clue(ELEMENT, selector, conditions["text"] or r"\S"))
            clues += [clue(ELEMENT, selector, pattern, attribute.lower()) for attribute, pattern in conditions.get("attributes", {}).items()]
            # "properties" are only there in a browser that runs the page
    return clues


def pattern_for(name: str) -> str:
    # some names are a pattern ("SESS[a-f0-9]{32}") and some only look like one ("mybb[lastvisit]"), which the list doesn't say.
    # "_ga_*" is meant as "whatever starts with _ga_"
    return "^(?:" + re.sub(r"_\*$", "_.*", name) + ")$"


def is_plain(name: str) -> bool:
    """A cookie's name as it is, not a pattern for names: "connect.sid", and not "SESS[a-f0-9]{32}"."""
    return re.fullmatch(r"[\w .:%-]+", name) is not None
