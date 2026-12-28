# Holding a module to a target's rules. What the target provides (scope, exclusions, headers) goes between the module's
# config file and its flags; what it limits (the kinds of traffic, rates) is checked after every layer, on the settings
# the module will really use (decisions R6, R7, P3, P4).
#
# What is left of a target after that is what Bifrost, the gate, holds every request to: rules_for makes it from the finished config.
#
# A module uses one function, hold_to_target, from its build_config:
#   config = hold_to_target(args.target, overrides, build, module="Huginn", kinds=..., caps=[...])
# build(settings) builds the module's config from a dict of settings laid over its config file, exactly as it does
# without a target; overrides are the flags given on the command line.
from dataclasses import dataclass
from typing import Callable
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallIO import load_target, stale_rules_warning
from Heimdall.HeimdallTarget import DNS, KINDS, Target
from common.display import messages
from common.headers import check_headers, header_name
from common.path_scope import PathScope, in_path_scope, split_path_entry
from common.path_settings import clean_path_entries, reaches
from common.scope import clean_scope_entry, covers
import math
import pathlib

SCOPE = "scope"
SCOPE_EXCLUDE = "scope_exclude"
HEADERS = "headers"
PATH_SCOPE, PATH_EXCLUDE = PATHS = ("path_scope", "path_exclude")


@dataclass
class Cap:
    """A setting a target's rate limit holds: setting (its name in the config file and as a flag, e.g. "resolver_rate"),
    kind (whose limit holds it, e.g. "dns"), read (its value in a built config; None when the module won't use it this
    run), whole (the setting takes whole numbers: a limit of 2.5/s becomes 2), and least: the setting that says how low it may
    go by itself, and its value. That one is lowered along with it, or the two would contradict each other."""
    setting: str
    kind: str
    read: Callable[[object], float | None]
    whole: bool = False
    least: tuple[str, Callable[[object], float]] | None = None


def flag(setting: str) -> str:
    return "--" + setting.replace("_", "-")


def require(target: Target, kinds: set[str], module: str) -> None:
    # decision R6a: a module whose kind of traffic the program doesn't allow doesn't run at all
    refused = [kind for kind in KINDS if kind in kinds and not target.allows(kind)]
    if refused:
        allowed = ", ".join(kind for kind in KINDS if target.allows(kind)) or "nothing"
        raise ValueError(f"{target.name}'s rules don't allow {' or '.join(refused)} traffic, which {module} sends "
                         f"(allowed: {allowed}; {target.path})")


def provided(target: Target, overrides: dict, takes: tuple[str, ...], own: dict | None = None) -> dict:
    # the settings the target gives this module, with the flags folded in where they may change them:
    # --scope may only narrow the target's scope, --scope-exclude adds exclusions (P3), --header adds headers (P4). Exclusions and
    # headers in the module's config file (own) are added in the same way, when there is no flag for them (the logic review's RV11)
    values, own = {}, own or {}
    if SCOPE in takes:
        scope = target.scope
        if overrides.get(SCOPE):
            scope = [clean_scope_entry(entry) for entry in overrides[SCOPE]]
            outside = [entry for entry in scope if not any(covers(own, entry) for own in target.scope)]
            if outside:
                raise ValueError(f"--scope {' '.join(outside)} lies outside {target.name}'s scope "
                                 f"({', '.join(target.scope)}); with --target, --scope can only narrow it")
            excluded = [entry for entry in scope if any(covers(exclusion, entry) for exclusion in target.scope_exclude)]
            if excluded:
                raise ValueError(f"--scope {' '.join(excluded)} is excluded by {target.name}'s scope.exclude ({target.path})")
        values[SCOPE] = scope
        # the target's exclusions that still lie inside the (possibly narrowed) scope, then the ones from the flag
        exclusions = [exclusion for exclusion in target.scope_exclude if any(covers(entry, exclusion) for entry in scope)]
        if SCOPE_EXCLUDE in overrides:
            exclusions += overrides[SCOPE_EXCLUDE] or []
        else:
            # a config file is for every target, so it can have exclusions that are about another one
            of_file = [clean_scope_entry(entry) for entry in own.get(SCOPE_EXCLUDE) or []]
            exclusions += [entry for entry in of_file if entry not in exclusions and any(covers(of_scope, entry) for of_scope in scope)]
        values[SCOPE_EXCLUDE] = exclusions or None      # modules take None for "no exclusions"
    # the target's own path rules don't go into the config: they stay a set of their own (rules_for), and an address needs a yes from both
    for setting in PATHS:
        if setting not in takes:
            continue
        if setting in overrides:
            values[setting] = clean_path_entries(flag(setting), overrides[setting], excluding=setting == PATH_EXCLUDE) or None
        else:
            of_file = clean_path_entries(f"{setting} in the config file", own.get(setting) or [], excluding=setting == PATH_EXCLUDE)
            values[setting] = [entry for entry in of_file if reaches(split_path_entry(entry)[0], values[SCOPE], values[SCOPE_EXCLUDE])] or None
    if PATH_SCOPE in overrides and PATH_SCOPE in takes:
        closed = [entry for entry in values[PATH_SCOPE] or [] if "*" not in entry and not in_path_scope((target.paths,), *split_path_entry(entry))]
        if closed:
            raise ValueError(f"--path-scope {' '.join(closed)} isn't in {target.name}'s path scope; with --target, --path-scope can only narrow it ({target.path})")
    if HEADERS in takes:
        extra = check_headers("--header", overrides[HEADERS] or []) if HEADERS in overrides else check_headers("headers in the config file", own.get(HEADERS) or [])
        required = {header_name(header) for header in target.headers}
        replacing = [header for header in extra if header_name(header) in required]
        if replacing:
            raise ValueError(f"the header{'s' if len(replacing) > 1 else ''} {replacing} would replace a header {target.name}'s rules require "
                             f"({', '.join(target.headers)}; {target.path})")
        values[HEADERS] = target.headers + extra
    return values


