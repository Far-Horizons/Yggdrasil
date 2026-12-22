# Heimdall's files: finding, reading and checking a target file, and writing a new one from the template.
# Every field is checked as it's read, and a key Heimdall doesn't know is refused: a typo like "max_rte" would otherwise
# drop a rule without a sign.
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallTarget import KINDS, PASSIVE, Target
from common.headers import check_headers
from common.scope_settings import check_exclusions, clean_scope_entries
import datetime
import ipaddress
import pathlib
import re
import tomllib

TARGET_FILE = "target.toml"
NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]*")   # a target's name is its folder's name: no slashes, no leading dot

TOP_KEYS = ("platform", "program_url", "rules_checked", "notes", "scope", "rules")
SCOPE_KEYS = ("include", "exclude", "ip_ranges")
RULES_KEYS = ("allowed", "headers", "max_rate", "rate_limits")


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
        return parse_target(data, name=path.parent.name, path=str(path), today=today or datetime.date.today())
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from None


def parse_target(data: dict, name: str, path: str, today: datetime.date) -> Target:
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
    exact = [entry for entry in include if not entry.strip().startswith("*.")]
    if exact:
        # decision R5 C: every scope entry covers everything below it, so an exact host taken as one would send traffic
        # to names the program never put in scope. Refused until exact hosts get their own step (see the ROADMAP)
        raise ValueError(f"scope.include has entries without \"*.\": {exact}. Exact hosts (only that name, nothing below it) "
                         f"aren't supported yet: write \"*.name\" only if the program's scope covers everything below it, otherwise leave the entry out")
    scope_entries = clean_scope_entries("scope.include", include)
    # exclusions may be written either way: an exclusion covering more than the program's (a whole subtree) is the safe direction
    exclude = string_list(scope, "exclude", "scope.exclude")
    scope_exclude = clean_scope_entries("scope.exclude", exclude) if exclude else []
    if scope_exclude:
        check_exclusions(scope_entries, scope_exclude)
    ip_ranges = []
    for entry in string_list(scope, "ip_ranges", "scope.ip_ranges"):
        try:
            ip_ranges.append(str(ipaddress.ip_network(entry.strip(), strict=False)))
        except ValueError:
            raise ValueError(f"scope.ip_ranges entry {entry!r} isn't an IP address or network like \"192.0.2.0/24\"") from None

    rules = table(data, "rules")
    only_known(rules, RULES_KEYS, "rules.")
    if "allowed" not in rules:
        raise ValueError(f"rules.allowed is missing: list the kinds of traffic the program allows, from {list(KINDS)} (an empty list allows none)")
    allowed = string_list(rules, "allowed", "rules.allowed")
    unknown = [kind for kind in allowed if kind not in KINDS]
    if unknown:
        raise ValueError(f"rules.allowed has kinds Heimdall doesn't know: {unknown}; the kinds are {list(KINDS)}")
    max_rate = rate(rules.get("max_rate"), "rules.max_rate")
    rate_limits = {}
    for kind, value in table(rules, "rate_limits", required=False).items():
        if kind not in KINDS or kind == PASSIVE:
            raise ValueError(f"rules.rate_limits.{kind}: a limit is set per kind of traffic that reaches the target, one of {[k for k in KINDS if k != PASSIVE]}")
        rate_limits[kind] = rate(value, f"rules.rate_limits.{kind}")
    headers = check_headers("rules.headers", rules.get("headers", []))

    return Target(name=name, path=path, rules_checked=rules_checked, scope=scope_entries, scope_exclude=scope_exclude,
                  allowed=frozenset(allowed), platform=optional_text(data, "platform"), program_url=optional_text(data, "program_url"),
                  ip_ranges=ip_ranges, max_rate=max_rate, rate_limits=rate_limits, headers=list(headers),
                  notes=optional_text(data, "notes") or "")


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


def rate(value, setting: str) -> float | None:
    # None: no limit stated (decision P6). bool is refused: True would otherwise count as 1
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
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
# Wildcard entries only for now: "*.example.com" covers example.com and everything below it.
# A program's exact hosts ("app.example.com" alone, nothing below it) can't be used yet: leave them out.
include = []
exclude = []                        # out of scope, each with everything below it, e.g. "*.corp.example.com" or "vpn.example.com"
ip_ranges = []                      # e.g. "192.0.2.0/24"; no module uses them yet

[rules]
# The kinds of traffic the program allows: "passive", "dns", "http", "port_scan", "active_testing".
# Empty allows none: no module runs against this target until you fill it in.
allowed = []
headers = []                        # required headers, e.g. ["X-Bug-Bounty: yourhandle"]; a "User-Agent: ..." entry replaces ours
# max_rate = 10                     # the most requests per second reaching the target, if the program states a limit

# Limits per kind, if the program states them; they win over max_rate for that kind:
# [rules.rate_limits]
# http = 5
'''


def write_template(name: str, config: HeimdallConfig, today: datetime.date | None = None) -> pathlib.Path:
    # a new target folder with a commented target.toml to fill in; never overwrites an existing one
    if not NAME_RE.fullmatch(name):
        raise ValueError(f"{name!r} isn't a target name: lower-case letters, digits, '.', '_' and '-', starting with a letter or digit")
    path = pathlib.Path(config.targets_path) / name / TARGET_FILE
    if path.exists():
        raise ValueError(f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TEMPLATE.format(name=name, today=today or datetime.date.today()))
    return path
