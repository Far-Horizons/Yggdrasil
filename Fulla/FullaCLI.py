import argparse
import pathlib
from Fulla.FullaConfig import FullaConfig
from Fulla.FullaPlace import folder_for
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallIO import load_target

# Every settings flag is named after the FullaConfig setting it belongs to, and has no default here: None means "not given"

NOT_SETTINGS = ("command", "target", "copies_path", "cfg_path", "site", "everything", "yes")     # arguments that aren't settings in FullaConfig


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="fulla", description="Fulla: the kept copies of what websites answered, one collection per target. She sends nothing")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default fulla_config.json")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    show = commands.add_parser("show", help="how many copies there are per site, how much space they take, and of when they are; with --site: every copy of that site")
    delete = commands.add_parser("delete", help="delete copies: older ones, those of a site, or all of them. It says how many first, and asks",
                                 description="Deletes copies. With --expire-days and --site together, only what both are about. Only copies: pictures, pages in old run folders and what the store knows stay where they are")
    for command in (show, delete):
        command.add_argument("target", metavar="NAME|PATH", nargs="?", help="the target (Heimdall) whose collection it is")
        command.add_argument("--copies-path", metavar="FOLDER", help="a collection somewhere else, like the one next to the output of a run without a target")
        command.add_argument("--site", metavar="NAME", help="only this site: www.example.com, or '*.example.com' (in quotes) for every name below example.com")
    delete.add_argument("--expire-days", type=int, metavar="N", help="only copies that are older than so many days")
    delete.add_argument("--everything", action="store_true", help="every copy in the collection")
    delete.add_argument("--yes", action="store_true", help="don't ask")
    args = parser.parse_args(argv)
    if (args.target is None) == (args.copies_path is None):
        parser.error("give a target, or a folder with --copies-path")
    if args.command == "delete" and args.everything == (args.site is not None or args.expire_days is not None):
        parser.error("say what to delete: --expire-days, --site or both, or --everything")
    return args


def build_config(args: argparse.Namespace) -> FullaConfig:
    overrides = {key: value for key, value in vars(args).items() if key not in NOT_SETTINGS and value is not None}
    return FullaConfig.from_json(cfg_path=args.cfg_path, override=overrides)


def folder_of(args: argparse.Namespace) -> pathlib.Path:
    target_folder = pathlib.Path(load_target(args.target, HeimdallConfig.from_json()).path).parent if args.target is not None else None
    return folder_for(args.copies_path, target_folder, None)
