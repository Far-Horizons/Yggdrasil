# Running Muninn: `muninn RESOLVED_JSON --scope DOMAIN ...`.
# The run: read the names, keep those in scope, ask each one for its front page on every port, read what is on the page and the
# certificate, and write and show it. It records facts and judges nothing: what software it is and what changed are for other
# modules. What it shows goes through a display (common.display).
from Bifrost.BifrostGate import DNS, HTTP, Gate
from Bifrost.BifrostHTTP import HttpClient
from Bifrost.BifrostPage import Page
from Bifrost.BifrostNetworkCheck import NetworkUnusable, require_network
from Fulla.FullaBodies import name_of
from Fulla.FullaIndex import Unusable
from Gna.Gna import Gna
from Muninn import MuninnCLI, MuninnCertificate, MuninnPage, MuninnReport
from Muninn.MuninnAsking import Asker
from Muninn.MuninnConfig import MuninnConfig
from Muninn.MuninnFavicon import favicon_of
from Muninn.MuninnFirewall import whose_refusal
from Muninn.MuninnIO import read_hosts, write_result
from Muninn.MuninnResults import INTERRUPTED, STALLED, Host, Input, MuninnResult, Site
from common import exit_codes
from common.display import EVENTS, make_display, messages
from common.exit_codes import WrongInput, require_files, settings_or_exit, usage_error
from common.instructions import STOP, Instructions
from common.path_scope import PathScope, start_paths
from common.scope import in_scope
from common.scope_hints import below_exact_hosts, half_closed, short_scope
from common.stopping import StopSwitch
import dataclasses
import pathlib
import sys
import time

# what the names are asked through instead of the network: None is the real network. Only tests set it (to an httpx.MockTransport)
HTTP_STAND_IN = None
EXIT_CODES = {None: exit_codes.DONE, STALLED: exit_codes.STALLED, INTERRUPTED: exit_codes.STOPPED}


class Visit:
    """One run's work on every site that is finished: what is on its page and its certificate. Also how far the run is, for the display."""

    def __init__(self, gna: Gna, config: MuninnConfig, hosts: list[Host], on_event, warn=lambda text: None, clock=time.monotonic):
        self.config, self.gna, self.client, self.on_event, self.warn, self.clock = config, gna, gna.client, on_event, warn, clock
        self.sites: list[Site] = []
        self._facts: dict[int, tuple[Page, dict, str | None]] = {}      # what was read from a page. Several sites can end at the same one
        self.asker = Asker(gna, config, hosts, self.finished, on_event)
        self.started = clock()

    async def go(self) -> None:
        async with self.client:
            try:
                await self.asker.ask_all()
            finally:
                await self.gna.stop()

    async def finished(self, site: Site, first: Page, last: Page) -> None:
        icon = None
        try:
            if first.certificate is not None:
                site.certificate = MuninnCertificate.read(first.certificate)
            if last.status is not None and last.redirect is None:      # a redirect's own page says nothing
                facts, icon = self._read(last)
                site.title, site.firewall, site.size, site.cut, site.page = (facts[what] for what in ("title", "firewall", "size", "cut", "page"))
        except AssertionError:
            raise                   # a test that tried to reach the network
        except Exception as error:      # a page nobody thought of: this site has less in it, and the others go on
            self.warn(f"{site.url}: what it sent couldn't be read, a mistake in Muninn ({type(error).__name__}: {error})")
        # from here on it counts: a stop while its icon is on its way doesn't lose it
        self.sites.append(site)
        self.on_event(f"{site.url}: {site.status if site.status is not None else site.error}" + (f" ({site.title})" if site.title else ""),
                      1 if site.status is not None else 2)
        if self.config.favicon and last.status is not None and last.redirect is None and site.firewall is None:
            address = (self.client.onward(last.url, icon, began=site.url) if icon else None) or self.client.onward(last.url, "/favicon.ico", began=site.url)
            if address is not None:
                icon = await self.asker.fetch(address, icon_of=last.url, reason=self.client.on_visit(address, site.url), began=site.url)
                site.favicon = favicon_of(icon.page if icon is not None else None)

    def _read(self, page: Page) -> tuple[dict, str | None]:
        # what is on the page, and its icon's address. After that the page itself isn't needed any more: hundreds of megabytes on a
        # large target. The Page stays here, so no other one can get its id
        if id(page) not in self._facts:
            title, icon = MuninnPage.read(page.body, page.encoding, page.headers.get("content-type", ""))
            facts = {"title": title, "firewall": whose_refusal(page.status, page.headers, page.text), "size": len(page.body), "cut": page.cut,
                     "page": name_of(page.body) if page.body else None}        # what Fulla calls it
            page.body = b""
            self._facts[id(page)] = page, facts, icon
        return self._facts[id(page)][1:]

    def without_the_silent_end(self) -> None:
        # the target stopped answering: the sites that were silent since its last answer weren't really asked
        self.sites = [site for site in self.sites if site.status is not None or site.url not in self.asker.unheard]

    # --- for the display ---

    @property
    def total(self) -> int:
        return self.asker.jobs

    @property
    def done(self) -> int:
        return len(self.sites) + self.asker.skipped

    def elapsed(self) -> float:
        return self.clock() - self.started


