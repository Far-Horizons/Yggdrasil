from dataclasses import dataclass, field
from Fulla.FullaPlace import check_copies_path
from common.display import check_output_settings
from common.headers import check_headers
from common.path_settings import check_path_settings
from common.scope_settings import clean_scope_entries, check_exclusions
from common.settings import check_resolvers, read_settings
import math
import pathlib

MUNINN_CONFIG = pathlib.Path(__file__).parent / "muninn_config.json"


@dataclass # defaults are determined here
class MuninnConfig:
    # Scope settings, as a program page writes them: "*.example.com" covers every name below example.com, "example.com" only
    # that one name (common.scope); exclusions are read the same way
    scope           : list[str] | None = None   # required: Muninn never asks a name outside the scope
    scope_exclude   : list[str] | None = None   # out of scope, even inside a scope entry
    path_scope      : list[str] | None = None   # only these parts of websites, "shop.example.com/api" (common.path_scope). None: all of every site in scope
    path_exclude    : list[str] | None = None   # parts of websites that are out of scope, "*/contact"

    # Output settings
    output_path     : str | pathlib.Path | None = pathlib.Path(__file__).parent / "outputs/web.json"  # what answered. None means no file
    copies_path     : str | pathlib.Path | None = None  # the folder where Fulla keeps the pages. None: the target's, or one next to the output
    silent          : bool = False   # no progress, summary or other information on stderr; errors still show
    output          : str = "rich"   # "rich": a live dashboard in a terminal; "plain": lines of text (used anyway when stderr isn't a terminal)
    verbose         : int = 0        # with the rich style: 1 prints events above the dashboard, 2 even more

    # What is asked
    ports           : list[int] = field(default_factory=lambda: [80, 443])  # 80: http, 443: https, any other: https, and http when that doesn't answer (decision HP3)
    redirects       : int = 5        # the most redirects that are followed, within the scope
    favicon         : bool = True    # also ask for the site's icon
    max_body        : int = 512 * 1024      # the most of a page that is read, in bytes
    copy_minutes    : float = 10     # an answer that is at most this old is used instead of asking again: Charon asks for many of the same pages right before (Gna's decisions RQ4, RQ10). 0: always ask
    keep_pages      : bool = True    # have the pages kept (decision HP9). Off: only a note of each
    as_browser      : bool = True    # go as a normal Chrome (Eidolon's decision SH21). Off: say that it's Yggdrasil. A User-Agent in headers goes along either way
    headers         : list[str] = field(default_factory=list)   # extra headers, "Name: value", e.g. a program's research header

    # How fast, and what happens when the target pushes back (decision HP8)
    http_rate       : float | None = None  # the most requests starting per second in this run. None: only the target's limits (or Heimdall's default) hold it
    http_concurrency: int = 50       # the most requests waiting for an answer at the same time
    per_address     : int = 2        # the most of those at one server: names that share an address are on the same one
    http_timeout    : float = 10.0   # how long one request may take
    pause           : float = 30.0   # how long a server is left alone after it says "too many requests" (429), in seconds
    max_pauses      : int = 3        # after so many of those pauses, its other names are skipped
    longest_wait    : float = 600.0  # a server that asks for a longer rest than this, in seconds, is skipped. Until then the others go on, and it is asked after that (Modgud's decision MO7)
    stall_after     : int = 20       # after so many requests in a row without an answer, a site that did answer is asked again: if that is silent too, the run stops

    # Looking names up
    resolvers       : list[str] = field(default_factory=lambda: ["1.1.1.1", "8.8.8.8"])  # tried in order until one answers
    dns_timeout     : float = 2.0    # how long one lookup waits for an answer from one resolver
    network_check   : bool = True    # refuse to run on a network where something answers in the place of the resolvers or the web (BifrostNetworkCheck)

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod
    def settings_in(cls, cfg_path: str | pathlib.Path | None = None) -> dict:
        # what the config file sets. None: the default one, which doesn't have to exist
        return read_settings(cfg_path, MUNINN_CONFIG)

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "MuninnConfig":
        return cls(**cls.settings_in(cfg_path) | (override or {}))

    def enforce_consistency(self):
        if self.scope is None:
            raise ValueError("scope is required, so no name outside the target is ever asked. Set it with --scope DOMAIN")
        self.scope = clean_scope_entries("scope", self.scope)
        if self.scope_exclude is not None:
            self.scope_exclude = clean_scope_entries("scope_exclude", self.scope_exclude)
            check_exclusions(self.scope, self.scope_exclude)
        check_path_settings(self)

        if self.output_path is not None and pathlib.Path(self.output_path).is_dir():
            raise ValueError(f"output_path ({str(self.output_path)!r}) is a directory, this output should be a file")
        check_copies_path(self)
        check_output_settings(self)

        if not isinstance(self.ports, list) or not self.ports or not all(whole(port, 1) and port <= 65535 for port in self.ports):
            raise ValueError(f"ports ({self.ports!r}) needs to be a list of at least one port number from 1 to 65535")
        self.ports = sorted(set(self.ports))

        for name in ("http_rate", "http_timeout", "pause", "longest_wait", "dns_timeout"):
            value = getattr(self, name)
            if name == "http_rate" and value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < math.inf:
                raise ValueError(f"{name} ({value!r}) needs to be a number above 0")
        if self.pause > self.longest_wait:
            raise ValueError(f"pause ({self.pause:g}) can't be longer than longest_wait ({self.longest_wait:g}): every server would be skipped at once")
        for name, least in (("redirects", 0), ("max_body", 1), ("http_concurrency", 1), ("per_address", 1), ("max_pauses", 0), ("stall_after", 1)):
            value = getattr(self, name)
            if not whole(value, least):
                raise ValueError(f"{name} ({value!r}) needs to be a whole number of at least {least}")

        if isinstance(self.copy_minutes, bool) or not isinstance(self.copy_minutes, int | float) or not 0 <= self.copy_minutes < math.inf:
            raise ValueError(f"copy_minutes ({self.copy_minutes!r}) needs to be a number of at least 0")
        check_headers("headers", self.headers)

        check_resolvers("resolvers", self.resolvers)


def whole(value, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least
