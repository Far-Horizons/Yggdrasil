# What a target's pipelines are: reading and checking its pipeline.toml (decisions OR3, OR4, OR11), and the steps they are
# made of. Every mistake is found here, when the file is read, not halfway through a run.
from dataclasses import dataclass, field
import datetime
import pathlib
import re
import tomllib

PIPELINE_FILE = "pipeline.toml"
NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")
UNITS = {"m": 60, "h": 3600, "d": 86400}
LONGEST_WAIT = datetime.timedelta(days=366)      # between two runs: more is a typo, and very much more is no date any more

RESOLVED, TAKEOVER, CHANGES, COLLECTED, WEB, TECHNOLOGIES, LOOKS, MENTIONS = "resolved", "takeover", "changes", "collected", "web", "technologies", "looks", "mentions"     # the formats steps make and need


@dataclass(frozen=True)
class Step:
    """One module as a step: what it makes, what it needs, and how its command takes its files."""
    module: str                     # the package, run with python -m
    makes: str                      # the format of its output file
    output_flag: str
    needs: str | None = None        # the format of the file it reads: from an earlier step, or, for RESOLVED, what the store last knew
    takes_known: str | None = None  # how it takes the file of known names: a flag, or "" for a plain argument
    takes_collected: str | None = None      # how it takes the file of names that outside sources know (Vor): it finds out which exist
    words_flag: str | None = None   # how it takes a file of names that only give their words: the same names, for a module that guesses
    previous_flag: str | None = None    # how it takes its own file of the last time, to go on from
    takes_pool: bool = False        # it can spread its lookups over a list of public resolvers (resolvers_path)
    checks_network: bool = True     # it looks at the network itself before it sends anything (its setting network_check)
    takes_signatures: bool = False  # it recognises software by lists that can be updated (Skuld's signatures_update)
    reads_store: bool = False       # it works with what the other steps brought into the store, so it comes last, and has nothing to do in a test
    keeps_copies: bool = False      # the pages it gets are kept with the target (Fulla)
    reads_copies: bool = False      # it reads those, whoever got them, so it comes after every step that gets some
    marks: bool = False             # once its result is in the store, its command `mark` says which copies were read, so the next run leaves them out (Seshat's decision RD10)
    settings: dict = field(default_factory=dict)        # what it always gets when Skuld runs it


# Adding a module to the pipelines is adding it here
STEPS = {
    "vor": Step("Vor", makes=COLLECTED, output_flag="--output-path", previous_flag="--previous", settings={"names_path": None}),
    "proteus": Step("Proteus", makes=RESOLVED, output_flag="--resolved-path", takes_known="", words_flag="--words-path", takes_pool=True, settings={"gen_domains_path": None, "resolve": True}),
    "huginn": Step("Huginn", makes=RESOLVED, output_flag="--resolved-path", takes_known="--known", takes_collected="--collected", takes_pool=True),
    "charon": Step("Charon", makes=TAKEOVER, output_flag="--output-path", needs=RESOLVED, keeps_copies=True),
    "muninn": Step("Muninn", makes=WEB, output_flag="--output-path", needs=RESOLVED, keeps_copies=True),
    "kuebiko": Step("Kuebiko", makes=TECHNOLOGIES, output_flag="--output-path", needs=WEB, takes_signatures=True, checks_network=False),
    "eidolon": Step("Eidolon", makes=LOOKS, output_flag="--output-path", needs=WEB, previous_flag="--previous", keeps_copies=True),
    "seshat": Step("Seshat", makes=MENTIONS, output_flag="--output-path", reads_copies=True, marks=True, checks_network=False, settings={"mark": False}),
    "argus": Step("Argus", makes=CHANGES, output_flag="--output-path", reads_store=True, checks_network=False),
}
# settings that are Skuld's to decide, or the target's (its scope and rules come in through --target)
NOT_IN_A_PIPELINE = {"scope", "scope_exclude", "known_path", "collected_path", "resolved_path", "output_path", "gen_domains_path", "names_path", "words_path", "resolve", "copies_path", "mark", "output", "silent"}


