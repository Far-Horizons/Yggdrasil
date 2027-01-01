# Running Eidolon: `eidolon WEB_JSON --scope DOMAIN ...`. Reads where Muninn got an answer, opens what is new, changed or wasn't looked at for a while in a
# real browser (Viracocha), whose files Gna gets, and keeps a picture of each. It judges nothing: what is worth a look is for me, and
# what changed for Argus. `eidolon update` (EidolonUpdate) gets the model that compares pictures.
from Bifrost.BifrostGate import DNS, HTTP, Gate
from Bifrost.BifrostHTTP import HttpClient
from Bifrost.BifrostNetworkCheck import NetworkUnusable, require_network
from Eidolon import EidolonCLI, EidolonReport, EidolonUpdate
from Eidolon.EidolonConfig import EidolonConfig
from Eidolon.EidolonDue import carried, sort_out
from Eidolon.EidolonIO import Previous, read_places, read_previous, write_result
from Eidolon.EidolonLooks import Looks
from Eidolon.EidolonModel import Fingerprints, NoModel
from Eidolon.EidolonPictures import Pictures, pictures_path
from Eidolon.EidolonResults import INTERRUPTED, STALLED, EidolonResult, Input, Look, Place
from Eidolon.EidolonSheet import sheet_path, write_sheet
from Eidolon.EidolonVisits import Visits, own_agent, servers_of
from Fulla.FullaIndex import Unusable
from Gna.Gna import Gna
from Viracocha.ViracochaBox import NoBrowser
from Viracocha.ViracochaBrowser import Browser
from Viracocha.ViracochaFiles import Files
from common import exit_codes
from common.display import EVENTS, make_display, messages
from common.exit_codes import WrongInput, require_files, settings_or_exit, usage_error
from common.instructions import STOP, Instructions
from common.path_scope import PathScope, in_path_scope, name_and_path, path_excluded_by
from common.scope import in_scope
from common.scope_hints import half_closed, short_scope
from common.stopping import StopSwitch
import dataclasses
import pathlib
import sys
import time

# what the target is asked through instead of the network, and the browser: None is the real one. Only tests set them
HTTP_STAND_IN = None
BROWSER_STAND_IN = None
FILES_PER_PAGE = 8          # that are asked for at the same time; per server it is per_address
EXIT_CODES = {None: exit_codes.DONE, STALLED: exit_codes.STALLED, INTERRUPTED: exit_codes.STOPPED}


class Run:
    """One run's work on every place that is due. Also how far it is, for the display."""

    def __init__(self, gna: Gna, config: EidolonConfig, due: list[Place], known: list[Look], looks: Looks, on_event, clock=time.monotonic):
        self.gna, self.client, self.config, self.due, self.known, self.looks, self.on_event, self.clock = gna, gna.client, config, due, known, looks, on_event, clock
        self.visited: list[Look] = []
        self.browsers = 0
        self.visits: Visits | None = None
        self.started = clock()

    async def go(self) -> None:
        await self.looks.compare_again(self.known)
        if not self.due:
            return
        servers = servers_of(self.due, self.config, knowledge=self.client.gate.knowledge)
        browser = (BROWSER_STAND_IN or Browser)(self.config.browser_config(), self.config.as_browser, own_agent(self.config))
        async with self.client, browser:
            files = Files(self.gna, servers, self.config.max_parts, self.config.max_part, self.config.outside_parts, self.config.file_copy_minutes * 60)
            self.visits = Visits(browser, files, servers, self.config, self._on_look, self.on_event)
            try:
                await self.visits.go(self.due)
            finally:
                self.browsers = browser.started
                await self.gna.stop()

    async def _on_look(self, look: Look, picture: bytes | None) -> None:
        look.looked_at = look.looked_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self.visited.append(await self.looks.take(look, picture))

    @property
    def stalled(self) -> bool:
        return self.visits is not None and self.visits.stalled

    def without_the_silent_end(self) -> None:
        # the target stopped answering: the places that were silent since its last answer weren't really looked at
        silent = self.visits.silent
        while silent and self.visited and self.visited[-1].status is None:
            self.visited.pop()
            silent -= 1

    # --- for the display ---

    @property
    def total(self) -> int:
        return len(self.due)

    @property
    def done(self) -> int:
        return len(self.visited) + (len(self.visits.skipped) if self.visits is not None else 0)

    def elapsed(self) -> float:
        return self.clock() - self.started


