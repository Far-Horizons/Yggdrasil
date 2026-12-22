from Proteus.ProteusConfig import ProteusConfig
from Proteus.ProteusHarvester import ProteusHarvester
from Proteus.ProteusIO import ProteusIO
from Proteus.ProteusPermutator import ProteusPermutator
from Huginn.HuginnResolver import HuginnResolver
from Huginn.HuginnResults import ResolverResult, EXIT_CODES
from Huginn.HuginnIO import write_result
from Proteus import ProteusCLI
from common.console import Console
from common.scope_hints import below_exact_hosts, half_closed
import sys

def run(config: ProteusConfig) -> ResolverResult | None:
    io = ProteusIO(config=config)
    harvester = ProteusHarvester(config=config)
    harvester.harvest(io.load_known())
    # seen_domains holds every valid known domain; the ones the harvester didn't keep are outside the scope, excluded, or have no registrable domain
    skipped = harvester.seen_domains - harvester.harvested_domains
    console = Console(silent=config.silent)
    if skipped:
        console.info(f"Skipped {len(skipped)} known domains outside the scope (or without a registrable domain)")
    added = harvester.harvest_scope()
    if added:
        console.info(f"Added {len(added)} exact host{'s' if len(added) != 1 else ''} of the scope to the known names")
    for hint in below_exact_hosts(skipped, config.scope, config.scope_exclude) + half_closed(config.scope, config.scope_exclude):
        console.info(hint)
    permutator = ProteusPermutator(config=config, harvested_domains=harvester.harvested_domains, common_words=io.load_common(), harvested_words=harvester.harvested_words, bases=harvester.bases)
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
    resolver = HuginnResolver(config=config.huginn)
    result = resolver.resolve_all(permutator.generated_domains, input_names=input_names, inferred_names=inferred_names)
    write_result(result, config.resolved_path)
    return result

def main() -> None:
    result = run(ProteusCLI.build_config(ProteusCLI.parse_args()))
    # the same exit codes as Huginn on its own, so a script can tell what happened
    if result is not None and result.stop_reason is not None:
        sys.exit(EXIT_CODES[result.stop_reason])

if __name__ == "__main__":
    # `python -m Proteus.Proteus`; the usual ways in are `proteus` and `python -m Proteus` (__main__.py)
    main()
