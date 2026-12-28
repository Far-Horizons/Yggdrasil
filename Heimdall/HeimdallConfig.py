from Heimdall.HeimdallTarget import DNS, HTTP
from common.settings import read_settings
from dataclasses import dataclass
import math
import pathlib

HEIMDALL_CONFIG = pathlib.Path(__file__).parent / "heimdall_config.json"
REPO_ROOT = pathlib.Path(__file__).parent.parent


@dataclass # defaults are determined here
class HeimdallConfig:
    # Heimdall's own settings (decision P5). Modules that load a target with --target use these too (from the default
    # heimdall_config.json), so a target name means the same folder everywhere
    targets_path        : str | pathlib.Path = REPO_ROOT / "targets"   # one folder per target, each with its target.toml (ignored by git)
    rules_max_age_days  : int = 30      # a warning when a target's rules were last checked longer ago than this (decision R9)

    # What holds a run without a target, and what is recommended when a target file has no rate (decisions PA11, PA12 in commonPathScope)
    default_http_rate   : float = 10    # requests per second, to all websites together
    default_dns_rate    : float = 200   # lookups per second: as many as Huginn asks one group of a target's own nameservers at most

    # How long a server that says "too many requests" is left alone at most, however long it asks for (Gna's decision RQ16; Bifrost's BifrostPauses)
    max_rest_hours      : float = 24

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "HeimdallConfig":
        return cls(**read_settings(cfg_path, HEIMDALL_CONFIG) | (override or {}))

    def enforce_consistency(self):
        if pathlib.Path(self.targets_path).is_file():
            raise ValueError(f"targets_path ({str(self.targets_path)!r}) is a file; it should be the folder that holds one folder per target")
        days = self.rules_max_age_days
        if isinstance(days, bool) or not isinstance(days, int) or days < 1:
            raise ValueError(f"rules_max_age_days ({days!r}) needs to be a whole number of at least 1")
        hours = self.max_rest_hours
        if isinstance(hours, bool) or not isinstance(hours, int | float) or not 0 < hours < math.inf:
            raise ValueError(f"max_rest_hours ({hours!r}) needs to be a number of hours above 0")
        for name in ("default_http_rate", "default_dns_rate"):
            rate = getattr(self, name)
            if isinstance(rate, bool) or not isinstance(rate, int | float) or not 0 < rate < math.inf:
                raise ValueError(f"{name} ({rate!r}) needs to be a number per second above 0")

    @property
    def default_rates(self) -> dict[str, float]:
        return {HTTP: float(self.default_http_rate), DNS: float(self.default_dns_rate)}