def run(config: EidolonConfig, input_path: str | pathlib.Path, rules=None, previous_path: str | pathlib.Path | None = None) -> EidolonResult:
    # rules: what the target allows (EidolonCLI.build_rules); without them, the scope in the config is what counts
    display = make_display(config.output, config.verbose, config.silent)
    gate = Gate.for_run("Eidolon", config, config.output_path, rules, warn=display.error)
    # Ctrl-C, kill, or the program that runs this: stop, and keep what was found
    stop = StopSwitch()
    restore_signals = stop.catch_signals()
    if config.output == EVENTS:
        Instructions({STOP: stop.ask}, problem=display.error)
    try:
        return _run(config, input_path, previous_path, display, stop, gate)
    finally:
        restore_signals()
        gate.close()
        display.close()


def _in_scope(config: EidolonConfig, paths: tuple[PathScope, ...], read: Input, display) -> list[Place]:
    # nothing outside the scope is ever opened, whatever the file says
    places = [begun for place in read.places if in_scope(place.name, config.scope, config.scope_exclude) and (begun := begun_in_scope(place, config, paths)) is not None]
    if len(places) < len(read.places):
        display.info(f"Skipped {len(read.places) - len(places):,} places outside the scope")
    for hint in half_closed(config.scope, config.scope_exclude):
        display.info(hint)
    return places


def begun_in_scope(place: Place, config: EidolonConfig, paths: tuple[PathScope, ...]) -> Place | None:
    """The place, with where to open it. A part of a website that is in scope can send its visitors on to a page that isn't: that one is
    only seen on a visit that begins in scope (decision PA4 in commonPathScope). None: there is no such beginning."""
    def may_begin(url: str) -> bool:
        name, path = name_and_path(url)
        return in_scope(name, config.scope, config.scope_exclude) and in_path_scope(paths, name, path)
    if may_begin(place.url):
        return place
    if path_excluded_by(paths, *name_and_path(place.url)) is not None:
        return None
    start = next((url for url in place.reached_from if may_begin(url)), None)
    return dataclasses.replace(place, opened_at=start) if start is not None else None


def _fingerprints(config: EidolonConfig, display) -> Fingerprints | None:
    try:
        return Fingerprints.load(config.model_path, config.look_threads)
    except NoModel as problem:
        display.error(f"pictures can't be compared: {problem}")
        return None


