from Bifrost.BifrostGate import Gate
from Bifrost.BifrostNetworkCheck import NetworkUnusable
from Proteus.ProteusConfig import ProteusConfig
from Proteus.ProteusHarvester import ProteusHarvester
from Proteus.ProteusIO import ProteusIO
from Proteus.ProteusPermutator import ProteusPermutator
from Huginn.HuginnResolver import HuginnResolver
from Huginn.HuginnResults import ResolverResult, EXIT_CODES
from Huginn.HuginnIO import write_result
from Proteus import ProteusCLI
from common.display import messages
from common.exit_codes import NETWORK, require_files, settings_or_exit
from common.scope_hints import below_exact_hosts, half_closed
import sys

def run(config: ProteusConfig, rules=None) -> ResolverResult | None:
    # rules: what the target allows (ProteusCLI.build_rules); without them, the scope in the config is what counts
    io = ProteusIO(config=config)
    harvester = ProteusHarvester(config=config)
    harvester.harvest(io.load_known())
    # seen_domains holds every valid known domain; the ones the harvester didn't keep are outside the scope, excluded, or have no registrable domain
    # (a base isn't one of those: it is out of scope itself, but it gives its words, and guesses are built on it)
    skipped = harvester.seen_domains - harvester.harvested_domains - harvester.bases
    console = messages(config)
    if skipped:
        console.info(f"Skipped {len(skipped)} known domains outside the scope (or without a registrable domain)")
    if harvester.malformed:
        shown = ", ".join(repr(line) for line in harvester.malformed[:3])
        console.info(f"Skipped {len(harvester.malformed)} lines in {config.known_path} that aren't a name: {shown}" + (", ..." if len(harvester.malformed) > 3 else ""))
    added = harvester.harvest_scope()
    if added:
        console.info(f"Added {len(added)} exact host{'s' if len(added) != 1 else ''} of the scope to the known names")
    used = harvester.harvest_words(io.load_words_from())
    if used:
        console.info(f"Took the words of {used:,} more names, without guessing on them")
    for hint in below_exact_hosts(skipped, config.scope, config.scope_exclude) + half_closed(config.scope, config.scope_exclude):
        console.info(hint)
    permutator = ProteusPermutator(config=config, harvested_domains=harvester.harvested_domains, common_words=io.load_common(), harvested_words=harvester.harvested_words, bases=harvester.bases, other_words=harvester.other_words)
    permutator.generate()
    # written before resolving, so a crash or Ctrl-C during a long resolve doesn't lose the list
    io.write_generated_domains(permutator.generated_domains)

    if not config.resolve:
        return None
    # seen_domains also holds the skipped names above; only the ones that made it into harvested_domains are in scope
    input_names = harvester.harvested_domains & harvester.seen_domains
    # parents the harvester added, like main.example.com for api.main.example.com
    inferred_names = harvester.harvested_domains - harvester.seen_domains
    # Huginn resolves, with the HuginnConfig that ProteusConfig built from its scope and huginn_settings
    gate = Gate.for_run("Proteus", config, config.resolved_path, rules, warn=console.error)
    try:
        resolver = HuginnResolver(config=config.huginn, gate=gate)
        result = resolver.resolve_all(permutator.generated_domains, input_names=input_names, inferred_names=inferred_names)
        write_result(result, config.resolved_path)
    finally:
        gate.close()
    return result

def main() -> None:
    args = ProteusCLI.parse_args()
    config = settings_or_exit("proteus", lambda: ProteusCLI.build_config(args))
    rules = settings_or_exit("proteus", lambda: ProteusCLI.build_rules(args, config))
    require_files("proteus", config.known_path, config.common_path, config.words_path)
    try:
        result = run(config, rules)
    except NetworkUnusable as error:
        messages(config).error(f"proteus: error: {error}")
        sys.exit(NETWORK)
    # the same exit codes as Huginn on its own, so a script can tell what happened
    if result is not None and result.stop_reason is not None:
        sys.exit(EXIT_CODES[result.stop_reason])

if __name__ == "__main__":
    # `python -m Proteus.Proteus`; the usual ways in are `proteus` and `python -m Proteus` (__main__.py)
    main()
