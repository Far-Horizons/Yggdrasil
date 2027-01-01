from common.display import PLAIN, RICH, check_output_settings
from common.settings import check_resolvers, read_settings
from dataclasses import dataclass, field
import pathlib

SKULD_CONFIG = pathlib.Path(__file__).parent / "skuld_config.json"
REPO_ROOT = pathlib.Path(__file__).parent.parent


@dataclass # defaults are determined here
class SkuldConfig:
    # Skuld's own settings (decision SK6). When and what to scan isn't here: that is in each target's pipeline.toml
    db_path         : str | pathlib.Path = REPO_ROOT / "targets" / "skuld.db"   # the queue and the history of what ran (decision SK2)
    retry_minutes   : int   = 60    # a pipeline that failed is tried once more after this long, then it keeps to its schedule
    stall_minutes   : int   = 15    # a step that gets no further for this long is stopped; what it found is kept. Longer than a module waits for a server that wants rest (longest_wait, 10 minutes)
    network_check   : bool  = True  # don't start anything on a network where something answers in the resolvers' place. Off: only wait when there is no internet at all
    network_minutes : int   = 5     # while the network can't be used: look again after this long
    network_resolvers : list[str] = field(default_factory=lambda: ["1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4"])  # what the network is judged by: Cloudflare's and Google's resolvers. A module with others checks those itself
    notifications   : bool  = True  # messages on the desktop: new findings, failures, a network that tampers with DNS
    # The list of public resolvers for Huginn's and Proteus's pool (SkuldResolvers). A pipeline or a module's config file
    # that names a list of its own (resolvers_path) wins
    resolvers_path  : str | pathlib.Path = REPO_ROOT / "targets" / "resolvers.txt"
    resolvers_days  : int   = 7     # fetch it again after this long
    # The public lists Kuebiko recognises software by (SkuldSignatures, Kuebiko's decision TC7)
    signatures_update : bool = False    # update them by itself. Off: only `kuebiko update` does, by hand
    signatures_days : int   = 7     # and then this often
    # How a command shows itself in a terminal (SkuldDisplay, decision SD3)
    output          : str   = RICH  # "rich": a dashboard and tables; "plain": lines of text, as anywhere that isn't a terminal
    verbose         : int   = 0     # with rich: 1 also prints what is out of the ordinary above the dashboard (a slowdown, a dangling name), 2 everything

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "SkuldConfig":
        return cls(**read_settings(cfg_path, SKULD_CONFIG) | (override or {}))

    def enforce_consistency(self):
        if pathlib.Path(self.db_path).is_dir():
            raise ValueError(f"db_path ({str(self.db_path)!r}) is a directory; it should be the database file")
        if pathlib.Path(self.resolvers_path).is_dir():
            raise ValueError(f"resolvers_path ({str(self.resolvers_path)!r}) is a directory; it should be the file the list goes in")
        for name in ("retry_minutes", "stall_minutes", "network_minutes", "resolvers_days", "signatures_days"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} ({value!r}) needs to be a whole number of at least 1")
        check_resolvers("network_resolvers", self.network_resolvers)
        if self.output not in (RICH, PLAIN):        # "events" is for a module that is started by a program
            raise ValueError(f"output ({self.output!r}) needs to be {RICH!r} or {PLAIN!r}")
        check_output_settings(self)
        for name in ("network_check", "notifications", "signatures_update"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} ({getattr(self, name)!r}) needs to be true or false")
