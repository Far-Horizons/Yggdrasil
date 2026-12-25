import argparse
from Heimdall.HeimdallDecision import Rules, rules_for
from Heimdall.HeimdallRules import hold_to_target
from Heimdall.HeimdallTarget import PASSIVE
from Vor.VorConfig import SOURCES, VorConfig

# Every flag is named after the VorConfig setting it belongs to (argparse turns "--output-path" into args.output_path),
# and none has a default here: None means "not given", so build_config() can tell a real value apart from a flag left out.

NOT_SETTINGS = ("previous_path", "cfg_path", "target")   # arguments that aren't settings in VorConfig


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="vor", description="Vor: asks outside sources (certificate logs, DNS data) which names they know under a target's scope. Sends nothing to the target itself")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default vor_config.json")
    parser.add_argument("--target", metavar="NAME|PATH", help="a target (Heimdall): its scope and exclusions are used, and its rules have to allow passive traffic")
    parser.add_argument("--previous", dest="previous_path", metavar="COLLECTED_JSON", help="the collected.json of the run before: a source that can (certspotter) goes on where it stopped then, so this run's files only have what it adds")

    scope = parser.add_argument_group("Scope settings")
    scope.add_argument("--scope", nargs="+", metavar="DOMAIN", help="what is in scope, as a program page writes it: '*.example.com' (in quotes) covers every name below example.com, and is what the sources are asked about; example.com is only that one name; required")
    scope.add_argument("--scope-exclude", nargs="+", metavar="DOMAIN", help="what is out of scope even inside a scope entry, read the same way: corp.example.com '*.corp.example.com' closes off all of corp")

    output = parser.add_argument_group("Output settings")
    output.add_argument("--output-path", metavar="PATH", help="JSON file with the names and who knows them (default Vor/outputs/collected.json)")
    output.add_argument("--names-path", metavar="PATH", help="file with only the names, one per line, for huginn --collected or proteus --words-path (default Vor/outputs/names.txt)")
    output.add_argument("-s", "--silent", action=argparse.BooleanOptionalAction, help="no progress, summary or other information on stderr; errors still show")
    output.add_argument("--output", choices=["rich", "plain", "events"], help="rich: a live dashboard (default; plain lines anyway when stderr isn't a terminal); plain: lines of text; events: one JSON line per event on stdout, and instructions as JSON lines on stdin, for a program that runs this (when stdin closes, the run stops)")
    output.add_argument("-v", "--verbose", action="count", help="with the rich style: -v prints events above the dashboard, -vv even more")

    sources = parser.add_argument_group("Sources")
    sources.add_argument("--sources", nargs="+", choices=SOURCES, metavar="SOURCE", help=f"which sources to ask (default all: {' '.join(SOURCES)})")
    sources.add_argument("--keys-path", metavar="PATH", help="TOML file with the sources' keys (default Vor/keys.toml; Vor/keys.example.toml shows how)")
    sources.add_argument("--source-rate", type=float, metavar="N", help="the most requests per second to one source (default 0.5); one with a lower limit keeps to that")
    sources.add_argument("--max-pages", type=int, metavar="N", help="the most pages of answers per domain and source (default 50)")
    sources.add_argument("--tries", type=int, metavar="N", help="how often a request is sent before its source counts as failed (default 3)")
    sources.add_argument("--http-timeout", type=float, metavar="SECONDS", help="how long one request may take (default 30.0)")

    network = parser.add_argument_group("Network")
    network.add_argument("--resolvers", nargs="+", metavar="IP", help="DNS resolvers that look up the sources' own names, tried in order until one answers (default 1.1.1.1 8.8.8.8)")
    network.add_argument("--dns-timeout", type=float, metavar="SECONDS", help="how long one lookup waits for one resolver's answer (default 2.0)")
    network.add_argument("--network-check", action=argparse.BooleanOptionalAction, help="first check that the resolvers answer themselves, and refuse to run on a network where something answers in their place (default on)")

    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> VorConfig:
    overrides = {key: value for key, value in vars(args).items() if key not in NOT_SETTINGS and value is not None}

    def build(settings: dict) -> VorConfig:
        return VorConfig.from_json(cfg_path=args.cfg_path, override=settings)

    if args.target is None:
        return build(overrides)
    # with a target (Heimdall): its scope and exclusions between the config file and the flags. Nothing reaches the target, so
    # its rate limits hold none of the settings, and its headers aren't for these sources
    return hold_to_target(args.target, overrides, build, module="Vor", kinds=lambda config: {PASSIVE}, own=VorConfig.settings_in(args.cfg_path))


def build_rules(args: argparse.Namespace, config: VorConfig) -> Rules:
    # what the gate (Bifrost) holds every request of the run to
    return rules_for(config, args.target)
