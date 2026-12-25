from dataclasses import dataclass, field
from Charon.CharonResults import COMMUNITY, CURATED
from common.display import check_output_settings
from common.headers import check_headers
from common.scope_settings import clean_scope_entries, check_exclusions
import ipaddress
import json
import pathlib

CHARON_CONFIG = pathlib.Path(__file__).parent / "charon_config.json"
PROVIDERS_FOLDER = pathlib.Path(__file__).parent / "providers"
BOTH = "both"
FINGERPRINT_SOURCES = (CURATED, COMMUNITY, BOTH)


@dataclass # defaults are determined here
class CharonConfig:
    # Scope settings, as a program page writes them: "*.example.com" covers every name below example.com, "example.com" only
    # that one name (common.scope); exclusions are read the same way
    scope           : list[str] | None = None   # required: Charon never checks a name outside the scope
    scope_exclude   : list[str] | None = None   # out of scope, even inside a scope entry

    # Output settings
    output_path     : str | pathlib.Path | None = pathlib.Path(__file__).parent / "outputs/takeover.json"  # where the findings are written. None means no file
    silent          : bool = False   # no progress, summary or other information on stderr; errors still show
    output          : str = "rich"   # "rich": a live dashboard in a terminal; "plain": lines of text (used anyway when stderr isn't a terminal)
    verbose         : int = 0        # with the rich style: 1 prints events above the dashboard, 2 even more

    # Provider lists (decision T4): which services can be taken over, and how to recognise them
    curated_path        : str | pathlib.Path = PROVIDERS_FOLDER / "curated.json"     # our own list
    community_path      : str | pathlib.Path = PROVIDERS_FOLDER / "community.json"   # the pinned copy of can-i-take-over-xyz's list
    fingerprint_sources : str = BOTH     # which lists to use: "curated", "community" or "both" (kept apart either way)

    # DNS checks (decision T6): whether every candidate still leads where it did, and whether a dangling target's domain is registered
    resolvers       : list[str] = field(default_factory=lambda: ["1.1.1.1", "8.8.8.8"])  # tried in order until one answers; they look up the names for the HTTP checks too
    dns_timeout     : float = 2.0   # how long one lookup waits for an answer from one resolver
    dns_concurrency : int = 10      # the most lookups waiting for an answer at the same time
    network_check   : bool = True   # refuse to run on a network where something answers in the resolvers' place (BifrostNetworkCheck)

    # HTTP checks (decision T5): each name that points at a known service, over https and http
    http_timeout     : float = 10.0     # how long one request may take
    http_concurrency : int = 10         # the most requests waiting for an answer at the same time
    http_rate        : float = 10.0     # the most requests starting per second (Heimdall's decision P2); a target's http limit can lower it
    headers          : list[str] = field(default_factory=list)   # extra headers, "Name: value" (decision T9), e.g. a program's research header

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod
    def settings_in(cls, cfg_path: str | pathlib.Path | None = None) -> dict:
        # what the config file sets. None: the default one, which doesn't have to exist
        use_default = cfg_path is None
        if use_default:
            cfg_path = CHARON_CONFIG
        try:
            with open(cfg_path, "r") as f:
                return json.load(f)
        except FileNotFoundError:
            if not use_default:
                raise
            return {}

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "CharonConfig":
        cfg = cls.settings_in(cfg_path)
        if override is not None:
            cfg.update(override)
        return cls(**cfg)

    def enforce_consistency(self):
        # scope checks: Charon sends requests about every name it checks, so a scope is always required (decision T11)
        if self.scope is None:
            raise ValueError("scope is required, so no name outside the target is ever checked. Set it with --scope DOMAIN")
        self.scope = clean_scope_entries("scope", self.scope)
        if self.scope_exclude is not None:
            self.scope_exclude = clean_scope_entries("scope_exclude", self.scope_exclude)
            check_exclusions(self.scope, self.scope_exclude)

        if self.output_path is not None and pathlib.Path(self.output_path).is_dir():
            raise ValueError(f"output_path ({self.output_path!r}) is a directory, this output should be a file")

        check_output_settings(self)

        if not isinstance(self.resolvers, list) or not self.resolvers:
            raise ValueError(f"resolvers ({self.resolvers!r}) needs to be a list of at least one resolver IP address")
        not_addresses = []
        for address in self.resolvers:
            try:
                ipaddress.ip_address(address)
            except (ValueError, TypeError):
                not_addresses.append(address)
        if not_addresses:
            raise ValueError(f"resolvers ({self.resolvers}) contains entries that aren't an IP address: {not_addresses}")
        if self.dns_timeout <= 0:
            raise ValueError(f"dns_timeout ({self.dns_timeout}) needs to be larger than 0 seconds")
        if isinstance(self.dns_concurrency, bool) or not isinstance(self.dns_concurrency, int) or self.dns_concurrency < 1:
            raise ValueError(f"dns_concurrency ({self.dns_concurrency!r}) needs to be a whole number of at least 1")

        if self.http_timeout <= 0:
            raise ValueError(f"http_timeout ({self.http_timeout}) needs to be larger than 0 seconds")
        if isinstance(self.http_concurrency, bool) or not isinstance(self.http_concurrency, int) or self.http_concurrency < 1:
            raise ValueError(f"http_concurrency ({self.http_concurrency!r}) needs to be a whole number of at least 1")
        if isinstance(self.http_rate, bool) or not isinstance(self.http_rate, int | float) or self.http_rate <= 0:
            raise ValueError(f"http_rate ({self.http_rate!r}) needs to be a number of requests per second above 0")
        check_headers("headers", self.headers)

        if self.fingerprint_sources not in FINGERPRINT_SOURCES:
            raise ValueError(f"fingerprint_sources ({self.fingerprint_sources!r}) needs to be one of {list(FINGERPRINT_SOURCES)}")
        for source in self.sources():
            path = self.curated_path if source == CURATED else self.community_path
            if not pathlib.Path(path).is_file():
                raise ValueError(f"{source}_path ({str(path)!r}) is not a file; it should be the {source} provider list")

    def sources(self) -> list[str]:
        # the provider lists this run uses, in the order their opinions are shown
        return [CURATED, COMMUNITY] if self.fingerprint_sources == BOTH else [self.fingerprint_sources]
