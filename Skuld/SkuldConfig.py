from Bifrost.BifrostServices import SERVICES
from dataclasses import dataclass
import json
import pathlib
import urllib.parse

SKULD_CONFIG = pathlib.Path(__file__).parent / "skuld_config.json"
REPO_ROOT = pathlib.Path(__file__).parent.parent


@dataclass # defaults are determined here
class SkuldConfig:
    # Skuld's own settings (decision SK6). When and what to scan isn't here: that is in each target's pipeline.toml
    db_path         : str | pathlib.Path = REPO_ROOT / "targets" / "skuld.db"   # the queue and the history of what ran (decision SK2)
    retry_minutes   : int   = 60    # a pipeline that failed is tried once more after this long, then it keeps to its schedule
    stall_minutes   : int   = 10    # a step that gets no further for this long is stopped; what it found is kept
    network_check   : bool  = True  # don't start anything on a network where something answers in the resolvers' place. Off: only wait when there is no internet at all
    network_minutes : int   = 5     # while the network can't be used: look again after this long
    notifications   : bool  = True  # messages on the desktop: new findings, failures, a network that tampers with DNS
    # The list of public resolvers for Huginn's and Proteus's pool (SkuldResolvers). A pipeline or a module's config file
    # that names a list of its own (resolvers_path) wins
    resolvers_path  : str | pathlib.Path = REPO_ROOT / "targets" / "resolvers.txt"
    resolvers_url   : str   = "https://public-dns.info/nameservers.txt"    # decision RL1: still kept up to date, unlike Trickest's
    resolvers_days  : int   = 7     # fetch it again after this long
    # The public lists Kuebiko recognises software by (SkuldSignatures, Kuebiko's decision TC7)
    signatures_update : bool = False    # update them by itself. Off: only `kuebiko update` does, by hand
    signatures_days : int   = 7     # and then this often

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "SkuldConfig":
        use_default = cfg_path is None
        if use_default:
            cfg_path = SKULD_CONFIG
        try:
            with open(cfg_path, "r") as f:
                cfg = json.load(f)
        except FileNotFoundError:
            if not use_default:
                raise
            cfg = {}
        if override is not None:
            cfg.update(override)
        return cls(**cfg)

    def enforce_consistency(self):
        if pathlib.Path(self.db_path).is_dir():
            raise ValueError(f"db_path ({str(self.db_path)!r}) is a directory; it should be the database file")
        if pathlib.Path(self.resolvers_path).is_dir():
            raise ValueError(f"resolvers_path ({str(self.resolvers_path)!r}) is a directory; it should be the file the list goes in")
        if not isinstance(self.resolvers_url, str) or not self.resolvers_url.startswith("https://"):
            raise ValueError(f"resolvers_url ({self.resolvers_url!r}) needs to start with https://, so nobody on the way can change the list")
        if urllib.parse.urlsplit(self.resolvers_url).hostname not in SERVICES:
            # known now, instead of a week from now when the list is fetched
            raise ValueError(f"resolvers_url ({self.resolvers_url!r}): Yggdrasil only downloads from the services it lists, and this isn't one "
                             f"of them ({', '.join(SERVICES)}). A new one is a line in Bifrost/BifrostServices.py")
        for name in ("retry_minutes", "stall_minutes", "network_minutes", "resolvers_days", "signatures_days"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} ({value!r}) needs to be a whole number of at least 1")
        for name in ("network_check", "notifications", "signatures_update"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} ({getattr(self, name)!r}) needs to be true or false")
