# Running Kuebiko: `kuebiko WEB_JSON`. Reads what Muninn wrote down and kept, holds every site against the signatures, and writes
# and shows which software runs where. It sends nothing; `kuebiko update` (KuebikoUpdate) is a command of its own, which gets the
# lists of signatures.
from Kuebiko import KuebikoCLI, KuebikoUpdate
from Kuebiko.KuebikoClues import SiteClues, host_of, look_at_page, look_at_site
from Kuebiko.KuebikoConfig import KuebikoConfig
from Kuebiko.KuebikoIO import Pages, read_web, summary, write_result
from Kuebiko.KuebikoLists import Loaded, load
from Kuebiko.KuebikoMatching import Matcher, plain
from Kuebiko.KuebikoProducts import Catalogue
from Kuebiko.KuebikoResults import INTERRUPTED, Input, KuebikoResult, Product, Site, WebSite
from common import exit_codes
from common.console import format_duration
from common.display import EVENTS, PanelData, Section, make_display
from common.exit_codes import WrongInput, require_files, settings_or_exit, usage_error
from common.instructions import STOP, Instructions
from common.scope import in_scope
from common.stopping import StopSwitch
from collections import Counter
from datetime import datetime, timezone
import pathlib
import sys
import time

EXIT_CODES = {None: exit_codes.DONE, INTERRUPTED: exit_codes.STOPPED}
SHOWN = 40              # rows of each table in the report, without -v; technologies.json has everything


class Looking:
    """One run's work: every place where answers come from, one after the other. Also how far it is, for the display."""

    def __init__(self, sites: list[WebSite], pages: Pages, catalogue: Catalogue, on_event, warn, clock=time.monotonic):
        self.pages, self.catalogue, self.matcher, self.on_event, self.warn, self.clock = pages, catalogue, Matcher(catalogue.signatures), on_event, warn, clock
        self.places: dict[str, list[WebSite]] = {}
        for site in sites:
            self.places.setdefault(site.url, []).append(site)
        self.done_sites: list[Site] = []
        self.started = clock()

    def go(self, stop: StopSwitch, heartbeat) -> None:
        for url, answers in self.places.items():
            if stop.asked:
                return
            self.done_sites.append(self.look(url, answers))
            heartbeat()

    def look(self, url: str, answers: list[WebSite]) -> Site:
        # what a firewall answered counts only when that is all there is
        real = [answer for answer in answers if answer.firewall is None] or answers
        site = Site(host_of(url) or answers[0].name, url, real[0].status, sorted({answer.asked for answer in answers}), real[0].firewall)
        try:
            hits, notes = [], []
            for answer in real:
                clues = self._clues(answer)
                hits += self.matcher.on_site(clues) + (self.matcher.on_page(clues.page) if clues.page is not None else [])
                notes += clues.notes
            site.notes, site.products = list(dict.fromkeys(notes)), self.catalogue.products(hits)
        except AssertionError:
            raise                   # a test that tried to reach the network
        except Exception as error:      # something nobody thought of: this site has less in it, and the others go on
            self.warn(f"{plain(url)}: couldn't be looked at, a mistake in Kuebiko ({type(error).__name__}: {plain(str(error))})")
            site.notes.append(f"it couldn't be looked at ({type(error).__name__})")
        self.on_event(f"{plain(url)}: {in_words(site.products) or 'nothing recognised'}", 1 if site.products else 2)
        return site

    def _clues(self, answer: WebSite) -> SiteClues:
        body = self.pages.read(answer.page) if answer.page is not None and answer.firewall is None else None
        return look_at_site(answer, look_at_page(body, answer.url, dict(answer.headers).get("content-type", "")) if body is not None else None)

    # --- for the display ---

    @property
    def total(self) -> int:
        return len(self.places)

    @property
    def done(self) -> int:
        return len(self.done_sites)

    def elapsed(self) -> float:
        return self.clock() - self.started

    def line(self) -> str:
        return f"{self.done:,} of {self.total:,} sites looked at, {sum(bool(site.products) for site in self.done_sites):,} with something recognised"

    def panels(self) -> list[PanelData]:
        return [PanelData("most seen", [(name, f"{count:,}") for name, count in most_seen(self.done_sites)[:6]]),
                PanelData("signatures", [("products", f"{len(self.catalogue.about):,}"), ("signatures", f"{len(self.catalogue.signatures):,}")])]


def run(config: KuebikoConfig, input_path: str | pathlib.Path) -> KuebikoResult:
    display = make_display(config.output, config.verbose, config.silent)
    # Ctrl-C, kill, or the program that runs this: stop, and keep what was found
    stop = StopSwitch()
    restore_signals = stop.catch_signals()
    if config.output == EVENTS:
        Instructions({STOP: stop.ask}, problem=display.error)
    try:
        return _run(config, input_path, display, stop)
    finally:
        restore_signals()
        display.close()


