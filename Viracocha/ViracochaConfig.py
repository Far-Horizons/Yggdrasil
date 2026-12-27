from dataclasses import dataclass
from common.settings import read_settings
import pathlib

VIRACOCHA_CONFIG = pathlib.Path(__file__).parent / "viracocha_config.json"
LEAST_MEMORY = 256          # MB; with less a browser doesn't start


@dataclass # defaults are determined here
class ViracochaConfig:
    """The browser's own settings. Viracocha has no command: a module that uses it takes these as `browser_settings` and has the flags."""
    browser         : str | pathlib.Path = "/usr/bin/google-chrome"     # the Chrome that is installed; its system keeps it up to date (Eidolon's decision SH5)
    browser_memory  : int = 3072     # MB, for the whole browser. A page that wants more is ended, and never costs the computer

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod # any setting in the JSON overrides the default; override (what the module that uses it was told) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "ViracochaConfig":
        return cls(**read_settings(cfg_path, VIRACOCHA_CONFIG) | (override or {}))

    def enforce_consistency(self):
        if not isinstance(self.browser, str | pathlib.Path) or not str(self.browser):
            raise ValueError(f"browser ({self.browser!r}) needs to be the path of a Chrome")
        if isinstance(self.browser_memory, bool) or not isinstance(self.browser_memory, int) or self.browser_memory < LEAST_MEMORY:
            raise ValueError(f"browser_memory ({self.browser_memory!r}) needs to be a whole number of MB of at least {LEAST_MEMORY}")
