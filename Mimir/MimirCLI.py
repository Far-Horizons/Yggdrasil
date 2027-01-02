import argparse
from Mimir.MimirConfig import MimirConfig
from Mimir.MimirQuery import VERDICTS
from Mimir.MimirSchema import STATUSES

MENTIONED = ("address", "form", "name")
# the strongest first: Seshat's, which a test in the root tests/ keeps in step
FOUND_AS = ("link", "redirect", "form", "call", "wanted", "file", "route", "header", "data", "comment", "text")

# Every settings flag is named after the MimirConfig setting it belongs to, and none has a default here: None means
# "not given", so build_config() can tell a real value apart from a flag left out. They go before the command:
# `mimir --db-path FILE import --target canterbury resolved.json`.

NOT_SETTINGS = ("command", "target", "files", "cfg_path", "status", "host", "verdict", "in_place", "output", "missing", "all", "product", "what", "found_as")     # arguments that aren't settings in MimirConfig


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="mimir", description="Mimir: the store. Imports module output files into one database per Yggdrasil, keeps them as the record, and answers questions about a target's history")
    parser.add_argument("-c", "--config", dest="cfg_path", metavar="PATH", help="JSON config file to use instead of the default mimir_config.json")
    parser.add_argument("--db-path", metavar="FILE", help="the database (default the repo's targets/yggdrasil.db)")

    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    importing = commands.add_parser("import", help="copy output files into the target's run folders and import them")
    importing.add_argument("--target", required=True, metavar="NAME|PATH", help="the target (Heimdall) the files belong to")
    importing.add_argument("files", nargs="+", metavar="FILE", help="resolved.json (Huginn, Proteus) or takeover.json (Charon) or changes.json (Argus) or collected.json (Vor) or web.json (Muninn, with its pages) or technologies.json (Kuebiko) or looks.json (Eidolon, with its pictures) or mentions.json (Seshat) files; a resolved.json before the takeover.json that read it, so the two are linked")

    importing.add_argument("--in-place", action="store_true", help="the file is already in a folder of its own among the target's runs, whose name starts with a dot (written there by Skuld): the folder gets its real name, nothing is copied")

    commands.add_parser("rebuild", help="build the database again from every target's run folders, e.g. after its schema changed")

    # reading: the target is a name in the store, so these work without its target file
    runs = commands.add_parser("runs", help="a target's imported runs, oldest first")
    names = commands.add_parser("names", help="every name a target's runs checked: its latest status, and when it was first and last seen")
    names.add_argument("--status", choices=STATUSES, help="only the names whose latest status this is")
    history = commands.add_parser("history", help="what each run said about one name")
    findings = commands.add_parser("findings", help="each name's latest takeover findings, most serious first")
    findings.add_argument("--verdict", choices=VERDICTS, help="only the findings with this verdict")
    changes = commands.add_parser("changes", help="what Argus reported about a target, oldest first")
    collected = commands.add_parser("collected", help="the names outside sources know (Vor): who knows each one, whether it is in DNS, and until when it is on a certificate")
    collected.add_argument("--missing", action="store_true", help="only the names that don't exist in DNS; with a certificate that is still valid it may be an internal host")
    sites = commands.add_parser("sites", help="what last answered at each address over HTTP (Muninn)")
    sites.add_argument("--all", action="store_true", help="also the addresses where nothing answered")
    technologies = commands.add_parser("technologies", help="which software runs where (Kuebiko), of one target or of all of them")
    technologies.add_argument("--product", metavar="TEXT", help="only products with this in their name, e.g. jenkins")
    technologies.add_argument("--all", action="store_true", help="also the kinds that say little about security, like analytics")
    technologies.add_argument("target", metavar="NAME", nargs="?", help="the target's name; without it: every target")
    looks = commands.add_parser("looks", help="what each website looks like (Eidolon): where its last picture is")
    looks.add_argument("--all", action="store_true", help="also the places without a picture, and why")
    mentions = commands.add_parser("mentions", help="what kept pages and scripts mention (Seshat): addresses, forms and names, and how each was mentioned. They may not exist")
    mentions.add_argument("--what", choices=MENTIONED, help="only this kind")
    mentions.add_argument("--found-as", nargs="+", choices=FOUND_AS, metavar="HOW", help=f"only what was mentioned in one of these ways: {', '.join(FOUND_AS)}. Put NAME before this flag")
    mentions.add_argument("--all", action="store_true", help="also what is out of scope")
    export = commands.add_parser("export", help="write what the store last knew about every name as a resolved.json, for a module to read (it can't be imported again)")
    export.add_argument("--output", required=True, metavar="FILE", help="the file to write")
    for command in (runs, names, history, findings, changes, collected, sites, looks, mentions, export):
        command.add_argument("target", metavar="NAME", help="the target's name")
    history.add_argument("host", metavar="HOST", help="the name to look up, e.g. www.example.com")
    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> MimirConfig:
    overrides = {key: value for key, value in vars(args).items() if key not in NOT_SETTINGS and value is not None}
    return MimirConfig.from_json(cfg_path=args.cfg_path, override=overrides)
