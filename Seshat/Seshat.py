# Running Seshat: `seshat --target NAME`. Reads every kept copy that wasn't read before (SeshatTexts), each text in a box (SeshatBox), makes the
# addresses in it whole (SeshatAddresses), and writes down what is mentioned. It sends nothing. `seshat mark` says afterwards which copies were read,
# so that the next run leaves them out: Skuld does that once the result is in the store (decision RD10).
from Fulla.FullaCollection import Collection
from Fulla.FullaCopy import NOT_SENT
from Fulla.FullaIndex import TROUBLE, Unusable
from Fulla.FullaPlace import folder_for
from Seshat import SeshatCLI, SeshatReport
from Seshat.SeshatAddresses import Scope, placed
from Seshat.SeshatBox import Box
from Seshat.SeshatConfig import SeshatConfig
from Seshat.SeshatHeaders import read_headers
from Seshat.SeshatIO import READER_VERSION, read_marks, write_result
from Seshat.SeshatReader import Text
from Seshat.SeshatResults import INTERRUPTED, Read, Reading, SeshatResult
from Seshat.SeshatTexts import READER, Source, sources
from common import exit_codes
from common.display import EVENTS, make_display
from common.domains import registrable_domain
from common.exit_codes import WrongInput, require_files, settings_or_exit, usage_error
from common.instructions import STOP, Instructions
from common.path_scope import PathScope, name_and_path
from common.scope import entry_domain
from common.scope_hints import short_scope
from common.stopping import CHECK_EVERY, StopSwitch
from common.text import plain
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
import pathlib
import sys
import time

EXIT_CODES = {None: exit_codes.DONE, INTERRUPTED: exit_codes.STOPPED}


class Run:
    """One run's work: every text that has to be read, a few at the same time. Also how far it is, for the display."""

    def __init__(self, waiting: list[Source], copies: Collection, scope: Scope, config: SeshatConfig, on_event, warn, make_box=Box, clock=time.monotonic):
        self.waiting, self.copies, self.scope, self.config, self.on_event, self.warn, self.make_box, self.clock = deque(waiting), copies, scope, config, on_event, warn, make_box, clock
        self.total, self.at_once = len(waiting), min(config.at_once, len(waiting))
        self.readings: list[Reading] = []
        self.read: list[Read] = []
        self.found_as: Counter[str] = Counter()
        self.mentions = self.not_whole = 0
        self.started = clock()

    def go(self, stop: StopSwitch, heartbeat) -> None:
        if not self.waiting:
            return
        with ThreadPoolExecutor(self.at_once) as threads:       # they only wait: the reading is done in the processes
            working = {threads.submit(self._one_after_another, stop) for _ in range(self.at_once)}
            try:
                while working:
                    done, working = wait(working, timeout=CHECK_EVERY)
                    heartbeat()
                    for one in done:
                        one.result()        # a mistake of our own ends the run
            except BaseException:
                self.waiting.clear()        # the others don't go on without us
                raise

    def _one_after_another(self, stop: StopSwitch) -> None:
        with self.make_box(self.config.text_time, self.config.text_memory) as box:
            while not stop.asked:
                try:
                    source = self.waiting.popleft()
                except IndexError:
                    return
                self._done(source, self.look(source, box))

    def look(self, source: Source, box: Box) -> Reading:
        last, domains = source.last, self._domains(source)
        unsent = last.method if source.kind == NOT_SENT else None
        reading = Reading(source.url, source.kind, source.body, (last.headers if unsent is None else last.sent).get("content-type", ""), last.status, self.scope.has_name(name_and_path(source.url)[0]), source.pages,
                          day_and_time(source.copies[0].fetched_at), day_and_time(last.fetched_at), last.cut)
        found = []
        try:
            for copy in source.copies:
                found += read_headers(copy.headers, copy.cookies, copy.redirect, copy.url, domains)
            if source.body is not None or unsent is not None:       # a request without data says where to, too
                body = self.copies.read(source.body) if source.body is not None else b""
                if body is None:
                    reading.notes.append("the text isn't there any more, or it is damaged: only its headers were read")
                else:
                    more, reading.notes = box.read(Text(source.url, body, reading.content_type, last.encoding, unsent), domains)
                    found += more
            reading.mentions = placed(found, source.url, source.pages, self.scope)
        except AssertionError:
            raise                   # a test that tried to reach the network
        except Exception as error:      # something nobody thought of: this text has less in it, and the others go on
            self.warn(f"{plain(source.url)}: couldn't be read, a mistake in Seshat ({type(error).__name__}: {plain(str(error))})")
            reading.notes.append(f"it couldn't be read ({type(error).__name__})")
        return reading

    def _domains(self, source: Source) -> tuple[str, ...]:
        # below which a name by itself counts. Without a scope: the site's own domain
        if self.scope.scope is not None:
            return tuple(dict.fromkeys(entry_domain(entry) for entry in self.scope.scope))
        return tuple(filter(None, (registrable_domain(name_and_path(source.last.began or source.url)[0]),)))

    def _done(self, source: Source, reading: Reading) -> None:
        self.readings.append(reading)
        self.read += source.read
        self.found_as.update(mention.found_as for mention in reading.mentions)
        self.mentions += len(reading.mentions)
        self.not_whole += bool(reading.notes)
        self.on_event(f"{plain(reading.url)}: {len(reading.mentions):,} mentions" + (f" ({'; '.join(reading.notes)})" if reading.notes else ""), 1 if reading.notes else 2)

    # --- for the display ---

    @property
    def done(self) -> int:
        return len(self.readings)

    def elapsed(self) -> float:
        return self.clock() - self.started


