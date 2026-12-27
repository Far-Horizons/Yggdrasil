from Bifrost.BifrostServices import SERVICES
from dataclasses import dataclass, field, fields
from common.display import check_output_settings
from common.domains import LABEL_CHAR_LIMIT
from common.networks import CLOUDFLARE_NETWORKS
from common.scope_settings import clean_scope_entries, check_exclusions
from common.settings import check_resolvers, read_settings
from collections import Counter
import dns.rdatatype
import ipaddress
import pathlib
import math
import urllib.parse

# The large DNS companies, by the domain their nameservers are in; one with "*" stands for all that start so. Put together by hand (2026-12-27)
DNS_COMPANIES = (
    "cloudflare.com", "cloudflare.net", "awsdns-*", "azure-dns.*", "googledomains.com", "google.com", "akam.net", "akamai.net", "akamaiedge.net", "nsone.net", "ultradns.*", "dnsimple.*",
    "dnsmadeeasy.com", "domaincontrol.com", "registrar-servers.com", "digitalocean.com", "linode.com", "hetzner.*", "ovh.net", "gandi.net", "name.com", "name-services.com", "worldnic.com",
    "dynect.net", "easydns.*", "he.net", "vercel-dns.com", "wixdns.net", "squarespacedns.com", "netlify.com", "transip.*", "cscdns.net", "cscdns.uk", "markmonitor.com", "hichina.com", "alidns.com", "dnspod.net",
)


