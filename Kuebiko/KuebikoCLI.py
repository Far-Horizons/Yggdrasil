import argparse
import pathlib
from Heimdall.HeimdallIO import load_target
from Heimdall.HeimdallRules import PATHS, SCOPE, SCOPE_EXCLUDE, hold_to_target, paths_for
from common.path_scope import PathScope
from Kuebiko.KuebikoConfig import KuebikoConfig

# Every flag is named after the KuebikoConfig setting it belongs to (argparse turns "--output-path" into args.output_path),
# and none has a default here: None means "not given", so build_config() can tell a real value apart from a flag left out.

NOT_SETTINGS = ("input_path", "cfg_path", "target")     # arguments that aren't settings in KuebikoConfig


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="kuebiko", description="Kuebiko: which software runs each website, from what Muninn kept. Sends nothing",
                                     epilog="kuebiko update gets the public lists of signatures it recognises software by (kuebiko update --help)")
    parser.add_argument("input_path", metavar="WEB_JSON", help="the web.json Muninn wrote; the pages are the ones Fulla keeps for the target")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default kuebiko_config.json")
    parser.add_argument("--target", metavar="NAME|PATH", help="a target (Heimdall): sites outside its scope are left out")

    scope = parser.add_argument_group("Scope settings")
    # nargs="+" takes every following argument that isn't a flag, so WEB_JSON has to come before these flags
    scope.add_argument("--scope", nargs="+", metavar="DOMAIN", help="only sites in this scope, as a program page writes it: '*.example.com' (in quotes) covers every name below example.com, example.com only that one name. Without it: every site in the file. Put WEB_JSON before this flag")
    scope.add_argument("--scope-exclude", nargs="+", metavar="DOMAIN", help="what is out of scope even inside a scope entry, read the same way")
    scope.add_argument("--path-scope", nargs="+", metavar="SITE/PATH", help="only sites that were asked for in this part of a website: shop.example.com/api. '*.example.com/api' (in quotes) is about every site below example.com, '*/api' about every site in scope; a star in the path stands for any text. A site it says nothing about is open as a whole. With --target it can only narrow. Put WEB_JSON before this flag")
    scope.add_argument("--path-exclude", nargs="+", metavar="SITE/PATH", help="the parts of websites that are out of scope, written the same way: '*/contact'")

    parser.add_argument("--copies-path", metavar="FOLDER", help="where Fulla keeps the pages, when that isn't with the target (--target) or next to WEB_JSON")

    signatures = parser.add_argument_group("Signatures")
    signatures.add_argument("--lists-path", metavar="FOLDER", help="where the public lists are (default Kuebiko/lists)")
    signatures.add_argument("--own-list", metavar="FILE", help="our own list, which wins from the public ones (default Kuebiko/own_signatures.json)")
    signatures.add_argument("--max-age-days", type=int, metavar="N", help="warn when the public lists were fetched longer ago (default 30)")

    reported = parser.add_argument_group("What is reported")
    reported.add_argument("--min-certainty", type=int, metavar="PERCENT", help="leave out software that is less certain (default 50)")
    reported.add_argument("--hidden-kinds", nargs="*", metavar="KIND", help="the kinds of software that are written down and not shown, instead of the default ones; without any: show everything. Put WEB_JSON before this flag")

    output = parser.add_argument_group("Output settings")
    output.add_argument("--output-path", metavar="PATH", help="JSON file the result is written to (default Kuebiko/outputs/technologies.json)")
    output.add_argument("-s", "--silent", action=argparse.BooleanOptionalAction, help="no progress, summary or other information on stderr; errors still show")
    output.add_argument("--output", choices=["rich", "plain", "events"], help="rich: a live dashboard (default; plain lines anyway when stderr isn't a terminal); plain: lines of text; events: one JSON line per event on stdout, and instructions as JSON lines on stdin, for a program that runs this (when stdin closes, the run stops)")
    output.add_argument("-v", "--verbose", action="count", help="every site in the report, and the hidden kinds too; with the rich style also events above the dashboard")

    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> KuebikoConfig:
    overrides = {key: value for key, value in vars(args).items() if key not in NOT_SETTINGS and value is not None}

    def build(settings: dict) -> KuebikoConfig:
        return KuebikoConfig.from_json(cfg_path=args.cfg_path, override=settings)

    if args.target is None:
        return build(overrides)
    # with a target (Heimdall): its scope. No kinds of traffic, since none is sent
    return hold_to_target(args.target, overrides, build, module="Kuebiko", kinds=lambda config: set(), takes=(SCOPE, SCOPE_EXCLUDE, *PATHS), own=KuebikoConfig.settings_in(args.cfg_path))


def build_paths(args: argparse.Namespace, config: KuebikoConfig) -> tuple[PathScope, ...]:
    # which parts of websites are in scope: the run's own rules, and the target's
    return paths_for(config, load_target(args.target) if args.target is not None else None)


def target_folder(args: argparse.Namespace) -> pathlib.Path | None:
    # the target's own folder, where its copies are
    return pathlib.Path(load_target(args.target).path).parent if args.target is not None else None
