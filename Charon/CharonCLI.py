import argparse
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallRules import HEADERS, PATHS, SCOPE, SCOPE_EXCLUDE, Cap, hold_to_target, rules_for
from Heimdall.HeimdallTarget import DNS, HTTP
from Charon.CharonConfig import CharonConfig

# Every flag is named after the CharonConfig setting it belongs to (argparse turns "--output-path" into args.output_path),
# and none has a default here: None means "not given", so build_config() can tell a real value apart from a flag left out.

NOT_SETTINGS = ("input_path", "cfg_path", "target")   # arguments that aren't settings in CharonConfig


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="charon", description="Charon: judges whether names that point at something abandoned can be claimed (subdomain takeover checks)")
    parser.add_argument("input_path", metavar="RESOLVED_JSON", help="the resolved.json Huginn or Proteus wrote")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default charon_config.json")
    parser.add_argument("--target", metavar="NAME|PATH", help="a target (Heimdall): its scope, exclusions and required headers are used, and its rules hold the settings (dns and http allowed, http_rate at most its http limit)")

    scope = parser.add_argument_group("Scope settings")
    # nargs="+" takes every following argument that isn't a flag, so RESOLVED_JSON has to come before these flags
    scope.add_argument("--scope", nargs="+", metavar="DOMAIN", help="what is in scope, as a program page writes it: '*.example.com' (in quotes) covers every name below example.com, example.com only that one name; required. Put RESOLVED_JSON before this flag")
    scope.add_argument("--scope-exclude", nargs="+", metavar="DOMAIN", help="what is out of scope even inside a scope entry, read the same way: corp.example.com '*.corp.example.com' closes off all of corp")
    scope.add_argument("--path-scope", nargs="+", metavar="SITE/PATH", help="only this part of a website, and everything below it: shop.example.com/api. '*.example.com/api' (in quotes) is about every site below example.com, '*/api' about every site in scope; a star in the path stands for any text. A site it says nothing about is open as a whole. With --target it can only narrow. Put RESOLVED_JSON before this flag")
    scope.add_argument("--path-exclude", nargs="+", metavar="SITE/PATH", help="the parts of websites that are out of scope, written the same way: '*/contact'")

    output = parser.add_argument_group("Output settings")
    output.add_argument("--output-path", metavar="PATH", help="JSON file the findings are written to (default Charon/outputs/takeover.json)")
    output.add_argument("--copies-path", metavar="FOLDER", help="where Fulla keeps the pages (default: with the target, or without one next to the output)")
    output.add_argument("-s", "--silent", action=argparse.BooleanOptionalAction, help="no progress, summary or other information on stderr; errors still show")
    output.add_argument("--output", choices=["rich", "plain", "events"], help="rich: a live dashboard (default; plain lines anyway when stderr isn't a terminal); plain: lines of text; events: one JSON line per event on stdout, and instructions as JSON lines on stdin, for a program that runs this (when stdin closes, the run stops)")
    output.add_argument("-v", "--verbose", action="count", help="with the rich style: -v prints events above the dashboard, -vv even more")

    providers = parser.add_argument_group("Provider lists")
    providers.add_argument("--curated-path", metavar="PATH", help="our own provider list (default Charon/providers/curated.json)")
    providers.add_argument("--community-path", metavar="PATH", help="the pinned copy of can-i-take-over-xyz's list (default Charon/providers/community.json)")
    providers.add_argument("--fingerprint-sources", choices=["curated", "community", "both"], help="which provider lists to use; each keeps its own opinion (default both)")

    dns = parser.add_argument_group("DNS checks")
    # nargs="+" takes every following argument that isn't a flag, so RESOLVED_JSON has to come before this flag
    dns.add_argument("--resolvers", nargs="+", metavar="IP", help="DNS resolvers for the checks and for the names of the HTTP requests, tried in order until one answers (default 1.1.1.1 8.8.8.8)")
    dns.add_argument("--dns-timeout", type=float, metavar="SECONDS", help="how long one lookup waits for one resolver's answer (default 2.0)")
    dns.add_argument("--dns-concurrency", type=int, metavar="N", help="the most lookups waiting for an answer at the same time (default 10)")
    dns.add_argument("--network-check", action=argparse.BooleanOptionalAction, help="first check that the resolvers answer themselves, and refuse to run on a network where something answers in their place (default on)")

    http = parser.add_argument_group("HTTP checks")
    http.add_argument("--http-timeout", type=float, metavar="SECONDS", help="how long one request may take (default 10.0)")
    http.add_argument("--http-concurrency", type=int, metavar="N", help="the most requests waiting for an answer at the same time (default 10)")
    http.add_argument("--http-rate", type=float, metavar="N", help="the most requests starting per second in this run. Without it only the target's limits hold it, or without a target Heimdall's default")
    http.add_argument("--per-address", type=int, metavar="N", help="the most of those requests at one server (default 2)")
    http.add_argument("--max-body", type=int, metavar="BYTES", help="the most of a page that is read (default 524288)")
    http.add_argument("--fingerprint-body", type=int, metavar="BYTES", help="how much of its beginning is looked through for a fingerprint (default 65536). Changing it can change verdicts")
    http.add_argument("--pause", type=float, metavar="SECONDS", help="how long a server is left alone after a 429, too many requests (default 30)")
    http.add_argument("--max-pauses", type=int, metavar="N", help="after so many of those pauses its other names aren't asked any more (default 3)")
    http.add_argument("--longest-wait", type=float, metavar="SECONDS", help="wait for a server that says \"too many requests\" when it asks for at most this long, while the others go on (default 600); one that asks for more isn't asked")
    # action="append": --header can be given more than once, each adds one
    http.add_argument("--header", dest="headers", action="append", metavar="'NAME: VALUE'", help="an extra header on every request, e.g. a program's research header; can be repeated")
    http.add_argument("--as-browser", action=argparse.BooleanOptionalAction, help="go as a normal Chrome (default on); --no-as-browser says that it's Yggdrasil")

    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> CharonConfig:
    overrides = {key: value for key, value in vars(args).items() if key not in NOT_SETTINGS and value is not None}
    if args.target is None:
        return CharonConfig.from_json(cfg_path=args.cfg_path, override=overrides)
    # with a target (Heimdall): its scope, exclusions and required headers between the config file and the flags, its
    # rules over all of them. Charon sends DNS (rechecks through public resolvers) and HTTP; http_rate is held to the http
    # limit. Its DNS rechecks have no rate setting to hold (a handful per candidate, dns_concurrency at a time)
    return hold_to_target(args.target, overrides, lambda settings: CharonConfig.from_json(cfg_path=args.cfg_path, override=settings),
                          module="Charon", kinds=lambda config: {DNS, HTTP}, takes=(SCOPE, SCOPE_EXCLUDE, *PATHS, HEADERS),
                          caps=(Cap("http_rate", HTTP, lambda config: config.http_rate),), own=CharonConfig.settings_in(args.cfg_path))


def build_rules(args: argparse.Namespace, config: CharonConfig) -> Rules:
    # what the gate (Bifrost) holds every request of the run to: the config's scope and headers, and the target's rules
    return rules_for(config, args.target)
