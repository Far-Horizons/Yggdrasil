from dataclasses import dataclass, field
from common.display import check_output_settings
from common.headers import check_headers, header_name
from common.scope_settings import clean_scope_entries, check_exclusions
import ipaddress
import json
import math
import pathlib

MUNINN_CONFIG = pathlib.Path(__file__).parent / "muninn_config.json"
# what a normal browser says it is. Chrome leaves out its smaller version numbers itself
BROWSER = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"


@dataclass # defaults are determined here
class MuninnConfig:
    # Scope settings, as a program page writes them: "*.example.com" covers every name below example.com, "example.com" only
    # that one name (common.scope); exclusions are read the same way
    scope           : list[str] | None = None   # required: Muninn never asks a name outside the scope
    scope_exclude   : list[str] | None = None   # out of scope, even inside a scope entry

    # Output settings
    output_path     : str | pathlib.Path | None = pathlib.Path(__file__).parent / "outputs/web.json"  # what answered. None means no file, and no kept pages
    silent          : bool = False   # no progress, summary or other information on stderr; errors still show
    output          : str = "rich"   # "rich": a live dashboard in a terminal; "plain": lines of text (used anyway when stderr isn't a terminal)
    verbose         : int = 0        # with the rich style: 1 prints events above the dashboard, 2 even more

    # What is asked
    ports           : list[int] = field(default_factory=lambda: [80, 443])  # 80: http, 443: https, any other: https, and http when that doesn't answer (decision HP3)
    redirects       : int = 5        # the most redirects that are followed, within the scope
    favicon         : bool = True    # also ask for the site's icon
    max_body        : int = 512 * 1024      # the most of a page that is read, in bytes
    keep_pages      : bool = True    # keep the pages next to the results (decision HP9)
    browser_retry   : bool = True    # after a 403, try once more as a normal browser (decision HP7). Never when headers sets a User-Agent
    browser_agent   : str = BROWSER  # the User-Agent it does that with
    headers         : list[str] = field(default_factory=list)   # extra headers, "Name: value", e.g. a program's research header

    # How fast, and what happens when the target pushes back (decision HP8)
    http_rate       : float = 10.0   # the most requests starting per second; a target's http limit can lower it
    http_concurrency: int = 50       # the most requests waiting for an answer at the same time
    per_address     : int = 2        # the most of those at one server: names that share an address are on the same one
    http_timeout    : float = 10.0   # how long one request may take
    pause           : float = 30.0   # how long a server is left alone after it says "too many requests" (429), in seconds
    max_pauses      : int = 3        # after so many of those pauses, its other names are skipped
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
        use_default = cfg_path is None
        if use_default:
            cfg_path = MUNINN_CONFIG
        try:
            with open(cfg_path, "r") as f:
                return json.load(f)
        except FileNotFoundError:
            if not use_default:
                raise
            return {}

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "MuninnConfig":
        cfg = cls.settings_in(cfg_path)
        if override is not None:
            cfg.update(override)
        return cls(**cfg)

    @property
    def tries_as_browser(self) -> bool:
        # a User-Agent that was asked for, by the program or by me, is never replaced
        return self.browser_retry and not any(header_name(header) == "user-agent" for header in self.headers)

    def enforce_consistency(self):
        if self.scope is None:
            raise ValueError("scope is required, so no name outside the target is ever asked. Set it with --scope DOMAIN")
        self.scope = clean_scope_entries("scope", self.scope)
        if self.scope_exclude is not None:
            self.scope_exclude = clean_scope_entries("scope_exclude", self.scope_exclude)
            check_exclusions(self.scope, self.scope_exclude)

        if self.output_path is not None and pathlib.Path(self.output_path).is_dir():
            raise ValueError(f"output_path ({str(self.output_path)!r}) is a directory, this output should be a file")
        check_output_settings(self)

        if not isinstance(self.ports, list) or not self.ports or not all(whole(port, 1) and port <= 65535 for port in self.ports):
            raise ValueError(f"ports ({self.ports!r}) needs to be a list of at least one port number from 1 to 65535")
        self.ports = sorted(set(self.ports))

        for name in ("http_rate", "http_timeout", "pause", "dns_timeout"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < math.inf:
                raise ValueError(f"{name} ({value!r}) needs to be a number above 0")
        for name, least in (("redirects", 0), ("max_body", 1), ("http_concurrency", 1), ("per_address", 1), ("max_pauses", 0), ("stall_after", 1)):
            value = getattr(self, name)
            if not whole(value, least):
                raise ValueError(f"{name} ({value!r}) needs to be a whole number of at least {least}")

        check_headers("headers", self.headers)
        if not isinstance(self.browser_agent, str) or not self.browser_agent.strip():
            raise ValueError(f"browser_agent ({self.browser_agent!r}) needs to be a browser's User-Agent text")
        check_headers("browser_agent", [f"User-Agent: {self.browser_agent}"])

        if not isinstance(self.resolvers, list) or not self.resolvers:
            raise ValueError(f"resolvers ({self.resolvers!r}) needs to be a list of at least one resolver IP address")
        for address in self.resolvers:
            try:
                ipaddress.ip_address(address)
            except ValueError:
                raise ValueError(f"resolvers contains {address!r}, which isn't an IP address") from None


def whole(value, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least
