# Running Charon: `charon RESOLVED_JSON --scope DOMAIN ...`.
# The run: read the candidates, keep those in scope, match them to services, check them (DNS, RDAP, HTTP), judge them,
# and write and show the findings. What it shows goes through a display (common.display): a dashboard or plain lines.
from Bifrost.BifrostGate import DNS, HTTP, Gate
from Bifrost.BifrostHTTP import HttpClient
from Bifrost.BifrostNetworkCheck import NetworkUnusable, require_network
from Charon.CharonConfig import CharonConfig
from Charon.CharonDNS import DnsChecker
from Charon.CharonHTTP import HttpChecker
from Charon.CharonIO import read_huginn_result, write_result
from Charon.CharonJudge import judge
from Charon.CharonProviders import load_community, load_curated, match
from Charon.CharonRDAP import RdapChecker
from Charon.CharonResults import COMMUNITY, CURATED, RDAP_NOT_FOUND, UNREGISTERED, CharonResult, Finding, Kind
from Charon import CharonCLI, CharonReport
from Fulla.FullaIndex import Unusable
from Gna.Gna import Gna
from common.display import EVENTS, make_display, messages
from common.exit_codes import DONE, NETWORK, STOPPED, WrongInput, require_files, settings_or_exit, usage_error
from common.instructions import STOP, Instructions
from common.scope import in_scope
from common.scope_hints import below_exact_hosts, half_closed, short_scope
from common.stopping import StopSwitch
import pathlib
import sys
import time

# what the HTTP checks and RDAP ask instead of the network: None is the real network. Only tests set it (to an httpx.MockTransport)
HTTP_STAND_IN = None


class Progress:
    """How far one phase is, for the display: done out of total, and its own timer."""

    def __init__(self, total: int, clock=time.monotonic):
        self.total, self.done, self.clock = total, 0, clock
        self.started = clock()
        self.ended = None

    def step(self) -> None:
        self.done += 1

    def finish(self) -> None:
        self.ended = self.clock()

    def elapsed(self) -> float:
        return (self.ended if self.ended is not None else self.clock()) - self.started


def _phase(display, stop: StopSwitch, label: str, total: int, describe, work, times: dict) -> None:
    # one phase on the display: work(progress) is what it does (a coroutine), describe() its one-line summary (the plain
    # style's status line). A stop asked for before or during it cuts it off
    if stop.asked:
        return
    progress = Progress(total)
    display.start_phase(label, progress, describe)
    try:
        stop.run(work(progress), heartbeat=display.heartbeat)
    finally:
        progress.finish()
        display.end_phase()
        times[label] = progress.elapsed()


def run(config: CharonConfig, input_path: str | pathlib.Path, rules=None) -> CharonResult:
    # rules: what the target allows (CharonCLI.build_rules); without them, the scope in the config is what counts
    display = make_display(config.output, config.verbose, config.silent)
    gate = Gate.for_run("Charon", config, config.output_path, rules, warn=display.error)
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


def _checked(finding: Finding) -> bool:
    # whether every check this finding needs was done: a verdict on half the checks would look like one on all of them
    if finding.candidate.kind == Kind.RESOLVES:
        return finding.http is not None and finding.dns is not None
    return finding.dns is not None and not (finding.dns.domain_status == UNREGISTERED and finding.dns.rdap is None)


def _check(config: CharonConfig, findings: list[Finding], dns: DnsChecker, rdap: RdapChecker, http: HttpChecker, display, stop: StopSwitch, gate: Gate) -> dict[str, float]:
    # everything that is asked, in three phases; what comes of it is in the findings. Gives how long each phase took
    times = {}

    if config.network_check and findings:
        stop.run(require_network({DNS, HTTP}, config.resolvers, display, gate))

    # 1. DNS checks: does every candidate still lead where it did, and is what it points at there? (checkpoint C)
    def dns_work(progress):
        def done(finding):
            progress.step()
            check = finding.dns
            if check.domain_status == UNREGISTERED:
                display.event("dns", f"{check.domain} isn't in DNS: {finding.candidate.name} → {finding.candidate.target}")
            if check.changed is not None:
                display.event("dns", f"{finding.candidate.name} {check.changed}")
            display.event("dns", f"{finding.candidate.target}: {check.target}{', own zone' if check.own_zone else ''}", level=2)
        return dns.check_all(findings, on_done=done)

    if findings:
        _phase(display, stop, "DNS checks", len(findings), lambda: CharonReport.dns_line(findings, dns), dns_work, times)

    # 2. RDAP: does the registry confirm what DNS says, that a domain is unregistered? (decision N1)
    def rdap_work(progress):
        def done(domain, answer):
            progress.step()
            display.event("rdap", f"{domain}: {'unregistered, confirmed by the registry' if answer == RDAP_NOT_FOUND else answer.replace('_', ' ')}")
        return rdap.check_all(findings, on_done=done)

    domains = RdapChecker.domains(findings)
    if domains:
        _phase(display, stop, "RDAP", len(domains), lambda: CharonReport.rdap_line(findings, rdap), rdap_work, times)

    # 3. HTTP checks for the names that point at a known service (checkpoint D)
    def http_work(progress):
        def done(finding):
            progress.step()
            for source in config.sources():
                if any(r.matched.get(source) for r in finding.http):
                    display.event("http", f"{finding.candidate.name}: {finding.matches[source].provider.name}'s unclaimed page ({source} list)")
            for result in finding.http:
                display.event("http", f"{result.url}: {result.status if result.status is not None else result.error}", level=2)
        return http.check_all(findings, on_done=done)

    resolves = [f for f in findings if f.candidate.kind == Kind.RESOLVES]
    if resolves:
        _phase(display, stop, "HTTP checks", len(resolves), lambda: CharonReport.http_line(findings, http, config.sources()), http_work, times)
    return times