def day_and_time(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(config: SeshatConfig, paths: tuple[PathScope, ...] | None = None, target_folder: pathlib.Path | None = None) -> SeshatResult:
    # paths: which parts of websites are in scope, the target's rules included (SeshatCLI.build_paths); without them, the config's own.
    # target_folder: the target's, which has the copies (SeshatCLI.target_folder)
    paths = paths if paths is not None else (PathScope(tuple(config.path_scope or ()), tuple(config.path_exclude or ())),)
    display = make_display(config.output, config.verbose, config.silent)
    # Ctrl-C, kill, or the program that runs this: stop, and keep what was found
    stop = StopSwitch()
    restore_signals = stop.catch_signals()
    if config.output == EVENTS:
        Instructions({STOP: stop.ask}, problem=display.error)
    try:
        with opened(config.copies_path, target_folder) as copies:
            return _run(config, Scope(config.scope, config.scope_exclude, paths), copies, display, stop)
    finally:
        restore_signals()
        display.close()


def opened(copies_path, target_folder) -> Collection:
    folder = folder_for(copies_path, target_folder, None)
    if folder is None:
        raise WrongInput("whose copies? --target NAME, or --copies-path FOLDER")
    try:
        return Collection(folder, create=False)
    except Unusable as error:
        raise WrongInput(error) from None


def _run(config: SeshatConfig, scope: Scope, copies: Collection, display, stop: StopSwitch) -> SeshatResult:
    started = time.monotonic()
    waiting, outside = sources(copies, READER_VERSION, lambda url: scope.has(url) is not False)
    if outside:
        display.info(f"Skipped {outside:,} copies of visits outside the scope")
    work = Run(waiting, copies, scope, config, lambda text, level=1: display.event("text", text, level), display.error)
    if work.total:
        display.set_title(f"Seshat · {short_scope(config.scope) if config.scope is not None else copies.folder} · {work.total:,} texts to read")
        display.set_panels(lambda: SeshatReport.panels(work))
        display.start_phase("reading", work, lambda: SeshatReport.line(work))
        try:
            work.go(stop, display.heartbeat)
        finally:
            display.end_phase()
    else:
        display.info("There is nothing that wasn't read before")
    unread = sum(len(source.copies) for source in work.waiting)
    result = SeshatResult(str(copies.folder), work.readings, work.read, outside, unread, INTERRUPTED if unread else None)
    if unread:
        display.error(f"interrupted: stopped with {unread:,} copies not read; saving what was found")
    write_result(result, config.output_path)
    if config.mark:
        mark(copies, result.read, READER_VERSION, display.error)
    SeshatReport.report(display, result, time.monotonic() - started, config)
    return result


def mark(copies: Collection, read: list[Read], version: int, warn) -> bool:
    try:
        copies.mark(READER, version, ((one.copy, one.pages) for one in read))
        return True
    except TROUBLE as error:            # then they are read once more, which costs time and nothing else
        warn(f"what was read couldn't be marked ({error}), so the next run reads it again")
        return False


def mark_afterwards(argv: list[str]) -> int:
    args = SeshatCLI.parse_mark_args(argv)
    target_folder = settings_or_exit("seshat mark", lambda: SeshatCLI.target_folder(args))
    require_files("seshat mark", args.mentions_path)
    read, version, folder = read_marks(args.mentions_path)
    display = make_display("plain")
    with opened(args.copies_path or (folder if target_folder is None else None), target_folder) as copies:
        return exit_codes.DONE if mark(copies, read, version, display.error) else exit_codes.CRASH


def main() -> None:
    if sys.argv[1:2] == ["mark"]:
        try:
            sys.exit(mark_afterwards(sys.argv[2:]))
        except WrongInput as error:
            usage_error("seshat mark", error)
    args = SeshatCLI.parse_args()
    config = settings_or_exit("seshat", lambda: SeshatCLI.build_config(args))
    paths = settings_or_exit("seshat", lambda: SeshatCLI.build_paths(args, config))
    target_folder = settings_or_exit("seshat", lambda: SeshatCLI.target_folder(args))
    try:
        result = run(config, paths, target_folder)
    except WrongInput as error:
        usage_error("seshat", error)
    sys.exit(EXIT_CODES[result.stop_reason])


if __name__ == "__main__":
    # `python -m Seshat.Seshat`; the usual ways in are `seshat` and `python -m Seshat` (__main__.py)
    main()
