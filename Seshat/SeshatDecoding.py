# The same address can be written in many ways: "https:\/\/", "\u002f", "%2F", "&#x2F;". Here those are undone, before anything is looked
# for. Without that, "%2Flogin.example.com" gives a name that doesn't exist: 2flogin.example.com.
from urllib.parse import unquote
import html
import re

MOST_ENCODED = 5            # how many times "%252F" -> "%2F" -> "/" is undone at most
# a script in a page in a script: every level puts more backslashes in front. (?<!) and ++: a million of them in a row are looked at once
CODE = re.compile(r"(?<!\\)\\++(?:u\{0*([0-9a-fA-F]{1,6})\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2}))")
LINE = re.compile(r"(?<!\\)\\++[nrtbfv0](?![0-9])")     # "\nwww.example.com" isn't about nwww.example.com
SIGN = re.compile(r"(?<!\\)\\++([/\"'`&=:?#.-])")


def decoded(body: bytes, encoding: str = "utf-8") -> str:
    """encoding: what the server said (Fulla's copy has it)."""
    if body.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    try:
        return body.decode(encoding, errors="replace")
    except (LookupError, UnicodeError):     # no encoding, or none for text ("hex", "idna")
        return body.decode("utf-8", errors="replace")


def without_escapes(text: str) -> str:
    """What a script or JSON writes with a backslash, as it is meant."""
    if "\\" not in text:
        return text

    def sign(match: re.Match) -> str:
        code = int(match[1] or match[2] or match[3], 16)
        return chr(code) if 31 < code < 0x110000 and not 0xd800 <= code < 0xe000 else " "
    return SIGN.sub(r"\1", LINE.sub(" ", CODE.sub(sign, text)))


def without_percents(text: str) -> str:
    for _ in range(MOST_ENCODED):
        once = unquote(text, errors="replace")
        if once == text:
            break
        text = once
    return text


def without_entities(text: str) -> str:
    return html.unescape(text) if "&" in text else text