def _run(config: KuebikoConfig, input_path, display, stop: StopSwitch) -> KuebikoResult:
    started = time.monotonic()
    read = read_web(input_path)
    sites = _in_scope(config, read, display)
    try:
        loaded = load(config.lists_path, config.own_list)
    except (OSError, ValueError) as error:          # our own list, or the public ones
        raise WrongInput(error) from None
    _say_what_is_off(config, read, loaded, display)

    pages = Pages(read.pages_path)
    try:
        looking = Looking(sites, pages, Catalogue(loaded.signatures, loaded.own, config.hidden_kinds, config.min_certainty), lambda text, level=1: display.event("site", text, level), display.error)
        if looking.matcher.refused:
            display.info(f"{len(looking.matcher.refused):,} patterns can't be used, like {plain(looking.matcher.refused[0])}")
        if looking.places:
            display.set_title(f"Kuebiko · {looking.total:,} sites · {len(loaded.signatures) + len(loaded.own.signatures):,} signatures")
            display.set_panels(looking.panels)
            display.start_phase("looking", looking, looking.line)
            try:
                looking.go(stop, display.heartbeat)
            finally:
                display.end_phase()
    finally:
        pages.close()

    unchecked = looking.total - looking.done
    result = KuebikoResult(read, looking.done_sites, loaded.used, loaded.identity, out_of_scope=len(read.sites) - len(sites), unchecked=unchecked, stop_reason=INTERRUPTED if unchecked else None)
    if unchecked:
        display.error(f"interrupted: stopped with {unchecked:,} sites not looked at; saving what was found")
    write_result(result, config.output_path)
    _report(display, result, time.monotonic() - started, config)
    return result


def _in_scope(config: KuebikoConfig, read: Input, display) -> list[WebSite]:
    # a site is judged by where its answer came from, which is what is reported
    if config.scope is None:
        return read.sites
    sites = [site for site in read.sites if in_scope(host_of(site.url) or site.name, config.scope, config.scope_exclude)]
    if len(sites) < len(read.sites):
        display.info(f"Skipped {len(read.sites) - len(sites):,} addresses outside the scope")
    return sites


def _say_what_is_off(config: KuebikoConfig, read: Input, loaded: Loaded, display) -> None:
    age = (datetime.now(timezone.utc) - loaded.fetched).days
    if age > config.max_age_days:
        display.error(f"the lists of signatures are {age:,} days old: `kuebiko update` gets the newest")
    if loaded.refused:
        display.info(f"{len(loaded.refused):,} entries of the lists couldn't be read, like {plain(loaded.refused[0])}")
    if not read.complete:
        display.info(f"The run behind {read.path} was stopped: sites it didn't ask aren't in it")
    if read.pages_path is None and any(site.page is not None for site in read.sites):
        display.error(f"the pages Muninn kept aren't next to {read.path}: only headers, cookies, titles and icons can be looked at")


# --- the report ---

def in_words(products: list[Product], hidden_too: bool = False) -> str:
    return ", ".join(" ".join((product.name, "/".join(product.versions))).strip() for product in products if product.shown or hidden_too)


def most_seen(sites: list[Site], hidden_too: bool = False) -> list[tuple[str, int]]:
    counts = Counter(product.name for site in sites for product in site.products if product.shown or hidden_too)
    return sorted(counts.items(), key=lambda one: (-one[1], one[0].lower()))


def versions_of(sites: list[Site], name: str) -> str:
    return ", ".join(sorted({version for site in sites for product in site.products if product.name == name for version in product.versions}))


def _report(display, result: KuebikoResult, elapsed: float, config: KuebikoConfig) -> None:
    everything, counts = config.verbose > 0, summary(result)
    headline = (f"{'done in' if result.complete else 'stopped after'} {format_duration(elapsed)}: {counts['sites']:,} sites, {counts['recognised']:,} with something recognised, "
                f"{counts['products']:,} different products, {counts['with_version']:,} with a version")
    software = [(name, versions_of(result.sites, name), f"{count:,}") for name, count in most_seen(result.sites, everything)]
    sites = [(site.url, in_words(site.products, everything) or "-", "; ".join(site.notes)) for site in sorted(result.sites, key=lambda site: (site.name, site.url))]
    lines, sections = [headline], []
    for title, header, rows in (("Software", ("product", "versions", "sites"), software), ("Sites", ("address", "software", ""), [tuple(plain(cell) for cell in row) for row in sites])):
        shown = rows if everything else rows[:SHOWN]
        if len(shown) < len(rows):
            shown = shown + [(f"and {len(rows) - len(shown):,} more (-v shows them all)", "", "")]
        lines += ["  ".join(cell for cell in row if cell) for row in shown]
        sections += [Section(title, shown, header=header)] if shown else []
    display.report(headline, lines, sections)
    if config.output_path is not None:
        display.info(f"Written to {config.output_path}")


def main() -> None:
    if sys.argv[1:2] == ["update"]:
        KuebikoUpdate.main(sys.argv[2:])
        return
    args = KuebikoCLI.parse_args()
    config = settings_or_exit("kuebiko", lambda: KuebikoCLI.build_config(args))
    require_files("kuebiko", args.input_path)
    try:
        result = run(config, args.input_path)
    except WrongInput as error:
        usage_error("kuebiko", error)
    sys.exit(EXIT_CODES[result.stop_reason])


if __name__ == "__main__":
    # `python -m Kuebiko.Kuebiko`; the usual ways in are `kuebiko` and `python -m Kuebiko` (__main__.py)
    main()
