import argparse
from Heimdall.HeimdallDecision import Rules
from Heimdall.HeimdallRules import Cap, hold_to_target, rules_for
from Heimdall.HeimdallTarget import DNS
from Huginn.HuginnConfig import HuginnConfig
from common.exit_codes import usage_error
from common.scope import exact_hosts

# Every flag is named after the HuginnConfig setting it belongs to (argparse turns "--resolver-rate" into args.resolver_rate),
# and none has a default here: None means "not given", so build_config() can tell a real value apart from a flag left out.
# The on/off settings use BooleanOptionalAction (--wildcard-detection / --no-wildcard-detection), also None when not given.

NOT_SETTINGS = ("known_path", "candidates_path", "collected_path", "cfg_path", "target")   # arguments that aren't settings in HuginnConfig


def add_resolver_arguments(parser: argparse.ArgumentParser) -> None:
    # the resolver settings, on Huginn's own command line and on Proteus's (Proteus passes them on to Huginn)
    resolver = parser.add_argument_group("Resolver settings (Huginn)")
    resolver.add_argument("--resolver-workers", type=int, metavar="N", help="maximum amount of DNS lookups waiting for an answer at the same time (default: worked out from the rate, rate x timeout, at least 20)")
    resolver.add_argument("--resolver-timeout", type=float, metavar="SECONDS", help="how long one sent query waits for its answer")
    resolver.add_argument("--resolver-max-attempts", type=int, metavar="N", help="how often a record type is sent before giving up on it")
    resolver.add_argument("--resolver-rate", type=int, metavar="N", help="lookups per second at the start, and the most it speeds up to; it slows down when lookups get no answer")
    resolver.add_argument("--resolver-min-rate", type=int, metavar="N", help="the least it slows down to, in lookups per second")
    # nargs="+" takes every following argument that isn't a flag, so a positional argument has to come before this flag
    resolver.add_argument("--resolver-rtypes", nargs="+", metavar="TYPE", help="record types to look up, e.g. A AAAA MX; must include A or AAAA")
    resolver.add_argument("--wildcard-detection", action=argparse.BooleanOptionalAction, help="probe each parent with random names and drop candidates that only get the wildcard's answer")
    resolver.add_argument("--wildcard-probes", type=int, metavar="N", help="amount of random names probed per parent")
    resolver.add_argument("--wildcard-probe-length", type=int, metavar="N", help="length of the random label of each probe name")
    resolver.add_argument("--skip-missing-parents", action=argparse.BooleanOptionalAction, help="ask guesses level by level, and none below a guessed name that doesn't exist: nothing can exist there (default on)")
    resolver.add_argument("--unreachable-parent-share", type=float, metavar="SHARE", help="failures below a parent that never answered its probes don't slow the run down, as long as at least this share of the parents did answer (default 0.50)")
    resolver.add_argument("--resolvers-path", metavar="PATH", help="file with public DNS resolvers to spread the queries over, one IP address per line (default: this machine's DNS servers)")
    resolver.add_argument("--per-resolver-rate", type=int, metavar="N", help="the most lookups per second any one resolver on that list gets (default 10)")
    # nargs="*": the flag with no networks after it means none (the filter is off)
    resolver.add_argument("--pool-exclude-networks", nargs="*", metavar="NETWORK", help="resolvers on the list inside these networks never enter the pool (default: Cloudflare's published ranges; give the flag with nothing after it for none)")
    resolver.add_argument("--pool-unconfirmed-claims", type=int, metavar="N", help="claims a pool resolver makes that the trusted resolvers can never confirm, before it is dropped (default 3)")
    # nargs="+" takes every following argument that isn't a flag, so a positional argument has to come before this flag
    resolver.add_argument("--trusted-resolvers", nargs="+", metavar="IP", help="with a resolver list: the resolvers whose answer counts (wildcard probes, re-checks); default 1.1.1.1 1.0.0.1 8.8.8.8 8.8.4.4 (Cloudflare and Google, both unfiltered)")
    resolver.add_argument("--trusted-rate", type=int, metavar="N", help="the most lookups per second any one trusted resolver gets (default 50)")
    resolver.add_argument("--ask-nameservers", action=argparse.BooleanOptionalAction, help="with a resolver list: ask a domain's own nameservers directly, unless they are at a large DNS company (default on)")
    resolver.add_argument("--nameserver-rate", type=int, metavar="N", help="the most questions per second to one group of a target's own nameservers (default 200)")
    resolver.add_argument("--nameserver-start-rate", type=int, metavar="N", help="questions per second to them at first; it goes up while all goes well (default 25)")
    # nargs="*": the flag with nothing after it means none
    resolver.add_argument("--dns-companies", nargs="*", metavar="DOMAIN", help="domains with nameservers at one of these go through the resolvers, e.g. cloudflare.com 'awsdns-*' (default: a list of large DNS companies)")
    resolver.add_argument("--network-check", action=argparse.BooleanOptionalAction, help="with a resolver list: first check that the trusted resolvers answer themselves, and refuse to run on a network where something answers in their place (default on)")

    tuning = parser.add_argument_group("Advanced tuning (Huginn)", "how the run reacts and reports; the defaults come from real runs, change them with care")
    tuning.add_argument("--pacer-window", type=int, metavar="N", help="lookups per rate decision (default 100)")
    tuning.add_argument("--pacer-window-seconds", type=float, metavar="SECONDS", help="or seconds per rate decision, whichever comes first, with at least 20 lookups (default 10.0)")
    tuning.add_argument("--pacer-slow-down-share", type=float, metavar="SHARE", help="share of a window unanswered that halves the rate (default 0.20)")
    tuning.add_argument("--pacer-speed-up-share", type=float, metavar="SHARE", help="share of a window unanswered at or below which the rate goes up (default 0.05)")
    tuning.add_argument("--pacer-speed-up-step", type=float, metavar="SHARE", help="how much each speed-up adds, as a share of the maximum rate (default 0.10)")
    tuning.add_argument("--pacer-stall-share", type=float, metavar="SHARE", help="share unanswered at the minimum rate that stops the run as stalled (default 0.50)")
    tuning.add_argument("--pacer-low-rate-share", type=float, metavar="SHARE", help="at or below this share of the maximum rate, any window under the slow-down share speeds up (default 0.10)")
    tuning.add_argument("--retry-cooldown", type=float, metavar="SECONDS", help="wait before a failed name is tried again, or a dropped pool resolver may come back, doubled each time (default 2.0)")
    tuning.add_argument("--canary-in-flight", type=int, metavar="N", help="resolvers on the list checked with the canaries at the same time (default 200)")
    tuning.add_argument("--pool-timeouts-in-a-row", type=int, metavar="N", help="timeouts in a row the trusted resolvers could answer that drop a pool resolver (default 3); dropped ones come back when fewer are in use than the rate in lookups per second")
    tuning.add_argument("--pool-low-share", type=float, metavar="SHARE", help="warn when fewer than this share of the resolvers that passed are left (default 0.10)")
    tuning.add_argument("--trusted-min-rate", type=int, metavar="N", help="the slowest a trusted resolver's pacer goes, in lookups per second (default 1)")
    tuning.add_argument("--trusted-faults-in-a-row", type=int, metavar="N", help="questions in a row a trusted resolver failed and another one answered, that set it aside (default 5)")
    tuning.add_argument("--trusted-bench-seconds", type=float, metavar="SECONDS", help="how long a trusted resolver that was set aside waits for its next question; an answer brings it back (default 60.0)")
    tuning.add_argument("--nameserver-loss-share", type=float, metavar="SHARE", help="this share more than at the start unanswered, refused, cut short or slow halves the speed to a target's nameservers (default 0.05)")
    tuning.add_argument("--nameserver-slow-factor", type=float, metavar="N", help="an answer of theirs is slow when it takes this many times as long as at the start (default 2.0),")
    tuning.add_argument("--nameserver-slow-seconds", type=float, metavar="SECONDS", help="and at least this many seconds longer (default 0.05)")
    tuning.add_argument("--nameserver-forget-seconds", type=float, metavar="SECONDS", help="how long it stays below the speed that was too much for them (default 300)")
    tuning.add_argument("--nameserver-silent-in-a-row", type=int, metavar="N", help="questions in a row one of them leaves unanswered before it is left alone (default 20),")
    tuning.add_argument("--nameserver-silent-seconds", type=float, metavar="SECONDS", help="spread over at least this long (default 30.0)")
    tuning.add_argument("--resolver-list-stale-days", type=int, metavar="DAYS", help="a resolver list older than this gets a warning (default 7)")
    tuning.add_argument("--progress-interval", type=float, metavar="SECONDS", help="seconds between status lines (default 5.0)")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="huginn", description="Huginn: resolves lists of names inside a scope, with wildcard filtering and dangling CNAME detection",
                                     epilog="huginn update gets a new list of public resolvers for --resolvers-path (huginn update --help)")

    names = parser.add_argument_group("Names to resolve (at least one, unless the scope lists exact hosts: those are always resolved)")
    names.add_argument("--known", dest="known_path", metavar="FILE", help="known names, one per line: never rejected as wildcard answers")
    names.add_argument("--collected", dest="collected_path", metavar="FILE", help="names outside sources know (Vor), one per line: reported when they are gone, and as unverified when they only get a wildcard's answer")
    names.add_argument("--candidates", dest="candidates_path", metavar="FILE", help="guessed names, one per line: rejected when they only get a wildcard's answer")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default huginn_config.json")
    parser.add_argument("--target", metavar="NAME|PATH", help="a target (Heimdall): its scope and exclusions are used, and its rules hold the settings (dns allowed, resolver_rate at most its dns limit)")
    parser.add_argument("--resolvers-url", metavar="URL", help="where `huginn update` gets the list of public resolvers (default public-dns.info's); a run doesn't use it")

    scope = parser.add_argument_group("Scope settings")
    scope.add_argument("--scope", nargs="+", metavar="DOMAIN", help="what is in scope, as a program page writes it: '*.example.com' (in quotes) covers every name below example.com, example.com only that one name; required")
    scope.add_argument("--scope-exclude", nargs="+", metavar="DOMAIN", help="what is out of scope even inside a scope entry, read the same way: corp.example.com '*.corp.example.com' closes off all of corp")

    output = parser.add_argument_group("Output settings")
    output.add_argument("--resolved-path", metavar="PATH", help="JSON file the results are written to")
    output.add_argument("-s", "--silent", action=argparse.BooleanOptionalAction, help="no progress, summary or other information on stderr; errors still show")
    output.add_argument("--output", choices=["rich", "plain", "events"], help="rich: a live dashboard (default; plain lines anyway when stderr isn't a terminal); plain: lines of text; events: one JSON line per event on stdout, and instructions as JSON lines on stdin, for a program that runs this (when stdin closes, the run stops)")
    output.add_argument("-v", "--verbose", action="count", help="with the rich style: -v prints events above the dashboard (rate changes, liars, finds), -vv also every dropped pool resolver")

    add_resolver_arguments(parser)

    return parser.parse_args(argv)