def run(config: MuninnConfig, input_path: str | pathlib.Path, rules=None) -> MuninnResult:
    # rules: what the target allows (MuninnCLI.build_rules); without them, the scope in the config is what counts
    display = make_display(config.output, config.verbose, config.silent)
    gate = Gate.for_run("Muninn", config, config.output_path, rules, warn=display.error)
    # Ctrl-C, kill, or the program that runs this: stop, and keep what was found
    stop = StopSwitch()
    restore_signals = stop.catch_signals()
    if config.output == EVENTS:
        Instructions({STOP: stop.ask}, problem=display.error)
    try:
        return _run(config, input_path, display, stop, gate)
    finally:
        restore_signals()
        gate.close()
        display.close()


def _in_scope(config: MuninnConfig, paths: tuple[PathScope, ...], read: Input, display) -> list[Host]:
    # nothing outside the scope is ever asked, whatever the file says
    hosts = [host for host in read.hosts if in_scope(host.name, config.scope, config.scope_exclude)]
    left_out = [host.name for host in read.hosts if not in_scope(host.name, config.scope, config.scope_exclude)]
    if left_out:
        display.info(f"Skipped {len(left_out):,} names outside the scope")
    for hint in below_exact_hosts(left_out, config.scope, config.scope_exclude) + half_closed(config.scope, config.scope_exclude):
        display.info(hint)
    nowhere = sorted(host.name for host in hosts if not start_paths(paths, host.name))
    if nowhere:
        display.info(f"Skipped {len(nowhere):,} names without an address to begin at in the path scope: {short_scope(nowhere)}")
    return [host for host in hosts if host.name not in set(nowhere)]


def _run(config: MuninnConfig, input_path, display, stop: StopSwitch, gate: Gate) -> MuninnResult:
    started = time.monotonic()
    read = read_hosts(input_path)
    if read.from_store:
        display.info(f"{input_path} is what the store last knew, not a fresh run: a name may be gone since")
    if not read.complete:
        display.info(f"The run behind {input_path} was stopped: names it didn't check aren't in it")
    hosts = _in_scope(config, gate.rules.paths, read, display)

    # room for one more than the setting: the check whether the target still answers (Asker)
    client = HttpClient(gate, config.http_timeout, config.http_concurrency + 1, config.http_rate, config.resolvers, config.dns_timeout, HTTP_STAND_IN, config.as_browser)
    try:
        gna = Gna.for_run("Muninn", client, gate, config.output_path, config.copies_path, display.error)
    except Unusable as error:
        raise WrongInput(error) from None
    visit = Visit(gna, config, hosts, lambda text, level=1, kind="site": display.event(kind, text, level), display.error)
    asked = False
    try:
        if hosts:
            display.set_title(f"Muninn · {short_scope(config.scope)} · {len(hosts):,} names on {visit.asker.servers.count:,} servers · ports {', '.join(map(str, config.ports))}")
            display.set_panels(lambda: MuninnReport.panels(visit))
            if config.network_check:
                stop.run(require_network({DNS, HTTP}, config.resolvers, display, gate))
            visit.started = time.monotonic()
            display.start_phase("asking", visit, lambda: MuninnReport.line(visit))
            try:
                stop.run(visit.go(), heartbeat=display.heartbeat)
            finally:
                display.end_phase()
        asked = True
    finally:
        if not asked:
            gna.close(keep_list=False)

    if visit.asker.stalled:
        visit.without_the_silent_end()
    unchecked = visit.total - len(visit.sites)
    stop_reason = STALLED if visit.asker.stalled else INTERRUPTED if stop.asked and unchecked else None
    if stop_reason == STALLED:
        display.error(f"stalled: {visit.asker.silent:,} requests in a row got no answer, and neither did {visit.asker.answered}, which answered before; {unchecked:,} left, saving what was found")
    elif stop_reason == INTERRUPTED:
        display.error(f"interrupted: stopped with {unchecked:,} not asked; saving what was found")
    elif unchecked:
        display.error(f"{unchecked:,} not asked: their server kept answering \"too many requests\"")

    certificates = {site.certificate.sha256: site.certificate for site in visit.sites if site.certificate is not None}
    result = MuninnResult(input=dataclasses.replace(read, hosts=hosts), sites=visit.sites, certificate_names=MuninnCertificate.names_in_scope(list(certificates.values()), config.scope, config.scope_exclude),
                          copies_file=gna.used.file, out_of_scope=len(read.hosts) - len(hosts), unchecked=unchecked, stop_reason=stop_reason)
    gna.close()
    write_result(result, config.output_path)
    MuninnReport.report(display, result, visit, time.monotonic() - started, config)
    return result


def main() -> None:
    args = MuninnCLI.parse_args()
    config = settings_or_exit("muninn", lambda: MuninnCLI.build_config(args))
    rules = settings_or_exit("muninn", lambda: MuninnCLI.build_rules(args, config))
    require_files("muninn", args.input_path)
    try:
        result = run(config, args.input_path, rules)
    except WrongInput as error:
        usage_error("muninn", error)
    except NetworkUnusable as error:
        messages(config).error(f"muninn: error: {error}")
        sys.exit(exit_codes.NETWORK)
    sys.exit(EXIT_CODES[result.stop_reason])


if __name__ == "__main__":
    # `python -m Muninn.Muninn`; the usual ways in are `muninn` and `python -m Muninn` (__main__.py)
    main()
