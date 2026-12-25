# Running Huginn on its own: `huginn --known FILE --collected FILE --candidates FILE --scope DOMAIN ...`.
# Other modules (Proteus) don't go through here: they use HuginnResolver and HuginnIO directly.
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostNetworkCheck import NetworkUnusable
from Huginn.HuginnConfig import HuginnConfig
from Huginn.HuginnIO import load_names, write_result
from Huginn.HuginnResolver import HuginnResolver
from Huginn.HuginnResults import ResolverResult, EXIT_CODES
from Huginn import HuginnCLI, HuginnResolverList
from common.display import messages
from common.exit_codes import NETWORK, require_files, settings_or_exit
from common.domains import is_valid_domain
from common.scope import exact_hosts, in_scope
from common.scope_hints import below_exact_hosts, half_closed
import pathlib
import sys


def usable_names(names: set[str], config: HuginnConfig, console, what: str) -> set[str]:
    # names that aren't a valid domain or lie outside the scope are skipped and counted, not an error:
    # one stray line from a passive source shouldn't block a run (the resolver itself would refuse the whole list)
    usable = {name for name in names if is_valid_domain(name) and in_scope(name, config.scope, config.scope_exclude)}
    skipped = names - usable
    if skipped:
        console.info(f"Skipped {len(skipped)} {what} names outside the scope or not a valid domain name")
        for hint in below_exact_hosts(skipped, config.scope, config.scope_exclude):
            console.info(hint)
    return usable


def run(config: HuginnConfig, known_path: str | pathlib.Path | None = None, candidates_path: str | pathlib.Path | None = None, rules=None,
        collected_path: str | pathlib.Path | None = None) -> ResolverResult:
    # rules: what the target allows (HuginnCLI.build_rules); without them, the scope in the config is what counts
    console = messages(config)
    known = usable_names(load_names(known_path), config, console, "known") if known_path is not None else set()
    candidates = usable_names(load_names(candidates_path), config, console, "candidate") if candidates_path is not None else set()
    collected = usable_names(load_names(collected_path), config, console, "collected") if collected_path is not None else set()
    # the scope's exact hosts are known names, whatever the files hold (the scope's decision EH4)
    added = set(exact_hosts(config.scope, config.scope_exclude)) - known
    if added:
        console.info(f"Added {len(added)} exact host{'s' if len(added) != 1 else ''} of the scope to the known names")
        known |= added
    for hint in half_closed(config.scope, config.scope_exclude):
        console.info(hint)
    # a name in several files counts as known, then as collected (the resolver gives it the strongest source)
    gate = Gate.for_run("Huginn", config, config.resolved_path, rules, warn=console.error)
    try:
        result = HuginnResolver(config, gate).resolve_all(candidates, input_names=known, collected_names=collected)
        write_result(result, config.resolved_path)
    finally:
        gate.close()
    return result


def main() -> None:
    if sys.argv[1:2] == ["update"]:
        HuginnResolverList.main(sys.argv[2:])
        return
    args = HuginnCLI.parse_args()
    config = settings_or_exit("huginn", lambda: HuginnCLI.build_config(args))
    rules = settings_or_exit("huginn", lambda: HuginnCLI.build_rules(args, config))
    HuginnCLI.require_names(args, config)
    require_files("huginn", args.known_path, args.candidates_path, args.collected_path)
    try:
        result = run(config, known_path=args.known_path, candidates_path=args.candidates_path, rules=rules, collected_path=args.collected_path)
    except NetworkUnusable as error:
        messages(config).error(f"huginn: error: {error}")
        sys.exit(NETWORK)
    if result.stop_reason is not None:
        sys.exit(EXIT_CODES[result.stop_reason])


if __name__ == "__main__":
    # `python -m Huginn.Huginn`; the usual ways in are `huginn` and `python -m Huginn` (__main__.py)
    main()
