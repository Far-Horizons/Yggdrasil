# Running the signatures' patterns, and reading a version from what they matched. Thousands of patterns by strangers on pages by
# strangers: with Python's own engine a page can make one of them run almost forever. Google's RE2 can't be made to do that (decision
# TC5). It knows a little less (no looking ahead or back), so the few patterns it refuses are run by Python, on short texts only.
import re
import re2

SHORT = 2_048               # the longest text Python's own engine gets, in characters
LONGEST_VERSION = 30
BIGGEST_NUMBER = 10_000     # a version that is one number from here on is a date or a counter: "app.js?ver=20261224"
OPTIONS = re2.Options()
OPTIONS.case_sensitive = False
OPTIONS.log_errors = False


class Pattern:
    """A regular expression that ignores case. ValueError: neither engine can read it."""

    def __init__(self, text: str):
        self.short_only = False
        try:
            self._compiled = re2.compile(text, OPTIONS)
        except re2.error:
            try:
                self._compiled, self.short_only = re.compile(text, re.IGNORECASE), True
            except (re.error, RecursionError, OverflowError) as error:
                raise ValueError(f"{text!r} isn't a pattern ({error})") from None

    def search(self, text: str):
        """The match, or None. text has to be clean (see below)."""
        return self._compiled.search(text[:SHORT] if self.short_only else text)


def clean(text: str) -> str:
    # half a character (a lone surrogate, which JSON can hold) can't be given to RE2
    return text.encode("utf-8", errors="replace").decode("utf-8")


def version_from(template: str, match) -> str:
    """The version a clue gives: "\\1" is the first group, "\\1?5:4" is 5 when there is one and 4 when there isn't. "": none."""
    if not template:
        return ""

    def filled(text: str) -> str:
        return re.sub(r"\\(\d)", lambda group: group_of(match, int(group.group(1))), text)
    choice = re.fullmatch(r"(.*?)\\(\d)\?([^:]*):(.*)", template)
    if choice is not None:
        before, group, there, missing = choice.groups()
        template = before + (there if group_of(match, int(group)) else missing)
    return tidy(filled(template))


def group_of(match, number: int) -> str:
    try:
        return (match.group(number) if match is not None else None) or ""
    except (IndexError, re.error, re2.error):       # the pattern has no such group
        return ""


def tidy(version: str) -> str:
    version = version.strip(" \t\r\n.,;:-_/\"'")
    if not version or len(version) > LONGEST_VERSION or not version.isprintable() or version.isdecimal() and int(version) >= BIGGEST_NUMBER:
        return ""
    return version
