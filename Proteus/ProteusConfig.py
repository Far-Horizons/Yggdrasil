from dataclasses import dataclass, field
from common.display import check_output_settings
from common.domains import is_valid_domain
from common.scope_settings import clean_scope_entries, check_exclusions
from common.settings import read_settings
from Huginn.HuginnConfig import HuginnConfig, RESOLVER_SETTINGS, SET_BY_CALLER
import pathlib

PROTEUS_CONFIG = pathlib.Path(__file__).parent / "proteus_config.json"

@dataclass # defaults are determined here
class ProteusConfig:
    # IO settings
    known_path      : str | pathlib.Path
    common_path     : str | pathlib.Path        = pathlib.Path(__file__).parent / "common_words/most_common.txt"
    max_common_words: int | None                = None  # Maximum amount of common words used in the word list for the permutator. None means limit is set equal to max permutation words.
    words_path      : str | pathlib.Path | None = None  # names that are only there for their words: harvested, never guessed on or looked up (Vor's decision CO10). None means there are none
    gen_domains_path: str | pathlib.Path | None = pathlib.Path(__file__).parent / "outputs/gen_domains.txt" # default file name for generated domains. None means generated domains are not outputted to a file
    resolved_path   : str | pathlib.Path | None = pathlib.Path(__file__).parent / "outputs/resolved.json"

    # Scope settings, as a program page writes them: "*.example.com" covers every name below example.com, "example.com" only
    # that one name (common.scope); exclusions are read the same way
    scope           : list[str] | None = None   # required when resolve is on. None means no scope: the apex comes from the public suffix list
    scope_exclude   : list[str] | None = None   # out of scope, even inside a scope entry

    # Output settings
    silent          : bool = False   # no progress, summary or other information on stderr; errors still show
    output          : str = "rich"   # "rich": a live dashboard in a terminal; "plain": lines of text (used anyway when stderr isn't a terminal)
    verbose         : int = 0        # with the rich style: 1 prints events (rate changes, liars, finds) above the dashboard, 2 also every dropped pool resolver

    # Harvester settings
    harvest_split_hyphens: bool = True

    # Permutator word list settings
    max_permutation_words:  int | None  = 500   # Maximum amount of words used by the permutator
    common_word_priority:   bool        = True  # Should the common word list have priority over harvested words?
    min_word_occurrence:    int | None  = None  # Minimum amount of times a word needs to be harvested before being used in the permutator

    # Permutation Strategy toggles
    enable_prepend          : bool = True
    enable_insert           : bool = True
    enable_hyphenate        : bool = True
    enable_concat           : bool = True
    enable_replace          : bool = True
    enable_add_numbers      : bool = True
    enable_replace_numbers  : bool = True

    # Permutation Strategy depth toggles
    # If deep_all is set to True, the other depth toggles default to True. They can be individually set to False.
    # If deep_all is set to False, the other depth toggles default to False. They can be individually set to True.
    deep_all            : bool        = True
    deep_hyphenate      : bool | None = None
    deep_concat         : bool | None = None
    deep_add_numbers    : bool | None = None

    # Permutation Strategy customization
    numbers_floor               : int   = 0     # inclusive
    numbers_ceiling             : int   = 9     # inclusive
    numbers_zero_padding        : bool  = True  # This causes the permutator to also do zero padding, without zero padding will still be done
    numbers_zero_padding_depth  : int   = 2     # The maximum digits a number will be padded to. For example, with depth 3, and number 1, the following will be generated: 1, 01, 001.

    guess_last      : list[str] = field(default_factory=list)  # guesses at or below these names come after all others: places full of names that lead to the same site

    # Resolving: Huginn does it, with Proteus's scope, exclusions and silent setting
    resolve         : bool = True
    huginn_settings : dict = field(default_factory=dict)    # Huginn's resolver settings (see HuginnConfig), e.g. {"resolver_rate": 20}
    huginn          : HuginnConfig | None = field(init=False, default=None)  # built from the settings above when resolve is on


    def __post_init__(self):
        # consistency checks
        self.enforce_consistency()
        # ensure depth is set correctly
        self.configure_depth()

    @classmethod
    def settings_in(cls, cfg_path: str | pathlib.Path | None = None) -> dict:
        # what the config file sets. None: the default one, which doesn't have to exist
        return read_settings(cfg_path, PROTEUS_CONFIG)

    @classmethod # any setting in the JSON will override the default. arguments can override the JSON settings and defaults
    def from_json(cls, known_path: str| pathlib.Path, cfg_path: str | pathlib.Path | None = None, override: dict[str, str | int | bool] | None = None) -> "ProteusConfig":
        return cls.build(known_path=known_path, **cls.settings_in(cfg_path) | (override or {}))

    @classmethod
    def build(cls, known_path: str | pathlib.Path, **settings) -> "ProteusConfig":
        # the settings as one flat list, like the JSON file and the command line give them: Huginn's resolver settings
        # (resolver_rate, wildcard_probes, ...) go into huginn_settings, the rest are Proteus's own
        huginn_settings = dict(settings.pop("huginn_settings", {}))
        for name in RESOLVER_SETTINGS & set(settings):
            huginn_settings[name] = settings.pop(name)
        return cls(known_path=known_path, huginn_settings=huginn_settings, **settings)

    def configure_depth(self):
        if self.deep_hyphenate is None:
            self.deep_hyphenate = self.deep_all
        if self.deep_concat is None:
            self.deep_concat = self.deep_all
        if self.deep_add_numbers is None:
            self.deep_add_numbers = self.deep_all

    def enforce_consistency(self):
        # max common words can't be more than the max permutation words
        if self.max_common_words is not None and self.max_permutation_words is not None and self.max_common_words > self.max_permutation_words:
            raise ValueError(f"max_common_words ({self.max_common_words}) can't be more than max_permutation_words ({self.max_permutation_words})")
        
        # if a max permutation words is set, but no max common words, cap max common words at max permutation words
        if self.max_common_words is None and self.max_permutation_words is not None:
            self.max_common_words = self.max_permutation_words

        # ensure gen_domains_path is not a directory
        if self.gen_domains_path is not None:
            test_path = pathlib.Path(self.gen_domains_path)
            if test_path.is_dir():
                raise ValueError(f"gen_domains_path ({self.gen_domains_path!r}) is a directory, this output should be a file")

        # ensure numbers_floor is not above numbers_ceiling
        if self.numbers_floor > self.numbers_ceiling:
            raise ValueError(f"numbers_floor ({self.numbers_floor}) can't be larger than numbers_ceiling ({self.numbers_ceiling})")

        # ensure numbers_floor is not negative, as this leads to cases like `api--1`
        if self.numbers_floor < 0:
            raise ValueError(f"numbers_floor ({self.numbers_floor}) can't be smaller than 0")

        # ensure numbers_zero_padding_depth is never smaller than 1, as this is not a meaningful value
        if self.numbers_zero_padding_depth <= 0:
            raise ValueError(f"numbers_zero_padding_depth ({self.numbers_zero_padding_depth}) can't be smaller than 1. To turn padding off, set numbers_zero_padding to False")

        # scope checks
        if self.scope is not None:
            self.scope = clean_scope_entries("scope", self.scope)
        if self.scope_exclude is not None:
            self.scope_exclude = clean_scope_entries("scope_exclude", self.scope_exclude)
        if self.scope is not None and self.scope_exclude is not None:
            check_exclusions(self.scope, self.scope_exclude)

        if not isinstance(self.guess_last, list) or not all(isinstance(name, str) and is_valid_domain(name.lower()) for name in self.guess_last):
            raise ValueError(f"guess_last ({self.guess_last!r}) must be a list of names, like \"pages.example.com\" (without a star)")
        self.guess_last = [name.lower() for name in self.guess_last]

        check_output_settings(self)

        # Huginn's settings: known names always, so a typo is caught even when resolving is off
        unknown = set(self.huginn_settings) - RESOLVER_SETTINGS
        if unknown:
            set_here = sorted(unknown & SET_BY_CALLER)
            if set_here:
                raise ValueError(f"huginn_settings can't contain {set_here}: Proteus passes its own scope, scope_exclude, silent, output and verbose to Huginn and writes its own resolved_path")
            raise ValueError(f"huginn_settings contains unknown settings: {sorted(unknown)}")

        # resolving: the checks for Huginn's settings run when its config is built, so a bad value raises at startup
        self.huginn = None
        if self.resolve:
            if self.scope is None:
                raise ValueError("scope is required when resolve is enabled, so no DNS traffic goes outside the target. Set it with --scope DOMAIN, or turn resolving off with --no-resolve")

            if self.resolved_path is not None:
                test_path = pathlib.Path(self.resolved_path)
                if test_path.is_dir():
                    raise ValueError(f"resolved_path ({self.resolved_path!r}) is a directory, this output should be a file")

            self.huginn = HuginnConfig(scope=self.scope, scope_exclude=self.scope_exclude, silent=self.silent, output=self.output,
                                       verbose=self.verbose, **self.huginn_settings)
