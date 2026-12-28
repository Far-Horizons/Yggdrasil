# Running Kuebiko: `kuebiko WEB_JSON`. Reads what Muninn wrote down and kept, holds every site against the signatures, and writes
# and shows which software runs where. It sends nothing; `kuebiko update` (KuebikoUpdate) is a command of its own, which gets the
# lists of signatures.
from Kuebiko import KuebikoCLI, KuebikoReport, KuebikoUpdate
from Kuebiko.KuebikoClues import SiteClues, host_of, look_at_page, look_at_site
from Kuebiko.KuebikoConfig import KuebikoConfig
from Fulla.FullaPlace import folder_for
from Kuebiko.KuebikoIO import read_web, write_result
from Kuebiko.KuebikoLists import Loaded, load
from Kuebiko.KuebikoMatching import Matcher
from Kuebiko.KuebikoPages import NoPages, open_pages
from Kuebiko.KuebikoProducts import Catalogue
from Kuebiko.KuebikoResults import INTERRUPTED, Input, KuebikoResult, Site, WebSite
from common import exit_codes
from common.display import EVENTS, make_display
from common.exit_codes import WrongInput, require_files, settings_or_exit, usage_error
from common.instructions import STOP, Instructions
from common.path_scope import PathScope, in_path_scope, name_and_path, path_excluded_by
from common.scope import in_scope
from common.stopping import StopSwitch
from common.text import plain
from datetime import datetime, timezone
import pathlib
import sys
import time

EXIT_CODES = {None: exit_codes.DONE, INTERRUPTED: exit_codes.STOPPED}


class Looking:
    """One run's work: every place where answers come from, one after the other. Also how far it is, for the display."""

    def __init__(self, sites: list[WebSite], pages: NoPages, catalogue: Catalogue, on_event, warn, clock=time.monotonic):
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
        self.on_event(f"{plain(url)}: {KuebikoReport.in_words(site.products) or 'nothing recognised'}", 1 if site.products else 2)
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


def run(config: KuebikoConfig, input_path: str | pathlib.Path, paths: tuple[PathScope, ...] | None = None, target_folder: pathlib.Path | None = None) -> KuebikoResult:
    # paths: which parts of websites are in scope, the target's rules included (KuebikoCLI.build_paths); without them, the config's own.
    # target_folder: the target's, which has the pages (KuebikoCLI.target_folder)
    paths = paths if paths is not None else (PathScope(tuple(config.path_scope or ()), tuple(config.path_exclude or ())),)
    display = make_display(config.output, config.verbose, config.silent)
    # Ctrl-C, kill, or the program that runs this: stop, and keep what was found
    stop = StopSwitch()
    restore_signals = stop.catch_signals()
    if config.output == EVENTS:
        Instructions({STOP: stop.ask}, problem=display.error)
    try:
        return _run(config, paths, input_path, target_folder, display, stop)
    finally:
        restore_signals()
        display.close()


def _run(config: KuebikoConfig, paths: tuple[PathScope, ...], input_path, target_folder, display, stop: StopSwitch) -> KuebikoResult:
    started = time.monotonic()
    read = read_web(input_path)
    sites = _in_scope(config, paths, read, display)
    try:
        loaded = load(config.lists_path, config.own_list)
    except (OSError, ValueError) as error:          # our own list, or the public ones
        raise WrongInput(error) from None
    pages = open_pages(read, folder_for(config.copies_path, target_folder, input_path))
    _say_what_is_off(config, read, loaded, pages, display)

    try:
        looking = Looking(sites, pages, Catalogue(loaded.signatures, loaded.own, config.hidden_kinds, config.min_certainty), lambda text, level=1: display.event("site", text, level), display.error)
        if looking.matcher.refused:
            display.info(f"{len(looking.matcher.refused):,} patterns can't be used, like {plain(looking.matcher.refused[0])}")
        if looking.places:
            display.set_title(f"Kuebiko · {looking.total:,} sites · {len(loaded.signatures) + len(loaded.own.signatures):,} signatures")
            display.set_panels(lambda: KuebikoReport.panels(looking))
            display.start_phase("looking", looking, lambda: KuebikoReport.line(looking))
            try:
                looking.go(stop, display.heartbeat)
            finally:
                display.end_phase()
    finally:
        pages.close()

    unchecked = looking.total - looking.done
    result = KuebikoResult(read, looking.done_sites, loaded.used, loaded.identity, out_of_scope=len(read.sites) - len(sites), unchecked=unchecked, stop_reason=INTERRUPTED if unchecked else None,
                           pages=pages.any)
    if unchecked:
        display.error(f"interrupted: stopped with {unchecked:,} sites not looked at; saving what was found")
    write_result(result, config.output_path)
    KuebikoReport.report(display, result, time.monotonic() - started, config)
    return result


def _in_scope(config: KuebikoConfig, paths: tuple[PathScope, ...], read: Input, display) -> list[WebSite]:
    # a site is judged by the name where its answer came from, which is what is reported. Which part of it: by the address that was asked. Where
    # that sent us on to belongs to the visit (decision PA4 in commonPathScope), unless it is excluded
    if config.scope is None:
        return read.sites
    sites = [site for site in read.sites if in_scope(host_of(site.url) or site.name, config.scope, config.scope_exclude)
             and in_path_scope(paths, *name_and_path(site.asked)) and path_excluded_by(paths, *name_and_path(site.url)) is None]
    if len(sites) < len(read.sites):
        display.info(f"Skipped {len(read.sites) - len(sites):,} addresses outside the scope")
    return sites


def _say_what_is_off(config: KuebikoConfig, read: Input, loaded: Loaded, pages: NoPages, display) -> None:
    age = (datetime.now(timezone.utc) - loaded.fetched).days
    if age > config.max_age_days:
        display.error(f"the lists of signatures are {age:,} days old: `kuebiko update` gets the newest")
    if loaded.refused:
        display.info(f"{len(loaded.refused):,} entries of the lists couldn't be read, like {plain(loaded.refused[0])}")
    if not read.complete:
        display.info(f"The run behind {read.path} was stopped: sites it didn't ask aren't in it")
    if pages.problem is not None:
        display.error(f"{pages.problem}: only headers, cookies, titles and icons can be looked at")


def main() -> None:
    if sys.argv[1:2] == ["update"]:
        KuebikoUpdate.main(sys.argv[2:])
        return
    args = KuebikoCLI.parse_args()
    config = settings_or_exit("kuebiko", lambda: KuebikoCLI.build_config(args))
    paths = settings_or_exit("kuebiko", lambda: KuebikoCLI.build_paths(args, config))
    target_folder = settings_or_exit("kuebiko", lambda: KuebikoCLI.target_folder(args))
    require_files("kuebiko", args.input_path)
    try:
        result = run(config, args.input_path, paths, target_folder)
    except WrongInput as error:
        usage_error("kuebiko", error)
    sys.exit(EXIT_CODES[result.stop_reason])


if __name__ == "__main__":
    # `python -m Kuebiko.Kuebiko`; the usual ways in are `kuebiko` and `python -m Kuebiko` (__main__.py)
    main()