def require_names(args: argparse.Namespace, config: HuginnConfig) -> None:
    # something to resolve: a file of names, or the exact hosts the scope lists (the scope's decision EP1). Only the finished config
    # knows the scope, which may come from a target or a config file, so argparse can't check this itself
    if args.known_path is None and args.candidates_path is None and args.collected_path is None and not exact_hosts(config.scope, config.scope_exclude):
        usage_error("huginn", "nothing to resolve: give --known FILE, --collected FILE or --candidates FILE, or a scope with exact hosts "
                              "(www.example.com, without a star)")


def rate_cap(huginns=lambda config: config) -> Cap:
    # which setting a program's dns limit holds, here and in a module that resolves through Huginn (Proteus). huginns(config): the
    # HuginnConfig in that module's config, or None when it won't resolve anything
    return Cap("resolver_rate", DNS, lambda config: huginns(config).resolver_rate if huginns(config) else None, whole=True, least=("resolver_min_rate", lambda config: huginns(config).resolver_min_rate))


def build_config(args: argparse.Namespace) -> HuginnConfig:
    overrides = {key: value for key, value in vars(args).items() if key not in NOT_SETTINGS and value is not None}
    if args.target is None:
        return HuginnConfig.from_json(cfg_path=args.cfg_path, override=overrides)
    # with a target (Heimdall): its scope between the config file and the flags, its rules over all of them.
    # Every lookup Huginn makes, the trusted resolvers' included, waits for a turn of the run's pacer, so resolver_rate
    # is the most DNS traffic per second it sends towards the target
    return hold_to_target(args.target, overrides, lambda settings: HuginnConfig.from_json(cfg_path=args.cfg_path, override=settings),
                          module="Huginn", kinds=lambda config: {DNS},
                          caps=(rate_cap(),),
                          own=HuginnConfig.settings_in(args.cfg_path))


def build_rules(args: argparse.Namespace, config: HuginnConfig) -> Rules:
    # what the gate (Bifrost) holds every lookup of the run to: the config's scope, and the target's rules
    return rules_for(config, args.target)
