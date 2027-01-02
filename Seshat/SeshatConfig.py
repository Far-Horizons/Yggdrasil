from dataclasses import dataclass
from Fulla.FullaPlace import check_copies_path
from common.display import check_output_settings
from common.path_settings import check_path_settings
from common.scope_settings import clean_scope_entries, check_exclusions
from common.settings import read_settings
import pathlib

FOLDER = pathlib.Path(__file__).parent
SESHAT_CONFIG = FOLDER / "seshat_config.json"
LEAST_MEMORY = 256      # MB: a process of its own needs some before it has read anything


@dataclass # defaults are determined here
class SeshatConfig:
    # Seshat sends nothing, so a scope isn't required: it says of every mention whether it is in scope, and leaves out texts of visits outside it
    scope           : list[str] | None = None   # as a program page writes it (common.scope)
    scope_exclude   : list[str] | None = None
    path_scope      : list[str] | None = None   # only these parts of websites, "shop.example.com/api" (common.path_scope)
    path_exclude    : list[str] | None = None   # parts of websites that are out of scope, "*/contact"

    copies_path     : str | pathlib.Path | None = None  # the folder with what Fulla keeps. None: the target's
    mark            : bool = False   # mark what was read, so the next run leaves it out. Off: for looking at something by hand. Skuld does it after its import

    # A page can be made to choke whoever reads it, so every text is read in a process of its own with limits (SeshatBox). Over a limit it is only searched as text
    text_time       : float = 20.0   # seconds for one text
    text_memory     : int = 1024     # MB for one text
    at_once         : int = 4        # texts that are read at the same time

    # Output settings
    output_path     : str | pathlib.Path | None = FOLDER / "outputs/mentions.json"  # None means no file
    silent          : bool = False   # no progress, summary or other information on stderr; errors still show
    output          : str = "rich"   # "rich": a live dashboard in a terminal; "plain": lines of text (used anyway when stderr isn't a terminal)
    verbose         : int = 0        # 1: more of everything in the report; with the rich style also events above the dashboard

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod
    def settings_in(cls, cfg_path: str | pathlib.Path | None = None) -> dict:
        # what the config file sets. None: the default one, which doesn't have to exist
        return read_settings(cfg_path, SESHAT_CONFIG)

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "SeshatConfig":
        return cls(**cls.settings_in(cfg_path) | (override or {}))

    def enforce_consistency(self):
        if self.scope is not None:
            self.scope = clean_scope_entries("scope", self.scope)
        if self.scope_exclude is not None:
            self.scope_exclude = clean_scope_entries("scope_exclude", self.scope_exclude)
            if self.scope is None:
                raise ValueError("scope_exclude needs a scope to take something away from")
            check_exclusions(self.scope, self.scope_exclude)
        check_path_settings(self)

        check_copies_path(self)
        if not isinstance(self.mark, bool):
            raise ValueError(f"mark ({self.mark!r}) needs to be true or false")
        if self.output_path is not None and pathlib.Path(self.output_path).is_dir():
            raise ValueError(f"output_path ({str(self.output_path)!r}) is a directory, this should be a file")
        check_output_settings(self)

        if isinstance(self.text_time, bool) or not isinstance(self.text_time, int | float) or not 0 < self.text_time < float("inf"):
            raise ValueError(f"text_time ({self.text_time!r}) needs to be a number of seconds above 0")
        for name, least in (("text_memory", LEAST_MEMORY), ("at_once", 1)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < least:
                raise ValueError(f"{name} ({value!r}) needs to be a whole number of at least {least}")
