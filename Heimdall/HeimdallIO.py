# Heimdall's files: finding, reading and checking a target file, and writing a new one from the template.
# Every field is checked as it's read, and a key Heimdall doesn't know is refused: a typo like "max_rte" would otherwise
# drop a rule without a sign.
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallTarget import DNS, HTTP, KINDS, PASSIVE, PartLimit, Target
from common.headers import check_headers
from common.path_scope import PathScope
from common.path_settings import check_path_sites, clean_path_entries
from common.scope_settings import check_exclusions, clean_scope_entries
import datetime
import ipaddress
import math
import pathlib
import re
import tomllib

TARGET_FILE = "target.toml"
NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]*")   # a target's name is its folder's name: no slashes, no leading dot

TOP_KEYS = ("platform", "program_url", "rules_checked", "notes", "scope", "rules")
SCOPE_KEYS = ("include", "exclude", "ip_ranges", "paths")
PATHS_KEYS = ("sites", "include", "exclude")
RULES_KEYS = ("allowed", "headers", "rate_limits", "http_parts")
PER_WEBSITE = "http_per_website"
# what a target file has to say when it allows a kind of traffic (decision PA11 in commonPathScope)
WHAT_IT_HOLDS = {HTTP: "It is the most requests per second to all of the target's websites together, for which http_per_website isn't enough",
                 DNS: "It is the most lookups per second, most of which go to public resolvers: not the number a program states for its websites"}
PART_KEYS = ("sites", "paths", "rate")


def target_file(target: str, config: HeimdallConfig) -> pathlib.Path:
    # --target NAME means targets_path/NAME/target.toml; anything with a slash or ending in .toml is a path (decision R8)
    if "/" in target or target.endswith(".toml"):
        return pathlib.Path(target)
    if not NAME_RE.fullmatch(target):
        raise ValueError(f"{target!r} isn't a target name (lower-case letters, digits, '.', '_' and '-'); give a name or the path to a target.toml")
    return pathlib.Path(config.targets_path) / target / TARGET_FILE


def load_target(target: str, config: HeimdallConfig | None = None, today: datetime.date | None = None) -> Target:
    # the Target behind --target NAME|PATH, checked; a ValueError names the file and the field
    config = config if config is not None else HeimdallConfig.from_json()
    path = target_file(target, config)
    if not path.is_file():
        new = f"; create one with `heimdall new {target}`" if NAME_RE.fullmatch(target) else ""
        raise ValueError(f"no target file at {path}{new}")
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{path} isn't valid TOML: {error}") from None
    try:
        return parse_target(data, name=path.resolve().parent.name, path=str(path), today=today or datetime.date.today(), recommended=config.default_rates)
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from None


def parse_target(data: dict, name: str, path: str, today: datetime.date, recommended: dict[str, float]) -> Target:
    only_known(data, TOP_KEYS, "")

    rules_checked = data.get("rules_checked")
    # tomllib gives a TOML date (2026-12-22) as a date, and a date with a time as a datetime (a subclass of date)
    if not isinstance(rules_checked, datetime.date) or isinstance(rules_checked, datetime.datetime):
        raise ValueError(f"rules_checked ({rules_checked!r}) needs to be a date, written like 2026-12-22: the day the program's rules were last checked")
    if rules_checked > today:
        raise ValueError(f"rules_checked ({rules_checked}) is in the future")

    scope = table(data, "scope")
    only_known(scope, SCOPE_KEYS, "scope.")
    include = string_list(scope, "include", "scope.include")
    if not include:
        raise ValueError("scope.include needs at least one entry, like \"*.example.com\"")
    scope_entries = clean_scope_entries("scope.include", include)
    exclude = string_list(scope, "exclude", "scope.exclude")
    scope_exclude = clean_scope_entries("scope.exclude", exclude) if exclude else []
    if scope_exclude:
        check_exclusions(scope_entries, scope_exclude)
    paths = path_scope(scope.get("paths", []), scope_entries, scope_exclude)
    ip_ranges = []
    for entry in string_list(scope, "ip_ranges", "scope.ip_ranges"):
        try:
            ip_ranges.append(str(ipaddress.ip_network(entry.strip(), strict=False)))
        except ValueError:
            raise ValueError(f"scope.ip_ranges entry {entry!r} isn't an IP address or network like \"192.0.2.0/24\"") from None

    rules = table(data, "rules")
    if "max_rate" in rules:
        # Bifrost's decision BF11: one limit over everything would hold DNS lookups to what a program means for its web servers
        raise ValueError("rules.max_rate isn't used any more: every kind of traffic has its own limit now. Write a program's "
                         "\"10 requests per second\" as http = 10 under [rules.rate_limits]")
    only_known(rules, RULES_KEYS, "rules.")
    if "allowed" not in rules:
        raise ValueError(f"rules.allowed is missing: list the kinds of traffic the program allows, from {list(KINDS)} (an empty list allows none)")
    allowed = string_list(rules, "allowed", "rules.allowed")
    unknown = [kind for kind in allowed if kind not in KINDS]
    if unknown:
        raise ValueError(f"rules.allowed has kinds Heimdall doesn't know: {unknown}; the kinds are {list(KINDS)}")
    rate_limits, per_website = {}, None
    for kind, value in table(rules, "rate_limits", required=False).items():
        if kind == PER_WEBSITE:
            per_website = rate(value, f"rules.rate_limits.{kind}")
            continue
        if kind not in KINDS or kind == PASSIVE:
            raise ValueError(f"rules.rate_limits.{kind}: a limit is set per kind of traffic that reaches the target, one of {[k for k in KINDS if k != PASSIVE]}, or {PER_WEBSITE}")
        rate_limits[kind] = rate(value, f"rules.rate_limits.{kind}")
    for kind in (HTTP, DNS):
        if kind in allowed and kind not in rate_limits:
            raise ValueError(f"rules.rate_limits.{kind} is missing, so {kind} traffic would have no limit at all. {WHAT_IT_HOLDS[kind]}. "
                             f"Write it under [rules.rate_limits]; {kind} = {recommended[kind]:g} is a careful start when the program states none")
    parts = part_limits(rules.get("http_parts", []), scope_entries, scope_exclude)
    headers = check_headers("rules.headers", rules.get("headers", []))

    return Target(name=name, path=path, rules_checked=rules_checked, scope=scope_entries, scope_exclude=scope_exclude,
                  allowed=frozenset(allowed), paths=paths, platform=optional_text(data, "platform"), program_url=optional_text(data, "program_url"),
                  ip_ranges=ip_ranges, rate_limits=rate_limits, http_per_website=per_website, http_parts=parts, headers=list(headers),
                  notes=optional_text(data, "notes") or "")


