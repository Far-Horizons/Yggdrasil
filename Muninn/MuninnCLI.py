import argparse
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallRules import HEADERS, PATHS, SCOPE, SCOPE_EXCLUDE, Cap, hold_to_target, rules_for
from Heimdall.HeimdallTarget import DNS, HTTP
from Muninn.MuninnConfig import MuninnConfig

# Every flag is named after the MuninnConfig setting it belongs to (argparse turns "--output-path" into args.output_path),
# and none has a default here: None means "not given", so build_config() can tell a real value apart from a flag left out.

NOT_SETTINGS = ("input_path", "cfg_path", "target")   # arguments that aren't settings in MuninnConfig


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="muninn", description="Muninn: asks every existing name for its front page, over http and https, and writes down what answers")
    parser.add_argument("input_path", metavar="RESOLVED_JSON", help="the resolved.json Huginn or Proteus wrote")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default muninn_config.json")
    parser.add_argument("--target", metavar="NAME|PATH", help="a target (Heimdall): its scope, exclusions and required headers are used, and its rules hold the settings (dns and http allowed, http_rate at most its http limit)")

    scope = parser.add_argument_group("Scope settings")
    # nargs="+" takes every following argument that isn't a flag, so RESOLVED_JSON has to come before these flags
    scope.add_argument("--scope", nargs="+", metavar="DOMAIN", help="what is in scope, as a program page writes it: '*.example.com' (in quotes) covers every name below example.com, example.com only that one name; required. Put RESOLVED_JSON before this flag")
    scope.add_argument("--scope-exclude", nargs="+", metavar="DOMAIN", help="what is out of scope even inside a scope entry, read the same way: corp.example.com '*.corp.example.com' closes off all of corp")
    scope.add_argument("--path-scope", nargs="+", metavar="SITE/PATH", help="only this part of a website, and everything below it: shop.example.com/api. '*.example.com/api' (in quotes) is about every site below example.com, '*/api' about every site in scope; a star in the path stands for any text. A site it says nothing about is open as a whole. With --target it can only narrow. Put RESOLVED_JSON before this flag")
    scope.add_argument("--path-exclude", nargs="+", metavar="SITE/PATH", help="the parts of websites that are out of scope, written the same way: '*/contact'")

    output = parser.add_argument_group("Output settings")
    output.add_argument("--output-path", metavar="PATH", help="JSON file with what answered (default Muninn/outputs/web.json)")
    output.add_argument("--copies-path", metavar="FOLDER", help="where Fulla keeps the pages (default: with the target, or without one next to the output)")
    output.add_argument("-s", "--silent", action=argparse.BooleanOptionalAction, help="no progress, summary or other information on stderr; errors still show")
    output.add_argument("--output", choices=["rich", "plain", "events"], help="rich: a live dashboard (default; plain lines anyway when stderr isn't a terminal); plain: lines of text; events: one JSON line per event on stdout, and instructions as JSON lines on stdin, for a program that runs this (when stdin closes, the run stops)")
    output.add_argument("-v", "--verbose", action="count", help="with the rich style: -v prints events above the dashboard, -vv even more")

    asked = parser.add_argument_group("What is asked")
    asked.add_argument("--ports", nargs="+", type=int, metavar="PORT", help="the ports to ask (default 80 443): http on 80, https on 443, on any other https and then http. Put RESOLVED_JSON before this flag")
    asked.add_argument("--redirects", type=int, metavar="N", help="the most redirects that are followed, within the scope (default 5)")
    asked.add_argument("--favicon", action=argparse.BooleanOptionalAction, help="also ask for the site's icon (default on)")
    asked.add_argument("--max-body", type=int, metavar="BYTES", help="the most of a page that is read (default 524288)")
    asked.add_argument("--copy-minutes", type=float, metavar="MINUTES", help="use an answer that is at most this old instead of asking again, such as one Charon got right before (default 10; 0: always ask)")
    asked.add_argument("--keep-pages", action=argparse.BooleanOptionalAction, help="have the pages kept by Fulla (default on); off: only a note of each")
    asked.add_argument("--as-browser", action=argparse.BooleanOptionalAction, help="go as a normal Chrome (default on); --no-as-browser says that it's Yggdrasil")
    # action="append": --header can be given more than once, each adds one
    asked.add_argument("--header", dest="headers", action="append", metavar="'NAME: VALUE'", help="an extra header on every request, e.g. a program's research header; can be repeated")

    pace = parser.add_argument_group("Pace")
    pace.add_argument("--http-rate", type=float, metavar="N", help="the most requests starting per second in this run. Without it only the target's limits hold it, or without a target Heimdall's default")
    pace.add_argument("--http-concurrency", type=int, metavar="N", help="the most requests waiting for an answer at the same time (default 50)")
    pace.add_argument("--per-address", type=int, metavar="N", help="the most of those at one server (default 2)")
    pace.add_argument("--http-timeout", type=float, metavar="SECONDS", help="how long one request may take (default 10.0)")
    pace.add_argument("--pause", type=float, metavar="SECONDS", help="how long a server is left alone after a 429, too many requests (default 30)")
    pace.add_argument("--longest-wait", type=float, metavar="SECONDS", help="wait for a server that says \"too many requests\" when it asks for at most this long, while the others go on (default 600); one that asks for more is skipped")
    pace.add_argument("--max-pauses", type=int, metavar="N", help="after so many of those pauses its other names are skipped (default 3)")
    pace.add_argument("--stall-after", type=int, metavar="N", help="after so many requests in a row without an answer, check whether the target still answers at all, and stop if it doesn't (default 20)")

    network = parser.add_argument_group("Network")
    network.add_argument("--resolvers", nargs="+", metavar="IP", help="DNS resolvers that look up the names, tried in order until one answers (default 1.1.1.1 8.8.8.8)")
    network.add_argument("--dns-timeout", type=float, metavar="SECONDS", help="how long one lookup waits for one resolver's answer (default 2.0)")
    network.add_argument("--network-check", action=argparse.BooleanOptionalAction, help="first check that the resolvers and the web answer themselves, and refuse to run on a network where something answers in their place (default on)")

    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> MuninnConfig:
    overrides = {key: value for key, value in vars(args).items() if key not in NOT_SETTINGS and value is not None}

    def build(settings: dict) -> MuninnConfig:
        return MuninnConfig.from_json(cfg_path=args.cfg_path, override=settings)

    if args.target is None:
        return build(overrides)
    # with a target (Heimdall): its scope, exclusions and required headers between the config file and the flags, its rules
    # over all of them
    return hold_to_target(args.target, overrides, build, module="Muninn", kinds=lambda config: {DNS, HTTP}, takes=(SCOPE, SCOPE_EXCLUDE, *PATHS, HEADERS),
                          caps=(Cap("http_rate", HTTP, lambda config: config.http_rate),), own=MuninnConfig.settings_in(args.cfg_path))


def build_rules(args: argparse.Namespace, config: MuninnConfig) -> Rules:
    # what the gate (Bifrost) holds every request of the run to: the config's scope and headers, and the target's rules
    return rules_for(config, args.target)
