from dataclasses import dataclass, field, fields
from Fulla.FullaPlace import check_copies_path
from Viracocha.ViracochaConfig import ViracochaConfig
from common.display import check_output_settings
from common.headers import check_headers
from common.path_settings import check_path_settings
from common.scope_settings import clean_scope_entries, check_exclusions
from common.settings import check_resolvers, read_settings
import math
import pathlib

EIDOLON_CONFIG = pathlib.Path(__file__).parent / "eidolon_config.json"
BROWSER_SETTINGS = {field.name for field in fields(ViracochaConfig)}


@dataclass # defaults are determined here
class EidolonConfig:
    # Scope settings, as a program page writes them: "*.example.com" covers every name below example.com, "example.com" only
    # that one name (common.scope); exclusions are read the same way
    scope           : list[str] | None = None   # required: Eidolon never opens a page outside the scope
    scope_exclude   : list[str] | None = None   # out of scope, even inside a scope entry
    path_scope      : list[str] | None = None   # only these parts of websites, "shop.example.com/api" (common.path_scope). None: all of every site in scope
    path_exclude    : list[str] | None = None   # parts of websites that are out of scope, "*/contact"

    # Output settings
    output_path     : str | pathlib.Path | None = pathlib.Path(__file__).parent / "outputs/looks.json"  # what was found. The pictures go in a folder next to it; None: neither
    copies_path     : str | pathlib.Path | None = None  # the folder where Fulla keeps what the pages loaded. None: the target's, or one next to the output
    silent          : bool = False   # no progress, summary or other information on stderr; errors still show
    output          : str = "rich"   # "rich": a live dashboard in a terminal; "plain": lines of text (used anyway when stderr isn't a terminal)
    verbose         : int = 0        # with the rich style: 1 prints events above the dashboard, 2 even more

    # The picture (decision SH12): what fits in a window of this size
    width           : int = 1280
    height          : int = 800
    quality         : int = 80       # of a picture that isn't kept exactly, 1 to 100

    # Which places are visited, and what is the same (decisions SH11, SH23, SH24)
    refresh_days    : int = 7        # a place that didn't change for Muninn is visited again after this many days
    same_picture    : float = 0.01   # percent of the pixels that may differ for the earlier picture to be kept instead of the new one
    same_look       : float = 0.055  # how far two fingerprints may be apart for two pages to look alike: 0 is the same, 1 has nothing in common
    look_threads    : int = 2        # processor threads for making fingerprints
    model_path      : str | pathlib.Path = pathlib.Path(__file__).parent / "model/dinov2-small.onnx"    # the model that makes them (`eidolon update`)

    # One page
    page_time       : float = 30.0   # how long opening one may take, in seconds; what is there by then is the page
    settle          : float = 1.0    # it is finished when it hasn't asked for anything for this long
    max_parts       : int = 150      # the most files one page gets
    max_part        : int = 5 * 1024 * 1024     # the most of one file, in bytes
    outside_parts   : bool = True    # styles, scripts, fonts and images may come from other companies (decision SH7)
    file_copy_minutes: float = 180   # a style, script, font or image may be a copy of at most this old (Gna's decision RQ4). 0: always a new one. The page itself is always new
    as_browser      : bool = True    # go as a normal Chrome (decision SH21). Off: say that it's Yggdrasil. A User-Agent in headers goes along either way
    headers         : list[str] = field(default_factory=list)   # extra headers for the target, "Name: value", e.g. a program's research header
    browser_settings: dict = field(default_factory=dict)        # the browser's own (ViracochaConfig), e.g. {"browser_memory": 2048}

    # How fast, and what happens when the target pushes back (decision SH9)
    http_rate       : float | None = None  # the most requests starting per second in this run, every file counts. None: only the target's limits (or Heimdall's default) hold it
    outside_rate    : float = 10.0   # and to other companies, for the files of a page (outside_parts): the target's limits don't count those
    pages_at_once   : int = 2        # pages that are open at the same time
    per_address     : int = 2        # the most requests at one server at the same time: names that share an address are on the same one
    http_timeout    : float = 10.0   # how long one file may take
    pause           : float = 30.0   # how long a server is left alone after it says "too many requests" (429), in seconds
    max_pauses      : int = 3        # after so many of those pauses, its other pages are skipped
    longest_wait    : float = 600.0  # a server that asks for a longer rest than this, in seconds, is skipped. Until then the others go on, and it is asked after that (Modgud's decision MO7)
    stall_after     : int = 5        # after so many pages in a row without an answer the run stops: they did answer Muninn

    # Looking names up
    resolvers       : list[str] = field(default_factory=lambda: ["1.1.1.1", "8.8.8.8"])  # tried in order until one answers
    dns_timeout     : float = 2.0    # how long one lookup waits for an answer from one resolver
    network_check   : bool = True    # refuse to run on a network where something answers in the place of the resolvers or the web (BifrostNetworkCheck)

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod
    def settings_in(cls, cfg_path: str | pathlib.Path | None = None) -> dict:
        # what the config file sets. None: the default one, which doesn't have to exist
        return read_settings(cfg_path, EIDOLON_CONFIG)

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "EidolonConfig":
        settings = cls.settings_in(cfg_path) | (override or {})
        # the browser's settings may be given by their own name, in the file and as flags; they are Viracocha's
        browser = dict(settings.pop("browser_settings", {})) | {name: settings.pop(name) for name in sorted(BROWSER_SETTINGS & set(settings))}
        return cls(browser_settings=browser, **settings)

    def browser_config(self) -> ViracochaConfig:
        # Viracocha's own config file, and over that what was set here
        return ViracochaConfig.from_json(override=self.browser_settings)

    def enforce_consistency(self):
        if self.scope is None:
            raise ValueError("scope is required, so no page outside the target is ever opened. Set it with --scope DOMAIN")
        self.scope = clean_scope_entries("scope", self.scope)
        if self.scope_exclude is not None:
            self.scope_exclude = clean_scope_entries("scope_exclude", self.scope_exclude)
            check_exclusions(self.scope, self.scope_exclude)
        check_path_settings(self)

        if self.output_path is not None and pathlib.Path(self.output_path).is_dir():
            raise ValueError(f"output_path ({str(self.output_path)!r}) is a directory, this output should be a file")
        check_copies_path(self)
        check_output_settings(self)

        for name in ("page_time", "settle", "http_rate", "outside_rate", "http_timeout", "pause", "longest_wait", "dns_timeout"):
            value = getattr(self, name)
            if name == "http_rate" and value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < math.inf:
                raise ValueError(f"{name} ({value!r}) needs to be a number above 0")
        if isinstance(self.file_copy_minutes, bool) or not isinstance(self.file_copy_minutes, int | float) or not 0 <= self.file_copy_minutes < math.inf:
            raise ValueError(f"file_copy_minutes ({self.file_copy_minutes!r}) needs to be a number of at least 0")
        if self.pause > self.longest_wait:
            raise ValueError(f"pause ({self.pause:g}) can't be longer than longest_wait ({self.longest_wait:g}): every server would be skipped at once")
        for name, least, most in (("width", 200, 4096), ("height", 200, 4096), ("quality", 1, 100), ("refresh_days", 0, 366), ("look_threads", 1, 64), ("max_parts", 1, None), ("max_part", 1, None), ("pages_at_once", 1, None), ("per_address", 1, None),
                                  ("max_pauses", 0, None), ("stall_after", 1, None)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < least or (most is not None and value > most):
                raise ValueError(f"{name} ({value!r}) needs to be a whole number of at least {least}" + (f" and at most {most}" if most is not None else ""))
        for name, most in (("same_picture", 100), ("same_look", 1)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= most:
                raise ValueError(f"{name} ({value!r}) needs to be a number from 0 to {most}")
        if self.settle >= self.page_time:
            raise ValueError(f"settle ({self.settle}) needs to be less than page_time ({self.page_time}): no page would ever be finished")

        check_headers("headers", self.headers)
        check_resolvers("resolvers", self.resolvers)
        if not isinstance(self.browser_settings, dict) or not set(self.browser_settings) <= BROWSER_SETTINGS:
            raise ValueError(f"browser_settings ({self.browser_settings!r}) can only have {', '.join(sorted(BROWSER_SETTINGS))}")
        self.browser_config()       # whether they can be right is Viracocha's to say
