# Reading what isn't a page or a script: JSON, CSS and XML.
from Seshat.SeshatDecoding import without_entities
from Seshat.SeshatFound import Found
from Seshat.SeshatResults import ADDRESS, DATA, FILE, NAME
from Seshat.SeshatText import is_a_path, is_whole, search
from common.domains import is_valid_domain, registrable_domain
import json
import re

CSS_FILE = re.compile(r"url\(\s*(?:\"([^\"]*)\"|'([^']*)'|([^)\"'\s]*))\s*\)|@import\s+(?:\"([^\"]*)\"|'([^']*)')", re.IGNORECASE)
CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
NAMESPACE = re.compile(r"\bxmlns(?::[\w.-]+)?\s*=\s*(?:\"[^\"]*\"|'[^']*')|\bxsi:schemaLocation\s*=\s*(?:\"[^\"]*\"|'[^']*')")
NOT_A_FILE = ("data:", "#", "about:", "blob:")


def one_value(value: str, domains: tuple[str, ...], base: str | None, found_as: str = DATA) -> list[Found]:
    """A value by itself, which can be an address or a name as a whole. Otherwise it is text with something in it, perhaps."""
    value = value.strip()
    if is_whole(value) or is_a_path(value):
        # what is packed in it, or a name in it, is found too
        return [Found(ADDRESS, value, found_as, base)] + [one for one in search(value, domains, found_as, base) if one.written != value and one.what == ADDRESS]
    if "." in value and is_valid_domain(value.lower()) and registrable_domain(value.lower()) is not None and not re.fullmatch(r"[\d.]+", value):
        return [Found(NAME, value.lower(), found_as)]
    return search(value, domains, found_as, base)


def read_json(text: str, domains: tuple[str, ...], base: str | None) -> list[Found] | None:
    """None: it isn't JSON."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    found, waiting = [], [data]
    while waiting:
        one = waiting.pop()
        if isinstance(one, dict):
            waiting += list(one.values())[::-1]
            waiting += [key for key in one if "/" in key]           # {"/orders/{id}": ...}
        elif isinstance(one, list):
            waiting += one[::-1]
        elif isinstance(one, str) and len(one) > 1:
            found += one_value(one, domains, base)
    return found


def read_css(text: str, domains: tuple[str, ...], base: str | None) -> list[Found]:
    found = []
    for match in CSS_FILE.finditer(CSS_COMMENT.sub(" ", text)):
        file = next(part for part in (*match.groups(), "") if part is not None).strip()
        if file and not file.lower().startswith(NOT_A_FILE):
            found.append(Found(ADDRESS, file, FILE, base))
    return found + search(text, domains, base=base)


def read_xml(text: str, domains: tuple[str, ...], base: str | None) -> list[Found]:
    # a sitemap, a feed, an error of a storage bucket. xmlns="http://www.w3.org/..." is what a format is called, and no place to go
    return search(without_entities(NAMESPACE.sub(" ", text)), domains, DATA, base)