def _run(config: CharonConfig, input_path, display, stop: StopSwitch, gate: Gate) -> CharonResult:
    started = time.monotonic()
    huginn_input = read_huginn_result(input_path)
    if huginn_input.from_store:
        display.info(f"{input_path} is what the store last knew, not a fresh run: a name may have been fixed since")
    if not huginn_input.complete:
        display.info(f"The Huginn run behind {input_path} was stopped ({huginn_input.stop_reason}): names it didn't check aren't in it")

    # decision T11: nothing outside the scope is ever checked, whatever the file says
    in_reach = [c for c in huginn_input.candidates if in_scope(c.name, config.scope, config.scope_exclude)]
    out_of_scope = len(huginn_input.candidates) - len(in_reach)
    if out_of_scope:
        display.info(f"Skipped {out_of_scope} candidates outside the scope")
        for hint in below_exact_hosts([c.name for c in huginn_input.candidates if not in_scope(c.name, config.scope, config.scope_exclude)], config.scope, config.scope_exclude):
            display.info(hint)
    for hint in half_closed(config.scope, config.scope_exclude):
        display.info(hint)
    if huginn_input.unverified:
        display.info(f"Not checked: {huginn_input.unverified} unverified names (their parent's wildcard check never got an answer)")

    # which service each candidate points at, per provider list (decision T4: the lists are kept apart)
    try:
        lists = {source: load_curated(config.curated_path) if source == CURATED else load_community(config.community_path)
                 for source in config.sources()}
    except ValueError as error:         # written by hand, so a mistake in one is a message
        raise WrongInput(error) from None
    findings = []
    no_known_service = 0
    for candidate in in_reach:
        matches = {source: m for source, providers in lists.items() if (m := match(candidate, providers, config.scope)) is not None}
        # a name that resolves is only worth checking when it points at a known service (decision T3); a dangling name
        # always is, known service or not: an unknown target can still be an unregistered domain (checkpoint C)
        if candidate.kind == Kind.RESOLVES and not matches:
            no_known_service += 1
            continue
        findings.append(Finding(candidate=candidate, matches=matches))
    if no_known_service:
        display.info(f"Skipped {no_known_service} names whose CNAME chain points at no service the provider lists know")

    counts = {kind: sum(f.candidate.kind == kind for f in findings) for kind in Kind}
    known = sum(bool(f.matches) for f in findings)
    list_sizes = ", ".join(f"{source} {len(providers)}" for source, providers in lists.items())
    display.info(f"{len(findings)} candidates: {counts[Kind.DANGLING]} dangling, {counts[Kind.DANGLING_WILDCARD]} dangling wildcards, "
                 f"{counts[Kind.RESOLVES]} pointing at a known service; {known} matched a service (services listed: {list_sizes})")

    # the pages go through Gna, who has Fulla keep them. Opened before anything is sent
    client = HttpClient(gate, config.http_timeout, config.http_concurrency, config.http_rate, config.resolvers, config.dns_timeout, HTTP_STAND_IN, config.as_browser)
    try:
        gna = Gna.for_run("Charon", client, gate, config.output_path, config.copies_path, display.error)
    except Unusable as error:
        raise WrongInput(error) from None
    dns = DnsChecker(gate, config.resolvers, config.dns_timeout, config.dns_concurrency)
    rdap = RdapChecker(gate, config.http_timeout, config.resolvers, config.dns_timeout, stand_in=HTTP_STAND_IN)
    http = HttpChecker(gna, config, lists.get(COMMUNITY, []), lambda text: display.event("server", text))
    display.set_title(f"Charon · {short_scope(config.scope)} · {len(findings)} candidates · {list_sizes}")
    display.set_panels(lambda: CharonReport.panels(findings, dns, rdap, http))
    try:
        times = _check(config, findings, dns, rdap, http, display, stop, gate)
    except BaseException:
        gna.close(keep_list=False)
        raise

    unchecked = 0
    if stop.asked:
        all_findings, findings = findings, [f for f in findings if _checked(f)]
        unchecked = len(all_findings) - len(findings)
        if unchecked:
            display.error(f"interrupted: stopped with {unchecked:,} candidates not checked; saving what was found")

    # 4. the verdicts (checkpoint E)
    for finding in findings:
        judge(finding, config.sources())

    result = CharonResult(input=huginn_input, findings=findings, out_of_scope=out_of_scope, no_known_service=no_known_service,
                          providers={source: len(providers) for source, providers in lists.items()},
                          complete=unchecked == 0, stop_reason="interrupted" if unchecked else None, unchecked=unchecked, copies_file=gna.used.file)
    gna.close()
    write_result(result, config.output_path)
    CharonReport.report(display, result, times, time.monotonic() - started, dns, rdap, http, config.output_path)
    return result


def main() -> None:
    args = CharonCLI.parse_args()
    config = settings_or_exit("charon", lambda: CharonCLI.build_config(args))
    rules = settings_or_exit("charon", lambda: CharonCLI.build_rules(args, config))
    require_files("charon", args.input_path)
    try:
        result = run(config, args.input_path, rules)
    except WrongInput as error:
        usage_error("charon", error)
    except NetworkUnusable as error:
        messages(config).error(f"charon: error: {error}")
        sys.exit(NETWORK)
    sys.exit(DONE if result.complete else STOPPED)


if __name__ == "__main__":
    # `python -m Charon.Charon`; the usual ways in are `charon` and `python -m Charon` (__main__.py)
    main()
