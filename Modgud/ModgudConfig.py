from common.settings import read_settings
from dataclasses import dataclass
import math
import pathlib

MODGUD_CONFIG = pathlib.Path(__file__).parent / "modgud_config.json"


@dataclass # defaults are determined here
class ModgudConfig:
    """How carefully servers are treated, the same for every module and target. Modules take these from modgud_config.json."""
    # What a refusal teaches (decisions MO4, MO6)
    stay_below      : float = 0.8    # of what a server got in the minute before it refused us: that is what it gets from then on
    least_requests  : int = 5        # with fewer in that minute our speed wasn't the reason, and nothing is learned

    # Speeding up again (decision MO5)
    days_before_more: int = 3        # good days: the limit held us back and nobody refused us. Every refusal doubles this for that server
    more            : float = 1.25   # times as fast, after those

    # Rest (Gna's decisions RQ15, RQ16)
    max_rest_hours  : float = 24     # a server that asks to be left alone gets as long as it asks, and this at most

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "ModgudConfig":
        return cls(**read_settings(cfg_path, MODGUD_CONFIG) | (override or {}))

    def enforce_consistency(self):
        for name in ("least_requests", "days_before_more"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} ({value!r}) needs to be a whole number of at least 1")
        for name, above, most in (("stay_below", 0, 1), ("more", 1, math.inf), ("max_rest_hours", 0, math.inf)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int | float) or not above < value < math.inf or value > most:
                raise ValueError(f"{name} ({value!r}) needs to be a number above {above}" + (f", and at most {most}" if most < math.inf else ""))