HUGINN_CONFIG = pathlib.Path(__file__).parent / "huginn_config.json"
DEFAULT_LIST = pathlib.Path(__file__).parent.parent / "targets" / "resolvers.txt"     # where `huginn update` puts a list when resolvers_path isn't set
MIN_IN_FLIGHT = 20          # the fewest lookups in flight when it's worked out from the rate
MAX_IN_FLIGHT = 50_000      # and the most: a safety ceiling, so an extreme rate can't start millions of workers
@dataclass # defaults are determined here
class HuginnConfig:
    # Scope settings, as a program page writes them: "*.example.com" covers every name below example.com, "example.com" only
    # that one name (common.scope); exclusions are read the same way
    scope           : list[str] | None = None   # required: Huginn never sends a query outside the scope
    scope_exclude   : list[str] | None = None   # out of scope, even inside a scope entry

    # Output settings
    resolved_path   : str | pathlib.Path | None = pathlib.Path(__file__).parent / "outputs/resolved.json"  # where a run on its own writes its JSON. None means no file
    silent          : bool = False   # no progress, summary or other information on stderr; errors still show
    output          : str = "rich"   # "rich": a live dashboard in a terminal; "plain": lines of text (used anyway when stderr isn't a terminal)
    verbose         : int = 0        # with the rich style: 1 prints events (rate changes, liars, finds) above the dashboard, 2 also every dropped pool resolver

    # Resolver settings
    resolver_workers        : int | None = None  # the most lookups in flight at once. None: worked out from the rate (see lookups_in_flight)
    resolver_timeout        : float     = 2.0   # how long one sent query waits for its answer
    resolver_max_attempts   : int       = 3     # how often a record type is sent before giving up on it
    resolver_rate           : int       = 50    # lookups per second at the start, and the most it will speed up to
    resolver_min_rate       : int       = 1     # the least it will slow down to when lookups get no answer
    resolver_rtypes         : list[str] = field(default_factory=lambda: ["A", "AAAA"])
    wildcard_detection      : bool      = True
    wildcard_probes         : int       = 3
    wildcard_probe_length   : int       = 8
    skip_missing_parents    : bool      = True  # don't ask guesses below a guessed name that doesn't exist: nothing can exist there (HuginnBranches). Needs a second resolver to agree
    unreachable_parent_share: float     = 0.50  # failures below a parent that never answered its probes don't slow the run down, as long as at least this share of the parents did answer

    # Resolver pool: public DNS resolvers to spread the queries over (see HuginnResolverPool)
    resolvers_path          : str | pathlib.Path | None = None  # a file with one resolver IP per line. None: this machine's DNS servers, no pool
    resolvers_url           : str       = "https://public-dns.info/nameservers.txt"  # where `huginn update` gets that list (HuginnResolverList; Skuld's decision RL1: kept up to date, unlike Trickest's)
    per_resolver_rate       : int       = 10    # the most lookups per second any one resolver in the pool gets
    pool_exclude_networks   : list[str] = field(default_factory=lambda: list(CLOUDFLARE_NETWORKS))  # resolvers on the list inside these never enter the pool. Cloudflare's: on
    # canterbury.ac.nz, 93% of the pool resolvers caught lying (2,679 of 2,875) were in them
    pool_unconfirmed_claims : int       = 3     # claims that a name exists the trusted resolvers could never confirm, before a pool resolver is dropped
    # Trusted resolvers: only used with a resolver list. Wildcard probes go through them, and every positive from the pool
    # (and every known name the pool says is gone) is asked again through them; their answer is the one that counts.
    # Only unfiltered resolvers: a filtering one (like Quad9's 9.9.9.9) answers NXDOMAIN for names on its blocklists, which
    # would drop real names and blame honest pool resolvers for lying. Two addresses each of Cloudflare and Google. Not
    # Quad9: twice now (9.9.9.9, then the unfiltered 9.9.9.10 / 149.112.112.10) it blocked our whole address for about a
    # minute at a time during wildcard probing, and slowing down doesn't end such a block
    trusted_resolvers       : list[str] = field(default_factory=lambda: ["1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4"])
    trusted_rate            : int       = 50    # the most lookups per second any one trusted resolver gets
    # A target's own nameservers (HuginnZones, HuginnGroups): only with a resolver list, since the trusted resolvers say who they are. The
    # names of such a domain are asked there directly, slowly at first; whoever else asks those servers has to notice nothing
    ask_nameservers         : bool      = True  # False: everything through the resolvers
    nameserver_rate         : int       = 200   # the most questions per second to one group of nameservers (100 was measured on 8451.com, without a single loss)
    nameserver_start_rate   : int       = 25    # and how many at first. It goes up a step (pacer_speed_up_step) every pacer_window_seconds, as long as all goes well
    nameserver_loss_share   : float     = 0.05  # this share more than at the start unanswered, refused, cut short or slow: half the speed
    nameserver_slow_factor  : float     = 2.0   # an answer is slow when it takes this many times as long as usual at the start
    nameserver_slow_seconds : float     = 0.05  # ... and at least this many seconds longer: 4 ms instead of 2 says nothing
    nameserver_forget_seconds : float   = 300.0 # after slowing down, this long it stays below the speed that was too much
    nameserver_silent_in_a_row : int    = 20    # questions in a row that one nameserver leaves unanswered, before it is left alone,
    nameserver_silent_seconds  : float  = 30.0  # spread over at least this long: one that drops everything above its limit gets the time to answer again after slowing down
    dns_companies           : list[str] = field(default_factory=lambda: list(DNS_COMPANIES))   # with nameservers at one of these a domain goes through the resolvers: they may limit one address, and serve millions
    network_check           : bool      = True  # with a resolver list: refuse to run on a network where something answers in the resolvers' place (BifrostNetworkCheck)

    # Advanced tuning: how the run reacts and how it reports. The defaults come from real runs; change them with care
    pacer_window            : int       = 100   # lookups per rate decision (the run's pacer and each trusted resolver's)
    pacer_window_seconds    : float     = 10.0  # ... or seconds per decision, whichever comes first (with at least 20 lookups)
    pacer_slow_down_share   : float     = 0.20  # this share or more of a window unanswered: halve the rate
    pacer_speed_up_share    : float     = 0.05  # this share or less unanswered: raise the rate
    pacer_speed_up_step     : float     = 0.10  # raise it by this share of the maximum rate
    pacer_stall_share       : float     = 0.50  # this share or more unanswered while already at the minimum rate: the run stops
    pacer_low_rate_share    : float     = 0.10  # at or below this share of the maximum rate, any window under the slow-down share speeds up
    retry_cooldown          : float     = 2.0   # seconds a failed name (or probe parent) waits before its next try, doubled each time; and a dropped pool resolver before it may come back
    canary_in_flight        : int       = 200   # resolvers on the list checked with the canaries at the same time
    pool_timeouts_in_a_row  : int       = 3     # timeouts the trusted resolvers could answer, in a row, that drop a pool resolver. It comes back when fewer are in use than resolver_rate
    pool_low_share          : float     = 0.10  # warn when fewer than this share of the resolvers that passed are left
    trusted_min_rate        : int       = 1     # the slowest a trusted resolver's pacer goes, in lookups per second
    trusted_faults_in_a_row : int       = 5     # questions a trusted resolver failed and another one answered, in a row, that set it aside
    trusted_bench_seconds   : float     = 60.0  # how long a trusted resolver that was set aside waits for its next question; an answer brings it back
    resolver_list_stale_days: int       = 7     # a resolver list older than this many days gets a warning
    progress_interval       : float     = 5.0   # seconds between status lines

    def __post_init__(self):
        self.enforce_consistency()

    @classmethod
    def settings_in(cls, cfg_path: str | pathlib.Path | None = None) -> dict:
        # what the config file sets. None: the default one, which doesn't have to exist
        return read_settings(cfg_path, HUGINN_CONFIG)

    @classmethod # any setting in the JSON overrides the default; override (the command-line flags) overrides both
    def from_json(cls, cfg_path: str | pathlib.Path | None = None, override: dict | None = None) -> "HuginnConfig":
        return cls(**cls.settings_in(cfg_path) | (override or {}))

    def enforce_consistency(self):
        # scope checks: Huginn always resolves, so a scope is always required
        if self.scope is None:
            raise ValueError("scope is required, so no DNS traffic goes outside the target. Set it with --scope DOMAIN")
        self.scope = clean_scope_entries("scope", self.scope)
        if self.scope_exclude is not None:
            self.scope_exclude = clean_scope_entries("scope_exclude", self.scope_exclude)
            check_exclusions(self.scope, self.scope_exclude)

        if self.resolved_path is not None:
            test_path = pathlib.Path(self.resolved_path)
            if test_path.is_dir():
                raise ValueError(f"resolved_path ({self.resolved_path!r}) is a directory, this output should be a file")

        check_output_settings(self)

        if self.resolver_workers is not None and self.resolver_workers < 1:
            raise ValueError(f"resolver_workers ({self.resolver_workers}) needs to be at least 1, or None to work it out from the rate")

        if self.resolver_timeout <= 0:
            raise ValueError(f"resolver_timeout ({self.resolver_timeout}) needs to be larger than 0, as 0 would instantaneously time out any attempt to resolve a domain")

        if self.resolver_max_attempts < 1:
            raise ValueError(f"resolver_max_attempts ({self.resolver_max_attempts}) needs to be at least 1")

        if self.resolver_rate < 1:
            raise ValueError(f"resolver_rate ({self.resolver_rate}) needs to be at least 1 lookup per second")

        if self.resolver_min_rate < 1:
            raise ValueError(f"resolver_min_rate ({self.resolver_min_rate}) needs to be at least 1 lookup per second")

        if self.resolver_min_rate > self.resolver_rate:
            raise ValueError(f"resolver_min_rate ({self.resolver_min_rate}) can't be larger than resolver_rate ({self.resolver_rate}), the rate it starts at and never goes above")

        if not self.resolver_rtypes:
            raise ValueError(f"resolver_rtypes ({self.resolver_rtypes}) needs to contain at least 1 record type")

        rejected_rtypes = []
        rtype_counter = Counter()
        if not isinstance(self.resolver_rtypes, list):
            raise ValueError(f"resolver_rtypes ({self.resolver_rtypes}) must be a list")
        for rtype in self.resolver_rtypes:
            try:
                rtype_counter[dns.rdatatype.from_text(rtype)] += 1
            except dns.rdatatype.UnknownRdatatype:
                rejected_rtypes.append(rtype)
        if rejected_rtypes:
            raise ValueError(f"resolver_rtypes ({self.resolver_rtypes}) contains the following unknown record types: {rejected_rtypes}")
        if dns.rdatatype.RdataType.A not in rtype_counter and dns.rdatatype.RdataType.AAAA not in rtype_counter:
            raise ValueError(f"resolver_rtypes ({self.resolver_rtypes}) must contain at least A or AAAA records")
        duplicated_rtypes = [rtype for rtype, count in rtype_counter.items() if count > 1]
        if duplicated_rtypes:
            raise ValueError(f"resolver_rtypes ({self.resolver_rtypes}) contains the following record types multiple times: {duplicated_rtypes}")

        if self.resolvers_path is not None and not pathlib.Path(self.resolvers_path).is_file():
            raise ValueError(f"resolvers_path ({self.resolvers_path!r}) is not a file; it should list one resolver IP address per line")

        check_resolvers_url(self.resolvers_url)

        if self.per_resolver_rate < 1:
            raise ValueError(f"per_resolver_rate ({self.per_resolver_rate}) needs to be at least 1 lookup per second")

        if not isinstance(self.pool_exclude_networks, list):
            raise ValueError(f"pool_exclude_networks ({self.pool_exclude_networks!r}) must be a list of networks like \"162.158.0.0/15\" (empty: none)")
        not_networks = []
        for network in self.pool_exclude_networks:
            try:
                ipaddress.ip_network(network)
            except (ValueError, TypeError):
                not_networks.append(network)
        if not_networks:
            raise ValueError(f"pool_exclude_networks contains entries that aren't a network like \"162.158.0.0/15\": {not_networks}")

        if self.pool_unconfirmed_claims < 1:
            raise ValueError(f"pool_unconfirmed_claims ({self.pool_unconfirmed_claims}) needs to be at least 1")

        check_resolvers("trusted_resolvers", self.trusted_resolvers)

        if self.trusted_rate < 1:
            raise ValueError(f"trusted_rate ({self.trusted_rate}) needs to be at least 1 lookup per second")

        self.check_nameservers()
        self.check_tuning()

        if self.wildcard_detection:
            if self.wildcard_probes < 1:
                raise ValueError(f"wildcard_probes ({self.wildcard_probes}) needs to be at least 1 when wildcard detection is enabled. To turn off the wildcard detection, set wildcard_detection to False")

            if self.wildcard_probe_length < 1 or self.wildcard_probe_length > LABEL_CHAR_LIMIT:
                raise ValueError(f"wildcard_probe_length ({self.wildcard_probe_length}) needs to be between 1 and {LABEL_CHAR_LIMIT}")


    def check_nameservers(self) -> None:
        # asking a target's own nameservers
        if not isinstance(self.ask_nameservers, bool):
            raise ValueError(f"ask_nameservers ({self.ask_nameservers!r}) needs to be true or false")
        if self.nameserver_rate < 1:
            raise ValueError(f"nameserver_rate ({self.nameserver_rate}) needs to be at least 1 question per second")
        if self.nameserver_start_rate < 1:
            raise ValueError(f"nameserver_start_rate ({self.nameserver_start_rate}) needs to be at least 1 question per second")
        if not 0 < self.nameserver_loss_share <= 1:
            raise ValueError(f"nameserver_loss_share ({self.nameserver_loss_share}) is a share: it needs to be larger than 0, and at most 1")
        if self.nameserver_slow_factor <= 1:
            raise ValueError(f"nameserver_slow_factor ({self.nameserver_slow_factor}) needs to be larger than 1, or every answer would be slow")
        for name in ("nameserver_slow_seconds", "nameserver_silent_seconds", "nameserver_forget_seconds"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} ({getattr(self, name)}) can't be negative")
        if self.nameserver_silent_in_a_row < 1:
            raise ValueError(f"nameserver_silent_in_a_row ({self.nameserver_silent_in_a_row}) needs to be at least 1")
        if not isinstance(self.dns_companies, list) or not all(isinstance(each, str) and each.strip("*-. ") for each in self.dns_companies):
            raise ValueError(f"dns_companies ({self.dns_companies!r}) must be a list of domains like \"cloudflare.com\" or \"awsdns-*\" (empty: none)")

    def check_tuning(self) -> None:
        # the advanced tuning settings
        if self.pacer_window < 1:
            raise ValueError(f"pacer_window ({self.pacer_window}) needs to be at least 1 lookup")
        if self.pacer_window_seconds <= 0:
            raise ValueError(f"pacer_window_seconds ({self.pacer_window_seconds}) needs to be larger than 0 seconds")
        for name in ("pacer_slow_down_share", "pacer_speed_up_share", "pacer_speed_up_step", "pacer_stall_share", "pacer_low_rate_share", "pool_low_share", "unreachable_parent_share"):
            value = getattr(self, name)
            if not 0 <= value <= 1:
                raise ValueError(f"{name} ({value}) is a share: it needs to be between 0 and 1")
        if self.pacer_speed_up_step == 0:
            raise ValueError("pacer_speed_up_step (0) needs to be larger than 0, or the rate could never recover after slowing down")
        if not self.pacer_speed_up_share < self.pacer_slow_down_share <= self.pacer_stall_share:
            raise ValueError(f"the pacer shares need pacer_speed_up_share ({self.pacer_speed_up_share}) < pacer_slow_down_share "
                             f"({self.pacer_slow_down_share}) <= pacer_stall_share ({self.pacer_stall_share}): speeding up must take "
                             f"fewer failures than slowing down, and a stall at least as many")
        if self.retry_cooldown < 0:
            raise ValueError(f"retry_cooldown ({self.retry_cooldown}) can't be negative")
        if self.canary_in_flight < 1:
            raise ValueError(f"canary_in_flight ({self.canary_in_flight}) needs to be at least 1")
        if self.pool_timeouts_in_a_row < 1:
            raise ValueError(f"pool_timeouts_in_a_row ({self.pool_timeouts_in_a_row}) needs to be at least 1")
        if not 1 <= self.trusted_min_rate <= self.trusted_rate:
            raise ValueError(f"trusted_min_rate ({self.trusted_min_rate}) needs to be between 1 and trusted_rate ({self.trusted_rate}) lookups per second")
        if self.trusted_faults_in_a_row < 1:
            raise ValueError(f"trusted_faults_in_a_row ({self.trusted_faults_in_a_row}) needs to be at least 1")
        if self.trusted_bench_seconds <= 0:
            raise ValueError(f"trusted_bench_seconds ({self.trusted_bench_seconds}) needs to be larger than 0 seconds")
        if self.resolver_list_stale_days < 0:
            raise ValueError(f"resolver_list_stale_days ({self.resolver_list_stale_days}) can't be negative")
        if self.progress_interval <= 0:
            raise ValueError(f"progress_interval ({self.progress_interval}) needs to be larger than 0 seconds")

    def pacer_settings(self) -> dict:
        # the pacer thresholds as the Pacer takes them, for the run's pacer and each trusted resolver's
        return {"window_size": self.pacer_window, "window_seconds": self.pacer_window_seconds, "slow_down_share": self.pacer_slow_down_share, "speed_up_share": self.pacer_speed_up_share,
                "speed_up_step": self.pacer_speed_up_step, "stall_share": self.pacer_stall_share, "low_rate_share": self.pacer_low_rate_share,
                "settle_seconds": self.resolver_timeout}      # a timeout shows up that much later than an answer

    def lookups_in_flight(self, rate: int | None = None) -> int:
        # How many lookups may wait for an answer at once. The rate says how many start per second, and in the worst case
        # each one waits the full timeout, so rate x timeout keeps the rate reachable even when everything is slow.
        # At least 20, as before, and at most MAX_IN_FLIGHT. resolver_workers, when set, is used as it is.
        if self.resolver_workers is not None:
            return self.resolver_workers
        return min(MAX_IN_FLIGHT, max(MIN_IN_FLIGHT, math.ceil((rate if rate is not None else self.resolver_rate) * self.resolver_timeout)))


def check_resolvers_url(url) -> None:
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError(f"resolvers_url ({url!r}) needs to start with https://, so nobody on the way can change the list")
    if urllib.parse.urlsplit(url).hostname not in SERVICES:
        raise ValueError(f"resolvers_url ({url!r}): Yggdrasil only downloads from the services it lists, and this isn't one of them ({', '.join(SERVICES)}). "
                         f"A new one is a line in Bifrost/BifrostServices.py")


# The settings a module that calls Huginn (Proteus) passes through as they are. The other ones (scope, scope_exclude, silent,
# output, verbose, resolved_path) the caller has its own versions of: it hands over its scope and how to show the run, and
# writes its own JSON.
SET_BY_CALLER = {"scope", "scope_exclude", "silent", "output", "verbose", "resolved_path", "resolvers_url"}      # the last: only for `huginn update`
RESOLVER_SETTINGS = {setting.name for setting in fields(HuginnConfig)} - SET_BY_CALLER