def path_scope(blocks, scope: list[str], scope_exclude: list[str]) -> PathScope:
    # every [[scope.paths]] block says which sites it is for and what is open or closed there (decisions PA2, PA8). Kept as one entry per
    # site and path, the form the flags have too: "shop.example.com/api"
    found = {"include": [], "exclude": []}
    for block in blocks_of(blocks, "scope.paths"):
        only_known(block, PATHS_KEYS, "scope.paths.")
        sites = sites_of(block, "scope.paths")
        if not any(string_list(block, key, f"scope.paths.{key}") for key in found):
            raise ValueError(f"the scope.paths of {', '.join(sites)} have no include and no exclude, so they say nothing")
        for key, entries in found.items():
            entries += [site + path_text(path, f"scope.paths.{key}") for site in sites for path in block.get(key, [])]
    include = clean_path_entries("scope.paths.include", found["include"])
    exclude = clean_path_entries("scope.paths.exclude", found["exclude"], excluding=True)
    check_path_sites("scope.paths", include + exclude, scope, scope_exclude)
    return PathScope(tuple(include), tuple(exclude))


def part_limits(blocks, scope: list[str], scope_exclude: list[str]) -> tuple[PartLimit, ...]:
    # every [[rules.http_parts]] block is one limit, for everything in it together (decision PA6). Without paths: these sites as a whole
    limits = []
    for block in blocks_of(blocks, "rules.http_parts"):
        only_known(block, PART_KEYS, "rules.http_parts.")
        sites = sites_of(block, "rules.http_parts")
        paths = string_list(block, "paths", "rules.http_parts.paths") if "paths" in block else ["/"]
        if not paths:
            raise ValueError(f"the rules.http_parts of {', '.join(sites)} have an empty list of paths; leave it out for the whole site")
        parts = clean_path_entries("rules.http_parts", [site + path_text(path, "rules.http_parts.paths") for site in sites for path in paths])
        check_path_sites("rules.http_parts", parts, scope, scope_exclude)
        limits.append(PartLimit(PathScope(exclude=tuple(parts)), rate(block.get("rate"), "rules.http_parts.rate")))
    return tuple(limits)


def blocks_of(blocks, setting: str) -> list[dict]:
    if not isinstance(blocks, list) or not all(isinstance(block, dict) for block in blocks):
        raise ValueError(f"{setting} needs to be written as blocks, each under a line [[{setting}]]")
    return blocks


def sites_of(block: dict, setting: str) -> list[str]:
    sites = string_list(block, "sites", f"{setting}.sites")
    if not sites:
        raise ValueError(f"{setting}.sites is missing: say which sites it is about, like [\"shop.example.com\"], or [\"*\"] for the whole scope")
    if any("/" in site for site in sites):
        raise ValueError(f"{setting}.sites has {next(site for site in sites if '/' in site)!r}: a path goes on a line of its own")
    return sites


