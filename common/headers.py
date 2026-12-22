# HTTP headers written as "Name: value" texts, the way settings and target files hold them. Shared by every module
# that sends HTTP (Charon) and by Heimdall, which checks a target's required headers.
import re

HEADER_RE = re.compile(r"([!#$%&'*+.^_`|~0-9A-Za-z-]+):\s*(.*)")    # "Name: value"; the name as HTTP allows it


def check_headers(setting: str, headers) -> list[str]:
    # every entry a "Name: value" text on one line; returns the list, raises with the setting's name otherwise
    if not isinstance(headers, list):
        raise ValueError(f"{setting} ({headers!r}) must be a list of \"Name: value\" texts")
    bad = [h for h in headers if not isinstance(h, str) or not HEADER_RE.fullmatch(h) or "\n" in h or "\r" in h]
    if bad:
        raise ValueError(f"{setting} contains entries that aren't \"Name: value\": {bad}")
    return headers


def header_name(header: str) -> str:
    # "X-Bug-Bounty: me" -> "x-bug-bounty": header names are case-insensitive, so they're compared in lower case
    return HEADER_RE.fullmatch(header).group(1).lower()


def header_dict(headers: list[str]) -> dict[str, str]:
    # the headers as an HTTP client takes them; a later header with the same name wins
    return {match.group(1): match.group(2) for match in (HEADER_RE.fullmatch(h) for h in headers)}