@dataclass(frozen=True)
class Pipeline:
    name: str
    steps: tuple[str, ...]
    every: datetime.timedelta
    priority: int = 0
    settings: dict[str, dict] = field(default_factory=dict)     # per step, as in the module's own config file


@dataclass(frozen=True)
class TargetPlan:
    target: str
    folder: pathlib.Path                # the target's folder, with its target.toml and pipeline.toml
    known: pathlib.Path | None          # the file of known names, when there is one
    pipelines: dict[str, Pipeline]


# what a pipeline.toml without any [pipelines] means (decision SK5, Vor's CO11, Muninn's HP11, Kuebiko's TC10, Eidolon's SH15 and Seshat's RD6)
DEFAULT_PIPELINES = {
    "check": {"every": "6h", "steps": ["huginn", "charon", "argus"]},
    "collect": {"every": "1d", "steps": ["vor", "huginn", "charon", "muninn", "kuebiko", "eidolon", "seshat", "argus"]},
    "full": {"every": "7d", "steps": ["proteus", "charon", "muninn", "kuebiko", "eidolon", "seshat", "argus"]},
}


def load_plan(folder: pathlib.Path) -> TargetPlan:
    path = folder / PIPELINE_FILE
    if not path.is_file():
        raise ValueError(f"{folder.name} has no {PIPELINE_FILE}, so it isn't scanned; `skuld add {folder.name}` makes one")
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{path} isn't valid TOML: {error}") from None
    try:
        return parse_plan(data, folder)
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from None


def parse_plan(data: dict, folder: pathlib.Path) -> TargetPlan:
    only_known(data, ("known", "pipelines"), "")
    known = folder / "known.txt"
    if "known" in data:
        if not isinstance(data["known"], str):
            raise ValueError(f"known ({data['known']!r}) needs to be a file name")
        known = folder / data["known"]
        if not known.is_file():
            raise ValueError(f"known: {known} doesn't exist")
    pipelines = data.get("pipelines", DEFAULT_PIPELINES)
    if not isinstance(pipelines, dict) or not pipelines:
        raise ValueError("pipelines needs at least one section like [pipelines.check]")
    return TargetPlan(target=folder.name, folder=folder, known=known if known.is_file() else None,
                      pipelines={name: parse_pipeline(name, section) for name, section in pipelines.items()})


def parse_pipeline(name: str, data) -> Pipeline:
    where = f"pipelines.{name}"
    if not NAME_RE.fullmatch(name):
        raise ValueError(f"{where}: a pipeline's name is lower-case letters, digits, '_' and '-'")
    if not isinstance(data, dict):
        raise ValueError(f"{where} needs to be a section ([{where}])")
    only_known(data, ("every", "steps", "priority", *STEPS), f"{where}.")
    for key in ("every", "steps"):
        if key not in data:
            raise ValueError(f"{where}.{key} is missing")
    priority = data.get("priority", 0)
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise ValueError(f"{where}.priority ({priority!r}) needs to be a whole number")
    steps = parse_steps(data["steps"], f"{where}.steps")
    settings = {}
    for step in STEPS:
        if step not in data:
            continue
        if step not in steps:
            raise ValueError(f"{where}.{step} has settings for a step this pipeline doesn't have")
        if not isinstance(data[step], dict):
            raise ValueError(f"{where}.{step} needs to be a section with {step}'s settings")
        taken = sorted(NOT_IN_A_PIPELINE & set(data[step]))
        if taken:
            raise ValueError(f"{where}.{step}: {', '.join(taken)} can't be set here (the scope is in target.toml, the files are up to Skuld)")
        settings[step] = data[step]
    return Pipeline(name=name, steps=steps, every=parse_every(data["every"], f"{where}.every"), priority=priority, settings=settings)


