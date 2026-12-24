from dataclasses import dataclass
import json
import pathlib

MIMIR_CONFIG = pathlib.Path(__file__).parent / "mimir_config.json"
REPO_ROOT = pathlib.Path(__file__).parent.parent


@dataclass # defaults are determined here
class MimirConfig:
    # one database for every target (the project plan's decision S1a), next to the target folders (ST9); ignored by git twice (targets/, *.db).
    # The run folders aren't a setting: they live in each target's folder, which Heimdall's targets_path decides
    db_path : str | pathlib.Path = REPO_ROOT / "targets" / "yggdrasil.db"

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "MimirConfig":
        use_default = cfg_path is None
        if use_default:
            cfg_path = MIMIR_CONFIG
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
