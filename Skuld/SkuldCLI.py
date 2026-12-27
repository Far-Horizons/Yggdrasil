import argparse
from Skuld.SkuldConfig import SkuldConfig

# Every settings flag is named after the SkuldConfig setting it belongs to, and none has a default here: None means
# "not given", so build_config() can tell a real value apart from a flag left out. They go before the command:
# `skuld --retry-minutes 30 service`.

NOT_SETTINGS = ("command", "cfg_path", "target", "pipeline", "job", "place", "limit", "test")     # arguments that aren't settings in SkuldConfig


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="skuld", description="Skuld: the orchestrator. Runs every target's pipelines and brings their results into the store")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default skuld_config.json")
    parser.add_argument("--db-path", metavar="FILE", help="Skuld's own database: the queue and what ran (default the repo's targets/skuld.db)")
    parser.add_argument("--retry-minutes", type=int, metavar="N", help="a pipeline that failed is tried once more after this many minutes (default 60)")
    parser.add_argument("--stall-minutes", type=int, metavar="N", help="a step that gets no further for this many minutes is stopped; what it found is kept (default 10)")
    parser.add_argument("--network-check", action=argparse.BooleanOptionalAction, help="start nothing on a network where something answers in the resolvers' place (default on); off: only wait when there is no internet at all")
    parser.add_argument("--network-minutes", type=int, metavar="N", help="while the network can't be used, look again after this many minutes (default 5)")
    # nargs="+" takes every following argument that isn't a flag, so it can't be the last one before the command
    parser.add_argument("--network-resolvers", nargs="+", metavar="IP", help="the resolvers the network is judged by (default Cloudflare's and Google's, two of each). Put another flag between this one and the command")
    parser.add_argument("--notifications", action=argparse.BooleanOptionalAction, help="messages on the desktop: new findings, failures, a network that tampers with DNS (default on)")
    parser.add_argument("--resolvers-path", metavar="FILE", help="where the list of public resolvers is kept (default the repo's targets/resolvers.txt)")
    parser.add_argument("--resolvers-days", type=int, metavar="N", help="fetch the list again after this many days (default 7)")
    parser.add_argument("--signatures-update", action=argparse.BooleanOptionalAction, help="update the public lists Kuebiko recognises software by, before a run that uses them (default off: `kuebiko update` does it by hand)")
    parser.add_argument("--signatures-days", type=int, metavar="N", help="and then once in so many days (default 7)")

    parser.add_argument("--output", choices=["rich", "plain"], help="rich: a dashboard and tables (default; plain lines anyway when it isn't shown in a terminal); plain: lines of text")
    parser.add_argument("-v", "--verbose", action="count", help="with the rich style: -v also prints what is out of the ordinary above the dashboard (a slowdown, a dangling name), -vv everything")

    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    add = commands.add_parser("add", help="give a target a pipeline.toml, the file that makes the service scan it")
    run = commands.add_parser("run", help="run one of a target's pipelines now: first in the service's queue, or here when the service isn't running")
    commands.add_parser("status", help="what runs now, what waits, what comes, and what is wrong")
    commands.add_parser("watch", help="follow the service live: what it does, and what comes next while it waits. Ctrl-C ends only the watching")
    commands.add_parser("queue", help="what waits, in order")
    move = commands.add_parser("move", help="put a waiting job in another place in the queue")
    cancel = commands.add_parser("cancel", help="take a job out of the queue, or stop it when it runs (what it found is kept)")
    commands.add_parser("pause", help="start nothing new until `skuld resume`; what runs goes on")
    commands.add_parser("resume", help="go on after a pause")
    log = commands.add_parser("log", help="what ran, newest first, and where its files are")
    commands.add_parser("service", help="the part that keeps running and does it all by itself; Ctrl-C ends it")

    commands.add_parser("install", help="write the file that lets systemd start the service with the computer, and say how to turn it on")

    for command in (add, run):
        command.add_argument("target", metavar="NAME", help="the target's name")
    run.add_argument("pipeline", metavar="PIPELINE", help="the pipeline's name, e.g. check or full")
    run.add_argument("--test", action="store_true", help="a test: nothing goes into the store (Mimir) and it doesn't count for the schedule; the files go to the target's tests folder")
    for command in (move, cancel):
        command.add_argument("job", type=int, metavar="JOB", help="its number, as in `skuld queue`")
    move.add_argument("place", type=int, metavar="PLACE", help="1 is next")
    log.add_argument("target", metavar="NAME", nargs="?", help="only this target's")
    log.add_argument("-n", dest="limit", type=int, default=20, metavar="N", help="how many (default 20)")
    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> SkuldConfig:
    overrides = {key: value for key, value in vars(args).items() if key not in NOT_SETTINGS and value is not None}
    return SkuldConfig.from_json(cfg_path=args.cfg_path, override=overrides)
