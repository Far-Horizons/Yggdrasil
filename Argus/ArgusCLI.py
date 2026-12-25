import argparse
import re
from Argus.ArgusConfig import ArgusConfig
from datetime import datetime, timedelta, timezone

# Every settings flag is named after the ArgusConfig setting it belongs to, and none has a default here: None means
# "not given", so build_config() can tell a real value apart from a flag left out.

NOT_SETTINGS = ("name", "target", "since", "cfg_path")      # arguments that aren't settings in ArgusConfig
UNITS = {"m": "minutes", "h": "hours", "d": "days"}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="argus", description="Argus: what changed about a target, from the runs in the store (Mimir). Sends nothing")
    parser.add_argument("name", nargs="?", metavar="NAME|PATH", help="the target (Heimdall)")
    parser.add_argument("--target", metavar="NAME|PATH", help="the same, written as for the other modules")
    parser.add_argument("--since", metavar="WHEN", help="everything that changed since then, whether it was reported or not: 30m, 6h, 7d, or a date like 2026-12-20 (UTC). Without it: since the last report that is in the store")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default argus_config.json")

    rules = parser.add_argument_group("What counts as a change")
    rules.add_argument("--confirm-runs", type=int, metavar="N", help="a name, an address, a website, software or a wildcard counts as gone after this many runs in a row that say so (default 2)")
    rules.add_argument("--network-v4", type=int, metavar="BITS", help="a name moved when none of its addresses are in a network of this size it was seen in before (default 24)")
    rules.add_argument("--network-v6", type=int, metavar="BITS", help="the same for IPv6 (default 48)")

    output = parser.add_argument_group("Output settings")
    output.add_argument("--output-path", metavar="PATH", help="JSON file the report is written to (default Argus/outputs/changes.json)")
    output.add_argument("-s", "--silent", action=argparse.BooleanOptionalAction, help="no report or other information on stderr; errors still show")
    output.add_argument("--output", choices=["rich", "plain", "events"], help="rich: tables (default; plain lines anyway when stderr isn't a terminal); plain: lines of text; events: one JSON line per event on stdout, for a program that runs this")
    output.add_argument("-v", "--verbose", action="count", help="every new address of a name, every likely internal name and every place with the same change to its software, instead of the first few")

    args = parser.parse_args(argv)
    if (args.name is None) == (args.target is None):
        parser.error("give one target: argus NAME")
    args.target = args.target or args.name
    return args


def build_config(args: argparse.Namespace) -> ArgusConfig:
    overrides = {key: value for key, value in vars(args).items() if key not in NOT_SETTINGS and value is not None}
    return ArgusConfig.from_json(cfg_path=args.cfg_path, override=overrides)


def parse_since(text: str | None, now: datetime | None = None) -> str | None:
    # --since as the store writes its times: "2026-12-20T00:00:00Z"
    if text is None:
        return None
    ago = re.fullmatch(r"([1-9][0-9]{0,4})([mhd])", text)
    if ago:
        when = (now or datetime.now(timezone.utc)) - timedelta(**{UNITS[ago.group(2)]: int(ago.group(1))})
    else:
        try:
            when = datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            raise ValueError(f"--since {text!r} needs to be a time ago like 30m, 6h or 7d, or a date like 2026-12-20") from None
    return f"{when:%Y-%m-%dT%H:%M:%SZ}"
