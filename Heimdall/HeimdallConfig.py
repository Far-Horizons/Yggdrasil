from dataclasses import dataclass
import json
import pathlib

HEIMDALL_CONFIG = pathlib.Path(__file__).parent / "heimdall_config.json"
REPO_ROOT = pathlib.Path(__file__).parent.parent


@dataclass # defaults are determined here
class HeimdallConfig:
    # Heimdall's own settings (decision P5). Modules that load a target with --target use these too (from the default
    # heimdall_config.json), so a target name means the same folder everywhere
    targets_path        : str | pathlib.Path = REPO_ROOT / "targets"   # one folder per target, each with its target.toml (ignored by git)
    rules_max_age_days  : int = 30      # a warning when a target's rules were last checked longer ago than this (decision R9)

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "HeimdallConfig":
        use_default = cfg_path is None
        if use_default:
            cfg_path = HEIMDALL_CONFIG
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
        if pathlib.Path(self.targets_path).is_file():
            raise ValueError(f"targets_path ({str(self.targets_path)!r}) is a file; it should be the folder that holds one folder per target")
        days = self.rules_max_age_days
        if isinstance(days, bool) or not isinstance(days, int) or days < 1:
            raise ValueError(f"rules_max_age_days ({days!r}) needs to be a whole number of at least 1")
