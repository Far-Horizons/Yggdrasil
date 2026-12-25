from dataclasses import dataclass
from common.display import check_output_settings
from common.settings import read_settings
import pathlib

ARGUS_CONFIG = pathlib.Path(__file__).parent / "argus_config.json"


@dataclass # defaults are determined here
class ArgusConfig:
    # What counts as a change
    confirm_runs    : int = 2       # a name, an address, a website, software or a wildcard counts as gone after this many runs in a row that say so (decision AG4)
    network_v4      : int = 24      # a name moved when none of its addresses are in a network of this size it was seen in before (decision AG5)
    network_v6      : int = 48      # the same for IPv6 addresses

    # Output settings
    output_path     : str | pathlib.Path | None = pathlib.Path(__file__).parent / "outputs/changes.json"  # where the report is written. None means no file
    silent          : bool = False  # no report or other information on stderr; errors still show
    output          : str = "rich"  # "rich": tables in a terminal; "plain": lines of text (used anyway when stderr isn't a terminal)
    verbose         : int = 0       # 1 or more: every new address of a name, every likely internal name and every place with the same change to its software, instead of the first few

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "ArgusConfig":
        return cls(**read_settings(cfg_path, ARGUS_CONFIG) | (override or {}))

    def enforce_consistency(self):
        for name, low, high in (("confirm_runs", 1, None), ("network_v4", 1, 32), ("network_v6", 1, 128)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < low or (high is not None and value > high):
                raise ValueError(f"{name} ({value!r}) needs to be a whole number " + (f"from {low} to {high}" if high is not None else f"of at least {low}"))
        if self.output_path is not None and pathlib.Path(self.output_path).is_dir():
            raise ValueError(f"output_path ({str(self.output_path)!r}) is a directory, this output should be a file")
        check_output_settings(self)
