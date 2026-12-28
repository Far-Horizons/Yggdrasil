from dataclasses import dataclass, field
from Fulla.FullaPlace import check_copies_path
from common.display import check_output_settings
from common.path_settings import check_path_settings
from common.scope_settings import clean_scope_entries, check_exclusions
from common.settings import read_settings
import pathlib

FOLDER = pathlib.Path(__file__).parent
KUEBIKO_CONFIG = FOLDER / "kuebiko_config.json"

# The kinds of software that say little about security (decision TC2), by the names webappanalyzer gives them. Something with a
# name in the vulnerability databases (CPE) is always shown, whatever its kind
HIDDEN_KINDS = [
    # sales
    "Ecommerce", "Payment processors", "Loyalty & rewards", "Buy now pay later", "Referral marketing", "Cart abandonment", "Shipping carriers", "Returns",
    "Livestreaming", "Cross border ecommerce", "Fulfilment", "Ecommerce frontends", "Shopify apps", "Shopify themes",
    # marketing and analytics
    "Marketing automation", "Advertising", "CRM", "SEO", "Affiliate programs", "Email", "Personalisation", "Retargeting", "RUM", "Segmentation", "Reviews",
    "Content curation", "Customer data platform", "Analytics", "Tag managers", "Surveys", "A/B Testing", "Browser fingerprinting",
    # booking, business, location and the rest
    "Appointment scheduling", "Reservations & delivery", "Ticket booking", "Live chat", "Accounting", "Recruitment & staffing", "Fundraising & donations", "Maps", "Geolocation",
    "Cookie compliance", "Accessibility", "Translation", "User onboarding", "Widgets", "Font scripts", "Video players", "Augmented reality", "SSL/TLS certificate authorities", "Performance", "Miscellaneous",
]


@dataclass # defaults are determined here
class KuebikoConfig:
    # What is looked at. Kuebiko sends nothing, so a scope isn't required: it only leaves sites out
    scope           : list[str] | None = None   # as a program page writes it (common.scope). None: every site in the file
    scope_exclude   : list[str] | None = None
    path_scope      : list[str] | None = None   # only these parts of websites, "shop.example.com/api" (common.path_scope). None: all of every site in scope
    path_exclude    : list[str] | None = None   # parts of websites that are out of scope, "*/contact"

    copies_path     : str | pathlib.Path | None = None  # the folder with the pages that Fulla keeps. None: the target's, or the one next to the web.json

    # The signatures
    lists_path      : str | pathlib.Path = FOLDER / "lists"             # the folder `kuebiko update` puts the public lists in. Not in git (decision TC1)
    own_list        : str | pathlib.Path = FOLDER / "own_signatures.json"   # our own list, which wins from the public ones
    max_age_days    : int = 30       # warn when the public lists were fetched longer ago (decision TC7)

    # What is reported
    min_certainty   : int = 50       # percent: software that is less certain is left out
    hidden_kinds    : list[str] = field(default_factory=lambda: list(HIDDEN_KINDS))     # written down, not shown (decision TC2)

    # Output settings
    output_path     : str | pathlib.Path | None = FOLDER / "outputs/technologies.json"  # None means no file
    silent          : bool = False   # no progress, summary or other information on stderr; errors still show
    output          : str = "rich"   # "rich": a live dashboard in a terminal; "plain": lines of text (used anyway when stderr isn't a terminal)
    verbose         : int = 0        # 1: every site in the report, and the kinds that are hidden; with the rich style also events above the dashboard

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod
    def settings_in(cls, cfg_path: str | pathlib.Path | None = None) -> dict:
        # what the config file sets. None: the default one, which doesn't have to exist
        return read_settings(cfg_path, KUEBIKO_CONFIG)

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "KuebikoConfig":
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
        if pathlib.Path(self.lists_path).is_file():
            raise ValueError(f"lists_path ({str(self.lists_path)!r}) is a file; it should be the folder the public lists are in")
        for name in ("own_list", "output_path"):
            value = getattr(self, name)
            if value is not None and pathlib.Path(value).is_dir():
                raise ValueError(f"{name} ({str(value)!r}) is a directory, this should be a file")
        check_output_settings(self)

        for name, least, most in (("max_age_days", 1, None), ("min_certainty", 1, 100)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < least or most is not None and value > most:
                raise ValueError(f"{name} ({value!r}) needs to be a whole number " + (f"from {least} to {most}" if most is not None else f"of at least {least}"))
        if not isinstance(self.hidden_kinds, list) or not all(isinstance(kind, str) for kind in self.hidden_kinds):
            raise ValueError(f"hidden_kinds ({self.hidden_kinds!r}) needs to be a list of kinds of software, like \"Analytics\"")