def path_text(path: str, setting: str) -> str:
    if not path.strip().startswith("/"):
        raise ValueError(f"{setting} has {path!r}: a path begins with a slash, like \"/contact\"")
    return path.strip()


def only_known(data: dict, known: tuple, prefix: str) -> None:
    unknown = [key for key in data if key not in known]
    if unknown:
        raise ValueError(f"unknown {'keys' if len(unknown) > 1 else 'key'} {[prefix + key for key in unknown]}; "
                         f"known here: {[prefix + key for key in known]}")


def table(data: dict, key: str, required: bool = True) -> dict:
    if key not in data:
        if required:
            raise ValueError(f"the [{key}] section is missing")
        return {}
    if not isinstance(data[key], dict):
        raise ValueError(f"{key} needs to be a section ([{key}]), not {data[key]!r}")
    return data[key]


def string_list(data: dict, key: str, setting: str) -> list[str]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(entry, str) for entry in value):
        raise ValueError(f"{setting} ({value!r}) needs to be a list of texts")
    return value


def rate(value, setting: str) -> float:
    # bool is refused: True would otherwise count as 1
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < math.inf:       # TOML has inf and nan too
        raise ValueError(f"{setting} ({value!r}) needs to be a number of requests per second above 0")
    return float(value)


def optional_text(data: dict, key: str) -> str | None:
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{key} ({value!r}) needs to be a text")
    return value or None


def stale_rules_warning(target: Target, max_age_days: int, today: datetime.date | None = None) -> str | None:
    # decision R9: programs change their scope and rules, so an old check may no longer hold
    age = ((today or datetime.date.today()) - target.rules_checked).days
    if age <= max_age_days:
        return None
    return (f"warning: {target.name}'s rules were last checked {age} days ago ({target.rules_checked}); check the program's page "
            f"and update rules_checked in {target.path}")


TEMPLATE = '''# The target file for {name}: the program's scope and rules, copied from its page. Every module given
# `--target {name}` takes its scope and headers from here and is held to these rules (Heimdall in the vault).
platform = ""                       # e.g. "HackerOne", "Bugcrowd", "Intigriti", "independent"
program_url = ""
rules_checked = {today}             # the day you last checked the program's page; update it when you check again
notes = """
"""

[scope]
# Copy the entries as the program writes them. "*.example.com" covers every name below example.com, but not example.com
# itself; "example.com" covers only that one name. So when the program means both, list both.
include = []                        # e.g. ["*.example.com", "example.com", "app.example.net"]
exclude = []                        # out of scope, read the same way: ["corp.example.com", "*.corp.example.com"] closes off all of corp
ip_ranges = []                      # e.g. "192.0.2.0/24"; no module uses them yet

# Only a part of a website in or out of scope? A block per rule. sites: names, "*.example.com", or "*" for every site in scope.
# A path covers everything below it, and a star in it stands for any text ("/*contact*"). A site without an include is open
# as a whole, and what is excluded is never asked for. Such blocks go below everything else about the scope.
# [[scope.paths]]
# sites = ["shop.example.com"]
# include = ["/api"]
#
# [[scope.paths]]
# sites = ["*"]
# exclude = ["/contact"]

[rules]
# The kinds of traffic the program allows: "passive", "dns", "http", "port_scan", "active_testing".
# Empty allows none: no module runs against this target until you fill it in.
allowed = []
headers = []                        # required headers, e.g. ["X-Bug-Bounty: yourhandle"]; a "User-Agent: ..." entry replaces ours

# The most per second, per kind of traffic. http and dns need one when they are allowed. http: requests to all websites together; "10
# requests per second" on a program's page is about these. dns: lookups, most of which go to public resolvers, so it can be far higher.
# When the program states no limit, these are a careful start.
[rules.rate_limits]
http = {http:g}
dns = {dns:g}
# http_per_website = 5              # for each website (a name, with all its ports) by itself
#
# A limit for a part of a website, or for a few of them together. A request counts for every limit it falls under
# [[rules.http_parts]]
# sites = ["shop.example.com"]
# paths = ["/api"]                  # leave this line out for the whole site
# rate = 1
'''


def write_template(name: str, config: HeimdallConfig, today: datetime.date | None = None) -> pathlib.Path:
    # a new target folder with a commented target.toml to fill in; never overwrites an existing one
    if not NAME_RE.fullmatch(name):
        raise ValueError(f"{name!r} isn't a target name: lower-case letters, digits, '.', '_' and '-', starting with a letter or digit")
    if name.endswith(".toml"):
        raise ValueError(f"{name!r} can't be a target's name: --target takes anything that ends in .toml as the path of a file")
    path = pathlib.Path(config.targets_path) / name / TARGET_FILE
    if path.exists():
        raise ValueError(f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TEMPLATE.format(name=name, today=today or datetime.date.today(), **config.default_rates))
    return path
