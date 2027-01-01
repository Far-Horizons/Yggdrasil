import argparse
import pathlib
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallIO import load_target
from Modgud.ModgudConfig import ModgudConfig

# Every settings flag is named after the ModgudConfig setting it belongs to, and has no default here: None means "not given". They go before the
# command and count for that command only: what the modules go by is in modgud_config.json

NOT_SETTINGS = ("command", "target", "servers", "everything", "cfg_path")       # arguments that aren't settings in ModgudConfig


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="modgud", description="Modgud: how much each server of a target can take from us, learned from their refusals. She sends nothing",
                                     epilog="The settings count for this command only. To change them for every module, put them in Modgud/modgud_config.json")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default modgud_config.json")
    parser.add_argument("--stay-below", type=float, metavar="N", help="the part of what a server got in the minute before it refused us, that it gets from then on (default 0.8)")
    parser.add_argument("--least-requests", type=int, metavar="N", help="with fewer requests in that minute nothing is learned (default 5)")
    parser.add_argument("--days-before-more", type=int, metavar="N", help="good days before a server gets more requests again (default 3); every refusal doubles it for that server")
    parser.add_argument("--more", type=float, metavar="N", help="how many times as many it gets then (default 1.25)")
    parser.add_argument("--max-rest-hours", type=float, metavar="HOURS", help="how long a server that asks to be left alone is left alone at most (default 24)")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    show = commands.add_parser("show", help="which servers refused us, how many requests each gets since then, and which want to be left alone now")
    forget = commands.add_parser("forget", help="forget the limit of a server, so that it is asked at full speed again",
                                 description="Forgets what servers taught us about our speed. A server that wants to be left alone right now still is: it asked for that itself")
    for command in (show, forget):
        command.add_argument("target", metavar="NAME|PATH", help="the target (Heimdall) whose servers they are")
    forget.add_argument("servers", metavar="ADDRESS|NAME", nargs="*", help="an address of the server, or the name that `modgud show` has for it")
    forget.add_argument("--everything", action="store_true", help="every server of this target")
    args = parser.parse_args(argv)
    if args.command == "forget" and args.everything == bool(args.servers):
        parser.error("say which servers to forget, or --everything")
    return args


def build_config(args: argparse.Namespace) -> ModgudConfig:
    overrides = {key: value for key, value in vars(args).items() if key not in NOT_SETTINGS and value is not None}
    return ModgudConfig.from_json(cfg_path=args.cfg_path, override=overrides)


def folder_of(args: argparse.Namespace) -> pathlib.Path:
    return pathlib.Path(load_target(args.target, HeimdallConfig.from_json()).path).parent / "limits"