def parse_steps(steps, where: str) -> tuple[str, ...]:
    if not isinstance(steps, list) or not steps:
        raise ValueError(f"{where} needs to be a list of at least one step, from {', '.join(STEPS)}")
    unknown = [step for step in steps if step not in STEPS]
    if unknown:
        raise ValueError(f"{where} has steps Skuld doesn't know: {unknown}; it knows {', '.join(STEPS)}")
    if len(set(steps)) != len(steps):
        raise ValueError(f"{where} has a step twice")
    for i, name in enumerate(steps):
        # what a step needs has to be made before it. When no step here makes it, the store's last knowledge is used, which it
        # only has as a resolved.json
        need = STEPS[name].needs
        makers = [other for other in steps if STEPS[other].makes == need]
        if need is not None and makers and not any(maker in steps[:i] for maker in makers):
            raise ValueError(f"{where}: {name} reads what {' and '.join(makers)} makes, so it has to come after it")
        if need not in (None, RESOLVED) and not makers:
            raise ValueError(f"{where}: {name} reads what {' or '.join(other for other in STEPS if STEPS[other].makes == need)} makes, so that has to be in it as well, before {name}")
        users = [other for other in steps[:i] if STEPS[name].makes == COLLECTED and (STEPS[other].takes_collected or STEPS[other].words_flag)]
        if users:
            raise ValueError(f"{where}: {name} finds names that {' and '.join(users)} works with, so it has to come before it")
        getting = [other for other in steps[i + 1:] if STEPS[other].keeps_copies]
        if STEPS[name].reads_copies and getting:
            raise ValueError(f"{where}: {name} reads the pages that {' and '.join(getting)} gets, so it has to come after that")
        later = [other for other in steps[i + 1:] if not STEPS[other].reads_store]
        if STEPS[name].reads_store and later:
            raise ValueError(f"{where}: {name} compares what the other steps found, so it has to come after {' and '.join(later)}")
    return tuple(steps)


def parse_every(text, where: str) -> datetime.timedelta:
    match = re.fullmatch(r"([1-9][0-9]*)([mhd])", text) if isinstance(text, str) else None
    if match is None:
        raise ValueError(f"{where} ({text!r}) needs to be a time like \"30m\", \"6h\" or \"7d\"")
    seconds = int(match.group(1)) * UNITS[match.group(2)]
    if seconds > LONGEST_WAIT.total_seconds():
        raise ValueError(f"{where} ({text}) is too long: at most {LONGEST_WAIT.days}d")
    return datetime.timedelta(seconds=seconds)


def only_known(data: dict, known: tuple, prefix: str) -> None:
    unknown = [key for key in data if key not in known]
    if unknown:
        raise ValueError(f"unknown: {', '.join(prefix + key for key in unknown)}; known here: {', '.join(prefix + key for key in known)}")


TEMPLATE = '''# How often {name} is scanned, and with what (Skuld in the vault). While this file is here, Skuld's service scans it.
# The program's scope and rules are in target.toml, and hold whatever is set here.
known = "known.txt"                 # names known already, one per line; the ones the store has seen are added by themselves

[pipelines.check]                   # only the known names
every = "6h"                        # "30m", "6h", "7d"
steps = ["huginn", "charon", "argus"]   # argus says what changed: without it there are no messages about new names or takeovers

[pipelines.collect]                 # asks outside sources for names first (needs "passive" in target.toml)
every = "1d"
steps = ["vor", "huginn", "charon", "muninn", "kuebiko", "eidolon", "seshat", "argus"]  # muninn asks every name for its front page, kuebiko says what software that is, eidolon makes a picture, seshat reads what all of that mentions

[pipelines.full]                    # with guesses
every = "7d"
steps = ["proteus", "charon", "muninn", "kuebiko", "eidolon", "seshat", "argus"]
priority = 0                        # higher goes first when several are due

# A module's settings for one pipeline, as in its own config file:
# [pipelines.full.proteus]
# resolver_rate = 1000
# trusted_rate = 100
'''


def write_template(folder: pathlib.Path) -> pathlib.Path:
    path = folder / PIPELINE_FILE
    if path.exists():
        raise ValueError(f"{path} already exists")
    path.write_text(TEMPLATE.format(name=folder.name))
    known = folder / "known.txt"
    if not known.exists():
        known.write_text("")
    return path
