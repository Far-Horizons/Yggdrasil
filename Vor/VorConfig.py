from dataclasses import dataclass, field
from common.display import check_output_settings
from common.scope_settings import clean_scope_entries, check_exclusions
import ipaddress
import json
import math
import pathlib

VOR_CONFIG = pathlib.Path(__file__).parent / "vor_config.json"
# every source there is (decision CO2), in the order they are shown. What each one is: VorSources
CERTSPOTTER, HEXAWATCH, THC, CHAOS, VIRUSTOTAL, OTX = "certspotter", "hexawatch", "thc", "chaos", "virustotal", "otx"
SOURCES = (CERTSPOTTER, HEXAWATCH, THC, CHAOS, VIRUSTOTAL, OTX)


@dataclass # defaults are determined here
class VorConfig:
    # Scope settings, as a program page writes them: "*.example.com" covers every name below example.com, "example.com" only
    # that one name (common.scope); exclusions are read the same way
    scope           : list[str] | None = None   # required: its wildcard entries are what the sources are asked about
    scope_exclude   : list[str] | None = None   # out of scope, even inside a scope entry

    # Output settings
    output_path     : str | pathlib.Path | None = pathlib.Path(__file__).parent / "outputs/collected.json"  # the names with who knows them. None means no file
    names_path      : str | pathlib.Path | None = pathlib.Path(__file__).parent / "outputs/names.txt"       # only the names, one per line, for Proteus and Huginn. None means no file
    silent          : bool = False   # no progress, summary or other information on stderr; errors still show
    output          : str = "rich"   # "rich": a live dashboard in a terminal; "plain": lines of text (used anyway when stderr isn't a terminal)
    verbose         : int = 0        # with the rich style: 1 prints events above the dashboard, 2 even more

    # The sources (decision CO2)
    sources         : list[str] = field(default_factory=lambda: list(SOURCES))   # which ones to ask; one that needs a key is skipped without it
    keys_path       : str | pathlib.Path = pathlib.Path(__file__).parent / "keys.toml"      # their keys (VorKeys); no file means no keys
    source_rate     : float = 0.5    # the most requests per second to one source; one with a lower limit of its own keeps to that
    max_pages       : int = 50       # the most pages of answers per domain and source
    tries           : int = 3        # how often a request is sent before its source counts as failed
    http_timeout    : float = 30.0   # how long one request may take

    # Looking up the sources' own names
    resolvers       : list[str] = field(default_factory=lambda: ["1.1.1.1", "8.8.8.8"])  # tried in order until one answers
    dns_timeout     : float = 2.0    # how long one lookup waits for an answer from one resolver
    network_check   : bool = True    # refuse to run on a network where something answers in the resolvers' place (BifrostNetworkCheck)

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod
    def settings_in(cls, cfg_path: str | pathlib.Path | None = None) -> dict:
        # what the config file sets. None: the default one, which doesn't have to exist
        use_default = cfg_path is None
        if use_default:
            cfg_path = VOR_CONFIG
        try:
            with open(cfg_path, "r") as f:
                return json.load(f)
        except FileNotFoundError:
            if not use_default:
                raise
            return {}

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "VorConfig":
        cfg = cls.settings_in(cfg_path)
        if override is not None:
            cfg.update(override)
        return cls(**cfg)

    def enforce_consistency(self):
        if self.scope is None:
            raise ValueError("scope is required: it is what the sources are asked about. Set it with --scope DOMAIN")
        self.scope = clean_scope_entries("scope", self.scope)
        if self.scope_exclude is not None:
            self.scope_exclude = clean_scope_entries("scope_exclude", self.scope_exclude)
            check_exclusions(self.scope, self.scope_exclude)

        for name in ("output_path", "names_path", "keys_path"):
            path = getattr(self, name)
            if path is not None and pathlib.Path(path).is_dir():
                raise ValueError(f"{name} ({str(path)!r}) is a directory, this should be a file")
        check_output_settings(self)

        if not isinstance(self.sources, list) or not self.sources:
            raise ValueError(f"sources ({self.sources!r}) needs to be a list of at least one of {', '.join(SOURCES)}")
        unknown = [source for source in self.sources if source not in SOURCES]
        if unknown:
            raise ValueError(f"sources has {unknown}, which Vor doesn't know; it knows {', '.join(SOURCES)}")
        self.sources = [source for source in SOURCES if source in self.sources]     # each once

        for name in ("source_rate", "http_timeout", "dns_timeout"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < math.inf:
                raise ValueError(f"{name} ({value!r}) needs to be a number above 0")
        for name in ("max_pages", "tries"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} ({value!r}) needs to be a whole number of at least 1")

        if not isinstance(self.resolvers, list) or not self.resolvers:
            raise ValueError(f"resolvers ({self.resolvers!r}) needs to be a list of at least one resolver IP address")
        for address in self.resolvers:
            try:
                ipaddress.ip_address(address)
            except ValueError:
                raise ValueError(f"resolvers contains {address!r}, which isn't an IP address") from None
