# What the headers of an answer mention: where it sends on, which servers its page may use (Content-Security-Policy), what its cookies are for.
from Seshat.SeshatData import one_value
from Seshat.SeshatFound import Found
from Seshat.SeshatResults import ADDRESS, FILE, HEADER, NAME, REDIRECT
from Seshat.SeshatText import is_a_path, search
from common.domains import clean_name, registrable_domain
import re

POLICIES = ("content-security-policy", "content-security-policy-report-only")
LINK_TARGET = re.compile(r"<([^<>]{1,2000})>")
WHERE_TO_REPORT = ("report-uri",)
SERVER = re.compile(r"(?:(?:https?|wss?)://)?((?:\*\.)?[\w-]+(?:\.[\w-]+)+)(?::(?:\d+|\*))?(/\S*)?", re.IGNORECASE)


def read_policy(policy: str, url: str) -> list[Found]:
    """A Content-Security-Policy: a list of rules, each with the servers that it lets through."""
    found = []
    for rule in re.split(r"[;,]", policy):
        about, *values = rule.split() or [""]
        for value in values:
            if about.lower() in WHERE_TO_REPORT:
                found.append(Found(ADDRESS, value, HEADER, url))
                continue
            server = SERVER.fullmatch(value)
            name = clean_name(server[1]) if server is not None else None
            if name is not None and registrable_domain(name[0]) is not None:
                # "*.dev.example.com" is about what is below it
                found.append(Found(NAME, f"*.{name[0]}" if name[1] else name[0], HEADER))
                if server[2] and "*" not in value and "://" in value:
                    found.append(Found(ADDRESS, value, HEADER, url))
    return found


def read_headers(headers: dict[str, str], cookies: list[str], redirect: str | None, url: str, domains: tuple[str, ...]) -> list[Found]:
    """headers: names in lower case."""
    sent_to = redirect or headers.get("location")
    found = [Found(ADDRESS, sent_to, REDIRECT, url)] + search(sent_to, domains, HEADER, url) if sent_to else []
    for name, value in headers.items():
        if name in POLICIES:
            found += read_policy(value, url)
        elif name == "link":
            found += [Found(ADDRESS, target, FILE, url) for target in LINK_TARGET.findall(value)]
        elif name != "location":
            found += one_value(value, domains, url, HEADER) if not is_a_path(value) or "/" in value[1:] else []
    for cookie in cookies:
        found += search(cookie, domains, HEADER, url)
    return found
