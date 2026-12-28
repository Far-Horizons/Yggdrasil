from common.settings import read_settings
from dataclasses import dataclass
import pathlib

FULLA_CONFIG = pathlib.Path(__file__).parent / "fulla_config.json"


@dataclass # defaults are determined here
class FullaConfig:
    """The collection's own settings, the same for every module that uses it. Where it is, is a setting of the module that runs (copies_path)."""
    expire_days : int | None = None     # copies older than this are deleted when a run opens the collection (WS15 in HTTPStructure). None: they stay

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "FullaConfig":
        return cls(**read_settings(cfg_path, FULLA_CONFIG) | (override or {}))

    def enforce_consistency(self):
        days = self.expire_days
        if days is not None and (isinstance(days, bool) or not isinstance(days, int) or days < 1):
            raise ValueError(f"expire_days ({days!r}) needs to be a whole number of at least 1, or nothing for copies that stay")
