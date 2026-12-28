import argparse
from Heimdall.HeimdallConfig import HeimdallConfig

# Every settings flag is named after the HeimdallConfig setting it belongs to, and none has a default here: None means
# "not given", so build_config() can tell a real value apart from a flag left out. They go before the command:
# `heimdall --targets-path DIR show canterbury`.

NOT_SETTINGS = ("command", "target", "host", "cfg_path")    # arguments that aren't settings in HeimdallConfig


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="heimdall", description="Heimdall: the targets and their rules (scope, allowed traffic, rate limits, required headers)")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default heimdall_config.json")
    parser.add_argument("--targets-path", metavar="DIR", help="the folder with one folder per target (default the repo's targets/)")
    parser.add_argument("--rules-max-age-days", type=int, metavar="N", help="warn when a target's rules were last checked longer ago than this (default 30)")
    parser.add_argument("--default-http-rate", type=float, metavar="N", help="requests per second for a run without a target, and what is recommended when a target file states none (default 10)")
    parser.add_argument("--default-dns-rate", type=float, metavar="N", help="the same for DNS lookups (default 200)")
    parser.add_argument("--max-rest-hours", type=float, metavar="N", help="a server that says \"too many requests\" is left alone for as long as it asks, and for so many hours at most (default 24). Modules take this from heimdall_config.json")

    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    new = commands.add_parser("new", help="create a target folder with a commented target.toml to fill in")
    new.add_argument("target", metavar="NAME", help="the target's name, e.g. canterbury")
    show = commands.add_parser("show", help="check a target file and print its scope and rules")
    show.add_argument("target", metavar="NAME|PATH", help="a target name, or the path to a target.toml")
    check = commands.add_parser("check", help="say whether a host or an address is in a target's scope (exit code 0 in scope, 1 not)")
    check.add_argument("target", metavar="NAME|PATH", help="a target name, or the path to a target.toml")
    check.add_argument("host", metavar="HOST|ADDRESS", help="what to check: www.example.com, or https://www.example.com/contact")
    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> HeimdallConfig:
    overrides = {key: value for key, value in vars(args).items() if key not in NOT_SETTINGS and value is not None}
    return HeimdallConfig.from_json(cfg_path=args.cfg_path, override=overrides)