def _run(config: EidolonConfig, input_path, previous_path, display, stop: StopSwitch, gate: Gate) -> EidolonResult:
    started = time.monotonic()
    read, previous = read_places(input_path), read_previous(previous_path)
    if not read.complete:
        display.info(f"The run behind {input_path} was stopped: websites it didn't ask aren't in it")
    places = _in_scope(config, gate.rules.paths, read, display)

    pictures = Pictures(pictures_path(config.output_path), previous.pictures, config.quality, config.same_picture)
    due, known = sort_out(places, previous, pictures, config.refresh_days)
    looks = Looks(pictures, _fingerprints(config, display) if places else None, previous.looks, previous.model)
    client = HttpClient(gate, config.http_timeout, config.pages_at_once * FILES_PER_PAGE, config.http_rate, config.resolvers, config.dns_timeout, HTTP_STAND_IN, config.as_browser, config.outside_rate)
    try:
        gna = Gna.for_run("Eidolon", client, gate, config.output_path, config.copies_path, display.error)
    except Unusable as error:
        raise WrongInput(error) from None
    work = Run(gna, config, due, known, looks, lambda text, level=1, kind="site": display.event(kind, text, level))
    display.set_title(f"Eidolon · {short_scope(config.scope)} · {len(due):,} websites to visit, {len(known):,} where nothing changed")
    visited = False
    try:
        if due:
            display.set_panels(lambda: EidolonReport.panels(work))
            if config.network_check:
                stop.run(require_network({DNS, HTTP}, config.resolvers, display, gate))
            display.start_phase("visiting", work, lambda: EidolonReport.line(work))
        work.started = time.monotonic()
        try:
            stop.run(work.go(), heartbeat=display.heartbeat)
        finally:
            if due:
                display.end_phase()
        result = _result(config, read, places, previous, work, stop, display)
        result.copies_file = gna.used.file
        visited = True
    finally:
        gna.close(keep_list=visited)
    write_result(result, config.output_path)
    sheet = sheet_path(config.output_path)
    write_sheet(result, sheet, f"{short_scope(config.scope)}, as it looks", (config.width, config.height))
    pictures.tidy()
    EidolonReport.report(display, result, work, time.monotonic() - started, config, sheet)
    return result


def _result(config: EidolonConfig, read: Input, places: list[Place], previous: Previous, work: Run, stop: StopSwitch, display) -> EidolonResult:
    if work.stalled:
        work.without_the_silent_end()
    visited = {look.url for look in work.visited}
    left = [place for place in work.due if place.url not in visited]
    stop_reason = STALLED if work.stalled else INTERRUPTED if stop.asked and left else None
    if stop_reason == STALLED:
        display.error(f"stalled: {work.visits.silent:,} websites in a row gave no answer, while every one of them answered Muninn; {len(left):,} left, saving what was found")
    elif stop_reason == INTERRUPTED:
        display.error(f"interrupted: stopped with {len(left):,} websites not visited; saving what was found")
    elif left:
        display.error(f"{len(left):,} not visited: their server kept answering \"too many requests\"")
    # what was known about those goes along, so the next run has it
    why = "the run ended before it was visited" if stop_reason is not None else "its server kept answering \"too many requests\""
    still = [carried(place, before, why) for place in left if (before := previous.looks.get(place.url)) is not None and before.picture is not None and work.looks.pictures.carry(before.picture)]
    if work.looks.before_by != work.looks.model:
        for look in still:
            look.fingerprint = None         # another model's
    folder = pictures_path(config.output_path)
    found = [*work.known, *work.visited, *still]
    return EidolonResult(read, found, folder.name if folder is not None and any(look.picture is not None for look in found) else None, work.looks.model, config.same_look,
                         out_of_scope=len(read.places) - len(places), unchecked=len(left), stop_reason=stop_reason)


def main() -> None:
    if sys.argv[1:2] == ["update"]:
        EidolonUpdate.main(sys.argv[2:])
        return
    args = EidolonCLI.parse_args()
    config = settings_or_exit("eidolon", lambda: EidolonCLI.build_config(args))
    rules = settings_or_exit("eidolon", lambda: EidolonCLI.build_rules(args, config))
    require_files("eidolon", args.input_path, *([args.previous_path] if args.previous_path is not None else []))
    try:
        result = run(config, args.input_path, rules, args.previous_path)
    except (WrongInput, NoBrowser) as error:        # without a browser there is nothing to do, and trying again won't help
        usage_error("eidolon", error)
    except NetworkUnusable as error:
        messages(config).error(f"eidolon: error: {error}")
        sys.exit(exit_codes.NETWORK)
    sys.exit(EXIT_CODES[result.stop_reason])


if __name__ == "__main__":
    # `python -m Eidolon.Eidolon`; the usual ways in are `eidolon` and `python -m Eidolon` (__main__.py)
    main()
