# Looking for names and addresses in text that has no structure we know: a comment, a header, the words on a page, or a script that couldn't be
# read in any other way. What only looks like one comes along too; that is why it says how it was found (decision RD2).
#
# A name without an address is only looked for below the domains that matter (domains): "e.name" and "this.app" look just like names.
from Seshat.SeshatDecoding import without_escapes, without_percents
from Seshat.SeshatFound import Found
from Seshat.SeshatResults import ADDRESS, HOLE, NAME, TEXT
import re

LONGEST = 2_000                 # characters of an address: more is a picture written out, or a trap
MOST_AROUND = 100               # and of the sentence behind it
LONGEST_NAME = 253
WHOLE = re.compile(r"(?:https?|wss?)://[^\s\"'<>`\\^|]+", re.IGNORECASE)
ENCODED = re.compile(r"(?:https?|wss?)%(?:25)*3a%(?:25)*2f%(?:25)*2f[^\s\"'<>`\\^|&]+", re.IGNORECASE)
TEMPLATE = re.compile(r"\$\{[^{}]*\}")                      # `/users/${id}` in a script
QUOTED_PATH = re.compile(r"([\"'`])(/(?!/)[^\s\"'`<>\\]{1,2000})\1")
PATH = re.compile(r"/(?![/*])[\w.~%!$&'()*+,;=:@/{}?\[\]#|-]*")
IN_A_NAME = re.compile(r"[A-Za-z0-9_.-]*\Z")
AFTER_A_NAME = re.compile(r"[A-Za-z0-9_-]|\.[A-Za-z0-9]")
CLOSES = {")": "(", "]": "[", "}": "{"}


def trimmed(address: str) -> str:
    """Without what belongs to the sentence around it: "(see https://example.com/a)." """
    while address and (address[-1] in ".,;:!?'*" or address[-1] in CLOSES and address.count(address[-1]) > address.count(CLOSES[address[-1]])):
        address = address[:-1]
    return address


def is_a_path(text: str) -> bool:
    """Whether a whole text can be a path on a website. "/" alone says nothing."""
    return len(text) <= LONGEST and PATH.fullmatch(text) is not None and any(character.isalnum() for character in text.replace(HOLE, ""))


def is_whole(text: str) -> bool:
    """Whether a whole text is one address with a server in it: "https://...", or "//cdn.example.com/x", which goes by the page's own https."""
    return len(text) <= LONGEST and (WHOLE.fullmatch(text) is not None or re.fullmatch(r"//[\w{}-]+(?:\.[\w{}-]+)+(?::\d+)?(?:[/?#][^\s\"'<>`\\]*)?", text) is not None)


def names_in(text: str, domains: tuple[str, ...]) -> list[str]:
    """The names at or below these domains, lower case, in the order they stand there."""
    found, text = {}, text.lower()
    for domain in domains:
        at = text.find(domain)
        while at != -1:
            end = at + len(domain)
            before = IN_A_NAME.search(text[max(0, at - LONGEST_NAME):at])[0]
            if not AFTER_A_NAME.match(text, end) and (not before or before[-1] == "."):
                name = (before + domain).lstrip(".-_")
                if all(name.split(".")):        # "...example.com" is the end of a sentence
                    found[name] = None
            at = text.find(domain, end)
    return list(found)


def addresses_in(text: str) -> list[str]:
    """The whole addresses in a text whose backslashes are undone. Also the ones that are packed in another: /login?next=https%3A%2F%2F..."""
    text = TEMPLATE.sub(HOLE, text)
    found = [trimmed(match[0]) for match in WHOLE.finditer(text) if len(match[0]) <= LONGEST + MOST_AROUND]
    for match in ENCODED.finditer(text):
        inner = WHOLE.match(without_percents(match[0]))
        if inner is not None and len(inner[0]) <= LONGEST + MOST_AROUND:
            found.append(trimmed(inner[0]))
    return [address for address in dict.fromkeys(found) if len(address) <= LONGEST]


def search(text: str, domains: tuple[str, ...], found_as: str = TEXT, base: str | None = None, paths: bool = False) -> list[Found]:
    """Everything in a text that looks like a name or an address. paths: also what stands between quotes and begins with a slash, for a script."""
    text = without_escapes(text)
    found = [Found(ADDRESS, address, found_as, base) for address in addresses_in(text)]
    if paths:
        found += [Found(ADDRESS, path, found_as, base) for path in dict.fromkeys(match[2] for match in QUOTED_PATH.finditer(TEMPLATE.sub(HOLE, text))) if is_a_path(path)]
    return found + [Found(NAME, name, found_as) for name in names_in(without_percents(text), domains)]