def apply_target(target: Target, overrides: dict, build: Callable[[dict], object], module: str,
                 kinds: Callable[[object], set[str]], takes: tuple[str, ...] = (SCOPE, SCOPE_EXCLUDE),
                 caps: tuple[Cap, ...] = (), own: dict | None = None) -> tuple[object, list[str]]:
    # the module's config held to the target, and the lines that say what was changed. own: what is in the module's config file
    settings = overrides | provided(target, overrides, takes, own)
    config = build(settings)
    require(target, kinds(config), module)

    lowered = {}
    notes = []
    for cap in caps:
        limit = target.rate_limit(cap.kind)
        value = cap.read(config)
        if limit is None or value is None or value <= limit:
            continue
        if cap.setting in overrides:
            # decision R7: an explicit choice that breaks the rules is a mistake worth stopping for
            raise ValueError(f"{flag(cap.setting)} {value:g} breaks {target.name}'s rules: {cap.kind} traffic at most "
                             f"{limit:g} per second ({target.path})")
        new = math.floor(limit) if cap.whole else limit
        if new <= 0:
            raise ValueError(f"{target.name}'s {cap.kind} limit of {limit:g} per second is below what {module} can go "
                             f"({cap.setting} takes whole numbers from 1)")
        lowered[cap.setting] = new
        notes.append(f"{cap.setting} lowered from {value:g} to {new:g}: {target.name}'s rules allow {cap.kind} traffic "
                     f"at most {limit:g} per second")
        if cap.least is not None and (least := cap.least[1](config)) > new:
            if cap.least[0] in overrides:
                raise ValueError(f"{flag(cap.least[0])} {least:g} breaks {target.name}'s rules: {cap.kind} traffic at most {limit:g} per second ({target.path})")
            lowered[cap.least[0]] = new
            notes.append(f"{cap.least[0]} lowered from {least:g} to {new:g} along with it")
    if lowered:
        config = build(settings | lowered)
    return config, notes


def hold_to_target(target_arg: str, overrides: dict, build: Callable[[dict], object], module: str,
                   kinds: Callable[[object], set[str]], takes: tuple[str, ...] = (SCOPE, SCOPE_EXCLUDE),
                   caps: tuple[Cap, ...] = (), heimdall: HeimdallConfig | None = None, own: dict | None = None):
    # --target NAME|PATH for a module: load the target (with Heimdall's own settings), apply it, and say what happened:
    # a stale-rules warning always shows (an error line), the lowered settings unless the module is silent
    heimdall = heimdall if heimdall is not None else HeimdallConfig.from_json()
    target = load_target(target_arg, heimdall)
    config, notes = apply_target(target, overrides, build, module, kinds, takes, caps, own)
    console = messages(config)
    warning = stale_rules_warning(target, heimdall.rules_max_age_days)
    if warning is not None:
        console.error(warning)
    console.info(f"Target {target.name}: scope and rules from {target.path}")
    for note in notes:
        console.info(note)
    return config


def rules_for(config, target: str | None, heimdall: HeimdallConfig | None = None) -> Rules:
    # the rules of a run, from the module's finished config: its scope is the target's already, maybe narrowed with --scope
    # (hold_to_target), and its headers are the target's and the ones from --header. target: --target NAME|PATH, or None
    own = {"scope": config.scope, "scope_exclude": config.scope_exclude, "headers": list(getattr(config, "headers", None) or [])}
    heimdall = heimdall if heimdall is not None else HeimdallConfig.from_json()
    own["max_rest"] = heimdall.max_rest_hours * 3600
    if target is None:
        # no file that says how fast: Heimdall's own defaults, unless the run has a rate of its own (decision PA12 in commonPathScope)
        rates = {kind: rate for kind, rate in heimdall.default_rates.items() if not own_rate(config, kind)}
        return Rules(**own, paths=paths_for(config, None), rate_limits=rates)
    loaded = load_target(target, heimdall)
    own["paths"] = paths_for(config, loaded)
    return Rules(**own, target=loaded.name, folder=pathlib.Path(loaded.path).parent, allowed=loaded.allowed, rate_limits=dict(loaded.rate_limits),
                 http_per_website=loaded.http_per_website, http_parts=loaded.http_parts)


def own_rate(config, kind: str) -> bool:
    # whether the run holds this kind of traffic to a rate of its own. Huginn always does (resolver_rate), so Proteus too, which passes that on
    if kind == DNS:
        return hasattr(config, "resolver_rate") or hasattr(config, "huginn_settings")
    return getattr(config, "http_rate", None) is not None


def paths_for(config, target: Target | None) -> tuple[PathScope, ...]:
    """The path rules of a run: its own (--path-scope, --path-exclude), and then the target's. Sets without a rule are left out."""
    own = PathScope(tuple(getattr(config, PATH_SCOPE, None) or ()), tuple(getattr(config, PATH_EXCLUDE, None) or ()))
    return tuple(rules for rules in (own, target.paths if target is not None else PathScope()) if rules != PathScope())
