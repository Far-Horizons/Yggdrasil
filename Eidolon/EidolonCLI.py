# Eidolon's command line: `eidolon WEB_JSON --scope DOMAIN ...`, with a flag for every setting in EidolonConfig, and for the browser's own.
from Eidolon.EidolonConfig import EidolonConfig
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallRules import HEADERS, PATHS, SCOPE, SCOPE_EXCLUDE, Cap, hold_to_target, rules_for
from Heimdall.HeimdallTarget import DNS, HTTP
import argparse

NOT_SETTINGS = ("input_path", "previous_path", "cfg_path", "target")     # arguments that aren't settings of EidolonConfig


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    # every flag is None when it isn't given, so the config file and the defaults keep their say
    parser = argparse.ArgumentParser(prog="eidolon", description="Eidolon: opens every website that answered in a real browser, and keeps a picture of what a visitor sees")
    parser.add_argument("input_path", metavar="WEB_JSON", help="the web.json Muninn wrote")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default eidolon_config.json")
    parser.add_argument("--target", metavar="NAME|PATH", help="a target (Heimdall): its scope, exclusions and required headers are used, and its rules hold the settings (dns and http allowed, http_rate at most its http limit)")

    parser.add_argument("--previous", dest="previous_path", metavar="LOOKS_JSON", help="the looks.json of the run before: a place that didn't change since isn't visited again yet, and keeps its picture")

    scope = parser.add_argument_group("Scope settings")
    # nargs="+" takes every following argument that isn't a flag, so WEB_JSON has to come before these flags
    scope.add_argument("--scope", nargs="+", metavar="DOMAIN", help="what is in scope, as a program page writes it: '*.example.com' (in quotes) covers every name below example.com, example.com only that one name; required. Put WEB_JSON before this flag")
    scope.add_argument("--scope-exclude", nargs="+", metavar="DOMAIN", help="what is out of scope even inside a scope entry, read the same way: corp.example.com '*.corp.example.com' closes off all of corp")
    scope.add_argument("--path-scope", nargs="+", metavar="SITE/PATH", help="only this part of a website, and everything below it: shop.example.com/api. '*.example.com/api' (in quotes) is about every site below example.com, '*/api' about every site in scope; a star in the path stands for any text. A site it says nothing about is open as a whole. With --target it can only narrow. Put WEB_JSON before this flag")
    scope.add_argument("--path-exclude", nargs="+", metavar="SITE/PATH", help="the parts of websites that are out of scope, written the same way: '*/contact'")

    output = parser.add_argument_group("Output settings")
    output.add_argument("--output-path", metavar="PATH", help="JSON file with what was found; the pictures go in a folder next to it (default Eidolon/outputs/looks.json)")
    output.add_argument("--copies-path", metavar="FOLDER", help="where Fulla keeps what the pages loaded (default: with the target, or without one next to the output)")
    output.add_argument("-s", "--silent", action=argparse.BooleanOptionalAction, help="no progress, summary or other information on stderr; errors still show")
    output.add_argument("--output", choices=["rich", "plain", "events"], help="rich: a live dashboard (default; plain lines anyway when stderr isn't a terminal); plain: lines of text; events: one JSON line per event on stdout, and instructions as JSON lines on stdin, for a program that runs this (when stdin closes, the run stops)")
    output.add_argument("-v", "--verbose", action="count", help="with the rich style: -v prints events above the dashboard, -vv even more")

    picture = parser.add_argument_group("The picture")
    picture.add_argument("--width", type=int, metavar="PIXELS", help="of the browser's window (default 1280)")
    picture.add_argument("--height", type=int, metavar="PIXELS", help="of the browser's window (default 800)")
    picture.add_argument("--quality", type=int, metavar="N", help="of a picture that isn't kept exactly, 1 to 100 (default 80)")

    same = parser.add_argument_group("What is visited, and what is the same")
    same.add_argument("--refresh-days", type=int, metavar="N", help="with --previous: visit a place again after this many days, also when nothing changed (default 7)")
    same.add_argument("--same-picture", type=float, metavar="PERCENT", help="how much of the pixels may differ for the earlier picture to be kept (default 0.01)")
    same.add_argument("--same-look", type=float, metavar="DISTANCE", help="how far apart two fingerprints may be for pages to look alike, 0 to 1 (default 0.055)")
    same.add_argument("--look-threads", type=int, metavar="N", help="processor threads for making fingerprints (default 2)")
    same.add_argument("--model-path", metavar="PATH", help="the model that makes them, which `eidolon update` downloads (default Eidolon/model/dinov2-small.onnx)")

    page = parser.add_argument_group("One page")
    page.add_argument("--page-time", type=float, metavar="SECONDS", help="how long opening one may take; what is there by then is the page (default 30)")
    page.add_argument("--settle", type=float, metavar="SECONDS", help="a page is finished when it hasn't asked for anything for this long (default 1)")
    page.add_argument("--max-parts", type=int, metavar="N", help="the most files one page gets (default 150)")
    page.add_argument("--max-part", type=int, metavar="BYTES", help="the most of one file (default 5242880)")
    page.add_argument("--file-copy-minutes", type=float, metavar="N", help="a style, script, font or image may be a kept copy of at most so many minutes old (default 180); 0 asks for each again")
    page.add_argument("--outside-parts", action=argparse.BooleanOptionalAction, help="styles, scripts, fonts and images may come from other companies (default on); --no-outside-parts asks only names in scope")
    page.add_argument("--as-browser", action=argparse.BooleanOptionalAction, help="go as a normal Chrome (default on); --no-as-browser says that it's Yggdrasil")
    # action="append": --header can be given more than once, each adds one
    page.add_argument("--header", dest="headers", action="append", metavar="'NAME: VALUE'", help="an extra header on every request to the target, e.g. a program's research header; can be repeated")

    browser = parser.add_argument_group("The browser (Viracocha)")
    browser.add_argument("--browser", metavar="PATH", help="the installed Chrome (default /usr/bin/google-chrome)")
    browser.add_argument("--browser-memory", type=int, metavar="MB", help="the most memory it gets (default 3072)")

    pace = parser.add_argument_group("Pace")
    pace.add_argument("--http-rate", type=float, metavar="N", help="the most requests starting per second in this run; every file of a page counts. Without it only the target's limits hold it, or without a target Heimdall's default")
    pace.add_argument("--outside-rate", type=float, metavar="N", help="the most requests per second to other companies, for the files of a page (default 10)")
    pace.add_argument("--pages-at-once", type=int, metavar="N", help="pages that are open at the same time (default 2)")
    pace.add_argument("--per-address", type=int, metavar="N", help="the most requests at one server at the same time (default 2)")
    pace.add_argument("--http-timeout", type=float, metavar="SECONDS", help="how long one file may take (default 10)")
    pace.add_argument("--pause", type=float, metavar="SECONDS", help="how long a server is left alone after a 429, too many requests (default 30)")
    pace.add_argument("--longest-wait", type=float, metavar="SECONDS", help="wait for a server that says \"too many requests\" when it asks for at most this long, while the others go on (default 600); one that asks for more is skipped")
    pace.add_argument("--max-pauses", type=int, metavar="N", help="after so many of those pauses its other pages are skipped (default 3)")
    pace.add_argument("--stall-after", type=int, metavar="N", help="after so many pages in a row without an answer, stop (default 5)")

    network = parser.add_argument_group("Network")
    network.add_argument("--resolvers", nargs="+", metavar="IP", help="DNS resolvers that look up the names, tried in order until one answers (default 1.1.1.1 8.8.8.8)")
    network.add_argument("--dns-timeout", type=float, metavar="SECONDS", help="how long one lookup waits for one resolver's answer (default 2.0)")
    network.add_argument("--network-check", action=argparse.BooleanOptionalAction, help="first check that the resolvers and the web answer themselves, and refuse to run on a network where something answers in their place (default on)")

    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> EidolonConfig:
    overrides = {key: value for key, value in vars(args).items() if key not in NOT_SETTINGS and value is not None}

    def build(settings: dict) -> EidolonConfig:
        return EidolonConfig.from_json(cfg_path=args.cfg_path, override=settings)

    if args.target is None:
        return build(overrides)
    # with a target (Heimdall): its scope, exclusions and required headers between the config file and the flags, its rules
    # over all of them
    return hold_to_target(args.target, overrides, build, module="Eidolon", kinds=lambda config: {DNS, HTTP}, takes=(SCOPE, SCOPE_EXCLUDE, *PATHS, HEADERS),
                          caps=(Cap("http_rate", HTTP, lambda config: config.http_rate),), own=EidolonConfig.settings_in(args.cfg_path))


def build_rules(args: argparse.Namespace, config: EidolonConfig) -> Rules:
    # what the gate (Bifrost) holds every request of the run to: the config's scope and headers, and the target's rules
    return rules_for(config, args.target)
