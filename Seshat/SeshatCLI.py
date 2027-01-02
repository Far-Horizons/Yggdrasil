import argparse
import pathlib
from Heimdall.HeimdallIO import load_target
from Heimdall.HeimdallRules import PATHS, SCOPE, SCOPE_EXCLUDE, hold_to_target, paths_for
from Seshat.SeshatConfig import SeshatConfig
from common.path_scope import PathScope

# Every flag is named after the SeshatConfig setting it belongs to (argparse turns "--output-path" into args.output_path),
# and none has a default here: None means "not given", so build_config() can tell a real value apart from a flag left out.

NOT_SETTINGS = ("cfg_path", "target")     # arguments that aren't settings in SeshatConfig


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="seshat", description="Seshat: what kept pages and scripts mention: names, addresses, forms and parameters. Reads what wasn't read before. Sends nothing",
                                     epilog="seshat mark MENTIONS_JSON marks afterwards what a run read (seshat mark --help)")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default seshat_config.json")
    parser.add_argument("--target", metavar="NAME|PATH", help="a target (Heimdall): its copies are read, and its scope says what is in scope")

    scope = parser.add_argument_group("Scope settings")
    scope.add_argument("--scope", nargs="+", metavar="DOMAIN", help="what is in scope, as a program page writes it: '*.example.com' (in quotes) covers every name below example.com, example.com only that one name. Texts of visits outside it aren't read, and every mention says whether it is in it")
    scope.add_argument("--scope-exclude", nargs="+", metavar="DOMAIN", help="what is out of scope even inside a scope entry, read the same way")
    scope.add_argument("--path-scope", nargs="+", metavar="SITE/PATH", help="only this part of a website is in scope: shop.example.com/api. '*.example.com/api' (in quotes) is about every site below example.com, '*/api' about every site in scope; a star in the path stands for any text. With --target it can only narrow")
    scope.add_argument("--path-exclude", nargs="+", metavar="SITE/PATH", help="the parts of websites that are out of scope, written the same way: '*/contact'")

    reading = parser.add_argument_group("What is read")
    reading.add_argument("--copies-path", metavar="FOLDER", help="where Fulla keeps the copies, when that isn't with the target (--target)")
    reading.add_argument("--mark", action=argparse.BooleanOptionalAction, help="mark what was read, so the next run leaves it out (default: no)")
    reading.add_argument("--text-time", type=float, metavar="SECONDS", help="how long reading one text may take; after that it is only searched as text (default 20)")
    reading.add_argument("--text-memory", type=int, metavar="MB", help="how much memory reading one text may take (default 1024)")
    reading.add_argument("--at-once", type=int, metavar="N", help="how many texts are read at the same time (default 4)")

    output = parser.add_argument_group("Output settings")
    output.add_argument("--output-path", metavar="PATH", help="JSON file the result is written to (default Seshat/outputs/mentions.json)")
    output.add_argument("-s", "--silent", action=argparse.BooleanOptionalAction, help="no progress, summary or other information on stderr; errors still show")
    output.add_argument("--output", choices=["rich", "plain", "events"], help="rich: a live dashboard (default; plain lines anyway when stderr isn't a terminal); plain: lines of text; events: one JSON line per event on stdout, and instructions as JSON lines on stdin, for a program that runs this (when stdin closes, the run stops)")
    output.add_argument("-v", "--verbose", action="count", help="more of everything in the report; with the rich style also events above the dashboard")
    return parser.parse_args(argv)


def parse_mark_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="seshat mark", description="Mark the copies a run read, so the next run leaves them out. Skuld does this once the result is in the store")
    parser.add_argument("mentions_path", metavar="MENTIONS_JSON", help="the mentions.json of that run")
    parser.add_argument("--target", metavar="NAME|PATH", help="the target whose copies they are; without it, the folder that the file names")
    parser.add_argument("--copies-path", metavar="FOLDER", help="where the copies are, when that is somewhere else")
    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> SeshatConfig:
    overrides = {key: value for key, value in vars(args).items() if key not in NOT_SETTINGS and value is not None}

    def build(settings: dict) -> SeshatConfig:
        return SeshatConfig.from_json(cfg_path=args.cfg_path, override=settings)

    if args.target is None:
        return build(overrides)
    # with a target (Heimdall): its scope. No kinds of traffic, since none is sent
    return hold_to_target(args.target, overrides, build, module="Seshat", kinds=lambda config: set(), takes=(SCOPE, SCOPE_EXCLUDE, *PATHS), own=SeshatConfig.settings_in(args.cfg_path))


def build_paths(args: argparse.Namespace, config: SeshatConfig) -> tuple[PathScope, ...]:
    # which parts of websites are in scope: the run's own rules, and the target's
    return paths_for(config, load_target(args.target) if args.target is not None else None)


def target_folder(args: argparse.Namespace) -> pathlib.Path | None:
    # the target's own folder, where its copies are
    return pathlib.Path(load_target(args.target).path).parent if args.target is not None else None
