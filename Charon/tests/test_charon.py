import asyncio
import gzip
import os
import signal
import json
import pathlib
import sys
import httpx
import pytest
from Bifrost.BifrostChrome import USER_AGENT as CHROME
from Charon import Charon
from Charon import CharonCLI
from Charon import CharonDNS
from Charon.CharonConfig import CharonConfig
from Charon.CharonProviders import load_community, load_curated
from Charon.tests.helpers import FakeDns, a, cname, dangling, entry, wildcard, write_huginn_json
from Bifrost import BifrostNetworkCheck
from Bifrost.BifrostGate import Gate
from Bifrost.BifrostHTTP import HttpClient
from Fulla.FullaCollection import Collection
from Heimdall.HeimdallDecision import Rules
from common.exit_codes import WrongInput
from tests.separate_process import run_module

REPO_ROOT = pathlib.Path(Charon.__file__).parent.parent
# the shipped lists' sizes; the community list changes when it's updated, so it's read, not written down
CURATED_SIZE = len(load_curated(CharonConfig(scope=["example.com", "*.example.com"]).curated_path))
COMMUNITY_SIZE = len(load_community(CharonConfig(scope=["example.com", "*.example.com"]).community_path))


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    # every run here gets the stand-in for DNS, in which the names still lead where the file it reads says
    fake, read = FakeDns(), Charon.read_huginn_result

    def reading(path):
        found = read(path)
        for candidate in found.candidates:
            fake.as_in(candidate)
        return found
    monkeypatch.setattr(Charon, "read_huginn_result", reading)
    monkeypatch.setattr(CharonDNS, "chain", fake.chain)
    return fake


@pytest.fixture(autouse=True)
def fake_http(monkeypatch):
    # every run here gets an httpx.MockTransport for the HTTP checks and RDAP: no test sends a real request.
    # `pages`: url -> (status, body); anything else answers 404 with an empty page. `rdap`: domain -> status code
    # (default 404); the bootstrap file knows .net and .com. `asked` records every URL
    class FakeHttp:
        pass

    fake = FakeHttp()
    fake.pages, fake.rdap, fake.asked = {}, {}, []

    def handler(request):
        url = str(request.url)
        fake.asked.append(url)
        if url == "https://data.iana.org/rdap/dns.json":
            return httpx.Response(200, json={"services": [[["com", "net"], ["https://rdap.example/"]]]})
        if url.startswith("https://rdap.example/domain/"):
            return httpx.Response(fake.rdap.get(url.rsplit("/", 1)[1], 404))
        status, body = fake.pages.get(url, (404, ""))
        return httpx.Response(status, text=body)

    monkeypatch.setattr(Charon, "HTTP_STAND_IN", httpx.MockTransport(handler))
    return fake


def make_config(tmp_path, **settings):
    settings.setdefault("scope", ["example.com", "*.example.com"])
    settings.setdefault("output_path", tmp_path / "takeover.json")
    return CharonConfig(**settings)


def worm_like_input(tmp_path):
    # the shape of a real run: two dangling names, a dangling wildcard, a name pointing at a provider, plain names
    return write_huginn_json(
        tmp_path / "resolved.json",
        dangling=[dangling("dangling.example.com", "gone.example.com"), dangling("app.dwild.example.com", "nothing.example.com")],
        wildcards=[wildcard("dwild.example.com", dangling_targets=["nothing.example.com"], rejected=865),
                   wildcard("wild.example.com", ips=["192.0.2.100"], rejected=1366)],
        resolved=[entry("www.example.com", a("www.example.com", "192.0.2.1")),
                  # a chain to a known service (GitHub Pages, in both lists' terms) and one to a service nobody lists
                  entry("docs.example.com", cname("docs.example.com", "someone.github.io"), a("someone.github.io", "192.0.2.9")),
                  entry("alias.example.com", cname("alias.example.com", "www.example.com"), a("www.example.com", "192.0.2.1"))])


def test_run_reads_the_candidates_and_judges_every_one(tmp_path):
    result = Charon.run(make_config(tmp_path, silent=True), worm_like_input(tmp_path))
    assert [(f.candidate.name, f.candidate.kind.value) for f in result.findings] == [
        ("app.dwild.example.com", "dangling"), ("dangling.example.com", "dangling"),
        ("*.dwild.example.com", "dangling_wildcard"), ("docs.example.com", "resolves")]
    written = json.loads((tmp_path / "takeover.json").read_text())
    assert written["summary"] == {"candidates": 4, "claimable": 0, "edge_case": 0, "needs_review": 0, "not_claimable": 4}
    assert all(f["verdict"] is not None and f["score"] is not None for f in written["findings"])


def test_run_tells_what_it_read(tmp_path, capsys):
    Charon.run(make_config(tmp_path), worm_like_input(tmp_path))
    err = capsys.readouterr().err
    assert "Skipped 1 names whose CNAME chain points at no service the provider lists know" in err
    assert f"4 candidates: 2 dangling, 1 dangling wildcards, 1 pointing at a known service; 1 matched a service (services listed: curated {CURATED_SIZE}, community {COMMUNITY_SIZE})" in err


def test_names_outside_the_scope_are_never_checked(tmp_path, capsys):
    path = write_huginn_json(tmp_path / "resolved.json",
                             dangling=[dangling("a.example.com", "gone.provider.net"), dangling("a.other.org", "gone.provider.net"),
                                       dangling("vpn.corp.example.com", "gone.provider.net")],
                             wildcards=[wildcard("corp.example.com", dangling_targets=["nothing.provider.net"])])
    result = Charon.run(make_config(tmp_path, scope_exclude=["corp.example.com", "*.corp.example.com"]), path)
    assert [f.candidate.name for f in result.findings] == ["a.example.com"]
    assert result.out_of_scope == 3
    assert "Skipped 3 candidates outside the scope" in capsys.readouterr().err
    assert json.loads((tmp_path / "takeover.json").read_text())["input"]["out_of_scope"] == 3


def test_a_forgotten_star_and_a_half_closed_exclusion_are_pointed_out(tmp_path, capsys):
    path = write_huginn_json(tmp_path / "resolved.json", dangling=[dangling("a.example.com", "gone.provider.net")])
    Charon.run(make_config(tmp_path, scope=["example.com", "*.example.net"], scope_exclude=["corp.example.net"]), path)
    err = capsys.readouterr().err
    assert "1 of them lies below example.com" in err and "Excluded without the names below: corp.example.net" in err


def test_a_dangling_wildcard_counts_by_the_names_below_it(tmp_path):
    # with *.example.com in scope, a wildcard right under example.com is in scope, though example.com itself isn't;
    # below an exact host nothing is
    path = write_huginn_json(tmp_path / "resolved.json", wildcards=[wildcard(n, dangling_targets=["nothing.provider.net"]) for n in ("example.com", "shop.example.net")])
    result = Charon.run(make_config(tmp_path, scope=["*.example.com", "shop.example.net"]), path)
    assert ([f.candidate.name for f in result.findings], result.out_of_scope) == (["*.example.com"], 1)


def test_a_stopped_huginn_run_and_unverified_names_are_mentioned(tmp_path, capsys):
    path = write_huginn_json(tmp_path / "resolved.json", complete=False, stop_reason="interrupted",
                             unverified=[entry("g.example.com", a("g.example.com", "192.0.2.3"), source="generated")])
    Charon.run(make_config(tmp_path), path)
    err = capsys.readouterr().err
    assert "was stopped (interrupted)" in err
    assert "Not checked: 1 unverified names" in err


def test_silent_prints_nothing(tmp_path, capsys):
    Charon.run(make_config(tmp_path, silent=True), worm_like_input(tmp_path))
    assert capsys.readouterr().err == ""


def test_no_output_path_writes_no_file(tmp_path):
    input_path = worm_like_input(tmp_path)
    Charon.run(make_config(tmp_path, output_path=None, silent=True), input_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["resolved.json"]


def test_python_dash_m_charon_runs_from_the_command_line(tmp_path):
    # every candidate is outside the scope, so there is nothing to check: this tests the command line. (run_module also keeps
    # the process from sending anything)
    input_path = worm_like_input(tmp_path)
    output = tmp_path / "out" / "takeover.json"
    completed = run_module("Charon", str(input_path), "--scope", "example.org", "--output-path", str(output), "-s", cwd=REPO_ROOT)
    assert completed.returncode == 0, completed.stderr
    written = json.loads(output.read_text())
    assert (written["summary"]["candidates"], written["input"]["out_of_scope"]) == (0, 5)


def test_a_name_that_resolves_is_only_kept_when_it_points_at_a_known_service(tmp_path):
    result = Charon.run(make_config(tmp_path, silent=True), worm_like_input(tmp_path))
    assert "alias.example.com" not in [f.candidate.name for f in result.findings]
    assert result.no_known_service == 1
    assert json.loads((tmp_path / "takeover.json").read_text())["input"]["no_known_service"] == 1


def test_dangling_names_stay_even_without_a_known_service(tmp_path):
    # gone.example.com is nobody's service, but an unknown target can still be an unregistered domain (checkpoint C)
    result = Charon.run(make_config(tmp_path, silent=True), worm_like_input(tmp_path))
    dangling_name = next(f for f in result.findings if f.candidate.name == "dangling.example.com")
    assert dangling_name.matches == {}


def test_each_list_gives_its_own_match(tmp_path):
    result = Charon.run(make_config(tmp_path, silent=True), worm_like_input(tmp_path))
    docs = next(f for f in result.findings if f.candidate.name == "docs.example.com")
    assert docs.matches["curated"].provider.name == "GitHub Pages"
    assert "community" not in docs.matches     # the community list's GitHub entry has no CNAME patterns: it can't match by name
    written = next(f for f in json.loads((tmp_path / "takeover.json").read_text())["findings"] if f["name"] == "docs.example.com")
    assert written["providers"]["curated"]["service"] == "GitHub Pages" and written["providers"]["community"] is None


def test_only_the_chosen_list_is_used(tmp_path):
    result = Charon.run(make_config(tmp_path, silent=True, fingerprint_sources="community"), worm_like_input(tmp_path))
    assert "docs.example.com" not in [f.candidate.name for f in result.findings]     # only the curated list knows github.io by name
    assert result.providers == {"community": COMMUNITY_SIZE}


# --- the DNS checks in a run ---

def test_every_candidate_is_looked_up_again(tmp_path, fake_dns):
    result = Charon.run(make_config(tmp_path, silent=True), worm_like_input(tmp_path))
    checked = {f.candidate.name: f.dns for f in result.findings}
    assert (checked["docs.example.com"].target, checked["docs.example.com"].changed) == ("exists", None)
    assert checked["dangling.example.com"].target == "nxdomain" and checked["dangling.example.com"].own_zone
    assert checked["*.dwild.example.com"].own_zone
    assert {name for name, rtype, _ in fake_dns.asked} == {"docs.example.com", "dangling.example.com", "app.dwild.example.com", "*.dwild.example.com"}     # own zone: no domain lookup


def test_a_dangling_target_elsewhere_gets_its_domain_checked(tmp_path, fake_dns, capsys):
    path = write_huginn_json(tmp_path / "resolved.json", dangling=[dangling("cdn.example.com", "x.oldcdn-company.net"),
                                                                   dangling("app.example.com", "app.azurewebsites.net")])
    fake_dns.answers[("azurewebsites.net", "NS")] = "exists"
    result = Charon.run(make_config(tmp_path), path)
    checks = {f.candidate.name: f.dns for f in result.findings}
    assert (checks["cdn.example.com"].domain, checks["cdn.example.com"].domain_status) == ("oldcdn-company.net", "unregistered")
    assert (checks["app.example.com"].domain, checks["app.example.com"].domain_status) == ("azurewebsites.net", "registered")
    assert "DNS checks (4 lookups): of 2 dangling targets, 2 still don't exist, 0 exist now, 0 failed; 0 in the target's own zone, " \
           "1 under a domain that seems unregistered" in capsys.readouterr().err
    written = {f["name"]: f["dns"] for f in json.loads((tmp_path / "takeover.json").read_text())["findings"]}
    assert written["cdn.example.com"] == {"target": "nxdomain", "domain": "oldcdn-company.net", "domain_status": "unregistered", "own_zone": False,
                                         "changed": None, "dead": "x.oldcdn-company.net", "rdap": "not_found"}


def test_the_dns_settings_are_used(tmp_path, fake_dns):
    path = write_huginn_json(tmp_path / "resolved.json", dangling=[dangling("cdn.example.com", "x.provider.net")])
    fake_dns.answers[("x.provider.net", "A")] = "failed"
    Charon.run(make_config(tmp_path, silent=True, resolvers=["192.0.2.1", "192.0.2.2"]), path)
    assert fake_dns.asked == [(name, "A", resolver) for name in ("cdn.example.com", "x.provider.net") for resolver in ("192.0.2.1", "192.0.2.2")]


# --- RDAP and the HTTP checks in a run ---

def test_a_domain_dns_calls_unregistered_is_confirmed_through_rdap(tmp_path, fake_dns, fake_http, capsys):
    path = write_huginn_json(tmp_path / "resolved.json", dangling=[dangling("cdn.example.com", "x.oldcdn-company.net"),
                                                                   dangling("img.example.com", "y.oldcdn-company.net"),
                                                                   dangling("old.example.com", "z.expired-on-hold.com")])
    fake_http.rdap["expired-on-hold.com"] = 200
    result = Charon.run(make_config(tmp_path), path)
    rdap = {f.candidate.name: f.dns.rdap for f in result.findings}
    assert rdap == {"cdn.example.com": "not_found", "img.example.com": "not_found", "old.example.com": "found"}
    # the bootstrap file once, each domain once
    assert fake_http.asked == ["https://data.iana.org/rdap/dns.json", "https://rdap.example/domain/expired-on-hold.com",
                               "https://rdap.example/domain/oldcdn-company.net"]
    assert "RDAP (3 requests): of 2 domains DNS calls unregistered, 1 confirmed, 1 registered after all, 0 without RDAP, 0 failed" in capsys.readouterr().err


def test_no_rdap_request_when_nothing_seems_unregistered(tmp_path, fake_http):
    Charon.run(make_config(tmp_path, silent=True), worm_like_input(tmp_path))
    assert not [url for url in fake_http.asked if "rdap" in url]


def test_a_name_on_a_known_service_gets_its_pages_checked(tmp_path, fake_http, capsys):
    fake_http.pages["https://docs.example.com/"] = (404, "<h1>404</h1><p>There isn't a GitHub Pages site here.</p>")
    result = Charon.run(make_config(tmp_path), worm_like_input(tmp_path))
    docs = next(f for f in result.findings if f.candidate.name == "docs.example.com")
    assert [(r.url, r.status, r.matched["curated"]) for r in docs.http] == [
        ("https://docs.example.com/", 404, "There isn't a GitHub Pages site here."), ("http://docs.example.com/", 404, None)]
    # the community list's GitHub entry has no CNAME patterns: it recognises the page by itself
    assert (docs.matches["community"].provider.name, docs.matches["community"].matched_by) == ("Github", "fingerprint")
    assert docs.http[0].matched["community"] == "There isn't a GitHub Pages site here."
    err = capsys.readouterr().err
    assert "HTTP checks (2 requests): of 1 names, 1 answered, 0 never did; a fingerprint found: curated 1, community 1 (1 recognised by the page alone)\n" in err
    written = next(f for f in json.loads((tmp_path / "takeover.json").read_text())["findings"] if f["name"] == "docs.example.com")
    assert written["http"][0] == {"url": "https://docs.example.com/", "status": 404, "redirect": None, "tls_error": None, "error": None,
                                  "matched": {"curated": "There isn't a GitHub Pages site here.", "community": "There isn't a GitHub Pages site here."}}
    assert written["providers"]["community"]["matched_by"] == "fingerprint"


def test_dangling_names_get_no_http_requests(tmp_path, fake_http):
    result = Charon.run(make_config(tmp_path, silent=True), worm_like_input(tmp_path))
    assert {url.split("/")[2] for url in fake_http.asked} == {"docs.example.com"}
    assert all(f.http is None for f in result.findings if f.candidate.name != "docs.example.com")


@pytest.mark.parametrize("as_browser, agent", [(True, CHROME), (False, "Mozilla/5.0 (compatible; Yggdrasil)")])
def test_the_headers_setting_is_sent_and_who_we_say_we_are(tmp_path, monkeypatch, as_browser, agent):
    seen = []

    def handler(request):
        seen.append(dict(request.headers))
        return httpx.Response(404)

    monkeypatch.setattr(Charon, "HTTP_STAND_IN", httpx.MockTransport(handler))
    Charon.run(make_config(tmp_path, silent=True, headers=["X-Bug-Bounty: researcher-handle"], as_browser=as_browser), worm_like_input(tmp_path))
    assert seen and all(h["x-bug-bounty"] == "researcher-handle" and h["user-agent"] == agent for h in seen)



def test_the_http_settings_reach_the_http_checks(tmp_path, monkeypatch):
    # concurrency and rate are both numbers: a mix-up between them would pass every other test
    built = []
    real = Charon.HttpChecker

    def recording(*args, **kwargs):
        checker = real(*args, **kwargs)
        built.append(checker)
        return checker
    monkeypatch.setattr(Charon, "HttpChecker", recording)
    monkeypatch.setattr(Charon, "HTTP_STAND_IN", httpx.MockTransport(lambda request: httpx.Response(404)))
    Charon.run(make_config(tmp_path, silent=True, http_concurrency=7, http_rate=250.0, http_timeout=3.0), worm_like_input(tmp_path))
    checker = built[0]
    assert (checker.client._slots._value, checker.client._pace.interval, checker.client.timeout) == (7, 1 / 250.0, 3.0)


def test_charons_own_resolvers_look_up_the_names_for_its_http_requests(tmp_path, monkeypatch):
    # the ones the network check looked at, not this machine's DNS server; for the pages and for the registries
    built, real = [], HttpClient.__init__

    def recording(self, *args, **kwargs):
        built.append(self)
        real(self, *args, **kwargs)
    monkeypatch.setattr(HttpClient, "__init__", recording)
    Charon.run(make_config(tmp_path, silent=True, resolvers=["192.0.2.53"], dns_timeout=0.7), worm_like_input(tmp_path))
    assert [(client.resolvers, client.dns_timeout) for client in built] == [(["192.0.2.53"], 0.7)] * 2


# --- the display ---

class RecordingDisplay:
    """Stands in for common.display's displays: records what the run tells it."""

    def __init__(self):
        self.title, self.panels, self.infos, self.events, self.phases, self.ended, self.reported = None, None, [], [], [], 0, None

    def set_title(self, title):
        self.title = title

    def set_panels(self, panels):
        self.panels = panels

    def info(self, message):
        self.infos.append(message)

    def error(self, message):
        self.infos.append(message)

    def event(self, kind, message, level=1):
        self.events.append((kind, message, level))

    def start_phase(self, label, progress, describe, note=None):
        self.phases.append((label, progress, describe))

    def tick(self):
        pass

    def heartbeat(self):
        pass

    def end_phase(self):
        self.ended += 1

    def report(self, headline, lines, sections):
        self.reported = (headline, lines, sections)

    def close(self):
        self.closed = True


@pytest.fixture
def recording_display(monkeypatch):
    made = []

    def make(style, verbose, silent):
        display = RecordingDisplay()
        made.append(((style, verbose, silent), display))
        return display
    monkeypatch.setattr(Charon, "make_display", make)
    return made


# an S3 error page as S3 sends it: the curated list looks for the code, the community list for the message
S3_PAGE = "<Error><Code>NoSuchBucket</Code><Message>The specified bucket does not exist</Message><BucketName>files.example.com</BucketName></Error>"


def lab_input(tmp_path):
    # one of each: an unregistered domain, an own-zone target, an S3 name with its unclaimed page
    return write_huginn_json(tmp_path / "resolved.json",
                             dangling=[dangling("cdn.example.com", "x.oldcdn-company.net"), dangling("dangling.example.com", "gone.example.com")],
                             resolved=[entry("files.example.com", cname("files.example.com", "files.example.com.s3.amazonaws.com"),
                                             a("files.example.com.s3.amazonaws.com", "192.0.2.10"))])


def test_the_display_is_made_from_the_output_settings(tmp_path, recording_display):
    Charon.run(make_config(tmp_path, output="plain", verbose=2, silent=True), worm_like_input(tmp_path))
    settings, display = recording_display[0]
    assert settings == ("plain", 2, True) and display.closed


def test_the_run_shows_its_phases_events_and_report(tmp_path, recording_display, fake_http):
    fake_http.pages["https://files.example.com/"] = (404, S3_PAGE)
    Charon.run(make_config(tmp_path), lab_input(tmp_path))
    _, display = recording_display[0]
    assert display.title.startswith("Charon · example.com, *.example.com · 3 candidates · curated ")
    assert [(label, progress.done, progress.total) for label, progress, _ in display.phases] == [("DNS checks", 3, 3), ("RDAP", 1, 1), ("HTTP checks", 1, 1)]
    assert display.ended == 3
    assert display.phases[0][2]().startswith("DNS checks (4 lookups): of 2 dangling targets")
    assert ("dns", "oldcdn-company.net isn't in DNS: cdn.example.com → x.oldcdn-company.net", 1) in display.events
    assert ("rdap", "oldcdn-company.net: unregistered, confirmed by the registry", 1) in display.events
    assert ("http", "files.example.com: AWS S3's unclaimed page (curated list)", 1) in display.events
    assert ("http", "https://files.example.com/: 404", 2) in display.events
    assert ("dns", "gone.example.com: nxdomain, own zone", 2) in display.events
    headline, lines, sections = display.reported
    assert headline.startswith("done in ") and headline.endswith("3 candidates, 2 claimable, 0 edge cases, 0 to review, 1 not claimable")
    assert lines[1] == "claimable (100): cdn.example.com → x.oldcdn-company.net [no list knows the service]"
    assert lines[2].startswith("    next: Register oldcdn-company.net")
    assert lines[3] == "claimable (80): files.example.com → files.example.com.s3.amazonaws.com [curated: claimable 80, AWS S3; community: claimable 80, AWS/S3]"
    assert lines[-1] == "not_claimable (0): dangling.example.com → gone.example.com [no list knows the service]"     # no next step for not claimable
    assert [section.title for section in sections] == ["Findings", "Checks", "Input"]      # no "!" note without a disagreement
    # one column per list: each list's own verdict, score and service, "-" when it doesn't know the service
    assert sections[0].header == ("verdict", "score", "name", "points at", "curated", "community")
    assert sections[0].rows[0] == ("claimable", 100, "cdn.example.com", "x.oldcdn-company.net", "-", "-")
    assert sections[0].rows[1][4:] == ("claimable 80 · AWS S3", "claimable 80 · AWS/S3")
    assert display.infos[-1] == f"Findings written to {tmp_path / 'takeover.json'}"


def test_the_panels_follow_the_run(tmp_path, recording_display, fake_http):
    fake_http.pages["https://files.example.com/"] = (404, S3_PAGE)
    Charon.run(make_config(tmp_path), lab_input(tmp_path))
    _, display = recording_display[0]
    panels = {panel.title: dict((row[0], row[1]) for row in panel.rows) for panel in display.panels()}
    assert panels["candidates"] == {"dangling": "2", "dangling wildcards": "0", "on a known service": "1"}
    assert panels["sent"] == {"DNS lookups": "4", "RDAP requests": "2", "HTTP requests": "2"}
    assert panels["seen so far"] == {"domains not in DNS": "1", "unclaimed pages": "1"}


def test_phases_with_nothing_to_do_are_left_out(tmp_path, recording_display):
    path = write_huginn_json(tmp_path / "resolved.json", dangling=[dangling("dangling.example.com", "gone.example.com")])
    Charon.run(make_config(tmp_path), path)
    assert [label for label, _, _ in recording_display[0][1].phases] == ["DNS checks"]


def test_a_disagreement_is_shown_in_the_report(tmp_path, recording_display, fake_http):
    # Fastly: the curated list says edge case, the community list (which knows Fastly by its page) not vulnerable
    path = write_huginn_json(tmp_path / "resolved.json",
                             resolved=[entry("cdn.example.com", cname("cdn.example.com", "x.global.ssl.fastly.net"), a("x.global.ssl.fastly.net", "192.0.2.20"))])
    fake_http.pages["https://cdn.example.com/"] = (500, "Fastly error: unknown domain: cdn.example.com")
    result = Charon.run(make_config(tmp_path), path)
    [found] = result.findings
    assert (found.verdict, found.verdict_from, found.disagreement) == ("edge_case", "curated", True)
    assert found.opinions["community"].verdict == "not_claimable"
    lines = recording_display[0][1].reported[1]
    assert lines[1] == "edge_case ! (60): cdn.example.com → x.global.ssl.fastly.net [curated: edge case 60, Fastly; community: not claimable 0, Fastly]"
    assert lines[-1] == "! = the lists disagree; the verdict is the curated list's"
    sections = recording_display[0][1].reported[2]
    assert sections[0].title == "Findings (! = the lists disagree; the verdict is the curated list's)"
    assert sections[0].rows[0] == ("edge_case !", 60, "cdn.example.com", "x.global.ssl.fastly.net", "edge case 60 · Fastly", "not claimable 0 · Fastly")


def test_plain_output_on_a_pipe(tmp_path, fake_http, capsys):
    # capsys isn't a terminal, so the plain style: the info lines, each phase's line, the report lines
    fake_http.pages["https://files.example.com/"] = (404, S3_PAGE)
    Charon.run(make_config(tmp_path), lab_input(tmp_path))
    err = capsys.readouterr().err
    assert "DNS checks (4 lookups): of 2 dangling targets, 2 still don't exist" in err
    assert "RDAP (2 requests): of 1 domains DNS calls unregistered, 1 confirmed" in err
    assert "HTTP checks (2 requests): of 1 names, 1 answered" in err
    assert "claimable (100): cdn.example.com → x.oldcdn-company.net [no list knows the service]" in err
    assert err.rstrip().endswith(f"Findings written to {tmp_path / 'takeover.json'}")


def test_only_the_lists_in_use_get_a_column(tmp_path, recording_display, fake_http):
    fake_http.pages["https://files.example.com/"] = (404, S3_PAGE)
    Charon.run(make_config(tmp_path, fingerprint_sources="curated"), lab_input(tmp_path))
    findings = recording_display[0][1].reported[2][0]
    assert findings.header == ("verdict", "score", "name", "points at", "curated")
    assert all(len(row) == len(findings.header) for row in findings.rows)
    assert recording_display[0][1].reported[1][3] == "claimable (80): files.example.com → files.example.com.s3.amazonaws.com [curated: claimable 80, AWS S3]"


def test_the_report_shows_the_hop_the_service_was_recognised_on(tmp_path, recording_display, fake_http):
    # Q5: www -> cdn.adobeaemcloud.com -> adobe-aem.map.fastly.net: the service is Adobe's, so the report says
    # cdn.adobeaemcloud.com, not the end of the chain inside Adobe's own CDN
    path = write_huginn_json(tmp_path / "resolved.json",
                             resolved=[entry("www.example.com", cname("www.example.com", "cdn.adobeaemcloud.com"),
                                             cname("cdn.adobeaemcloud.com", "adobe-aem.map.fastly.net"), a("adobe-aem.map.fastly.net", "192.0.2.30"))])
    Charon.run(make_config(tmp_path), path)
    headline, lines, sections = recording_display[0][1].reported
    assert lines[1].startswith("not_claimable (0): www.example.com → cdn.adobeaemcloud.com [curated: not claimable 0, Adobe Experience Manager")
    assert sections[0].rows[0][3] == "cdn.adobeaemcloud.com"


# --- stopping, and being run by a program (Skuld step W1) ---

def stopping_input(tmp_path):
    # two names on GitHub Pages, two dangling names
    return write_huginn_json(tmp_path / "resolved.json",
                             resolved=[entry(f"{n}.example.com", cname(f"{n}.example.com", f"{n}.github.io"), a(f"{n}.github.io", "192.0.2.1")) for n in ("one", "two")],
                             dangling=[dangling("x.example.com", "x.provider.net"), dangling("y.example.com", "y.example.com.net")])


@pytest.mark.parametrize("when, kept", [
    ("dns", set()),                                     # during the first checks: nothing was finished
    ("http", {"x.example.com", "y.example.com"}),       # during the HTTP checks: the dangling names were done
])
def test_a_stopped_run_keeps_what_was_fully_checked(tmp_path, monkeypatch, fake_dns, capsys, when, kept):
    async def slow_chain(*args, **kwargs):
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(30)

    async def slow_page(request):
        if "github" in str(request.url) or request.url.host in ("one.example.com", "two.example.com"):
            if request.url.scheme == "http":            # https was answered: half a finding isn't one
                os.kill(os.getpid(), signal.SIGTERM)
                await asyncio.sleep(30)
        return httpx.Response(404)
    if when == "dns":
        monkeypatch.setattr(CharonDNS, "chain", slow_chain)
    else:
        monkeypatch.setattr(Charon, "HTTP_STAND_IN", httpx.MockTransport(slow_page))
        fake_dns.answers.update({("provider.net", "NS"): "exists", ("example.com.net", "NS"): "exists", ("com.net", "NS"): "exists"})
    result = Charon.run(make_config(tmp_path), stopping_input(tmp_path))
    assert {f.candidate.name for f in result.findings} == kept and all(f.verdict for f in result.findings)
    data = json.loads((tmp_path / "takeover.json").read_text())
    assert (data["complete"], data["stop_reason"], data["unchecked"]) == (False, "interrupted", 4 - len(kept))
    assert f"interrupted: stopped with {4 - len(kept)} candidates not checked" in capsys.readouterr().err


def test_a_run_that_isnt_stopped_says_it_is_complete(tmp_path):
    Charon.run(make_config(tmp_path, silent=True), stopping_input(tmp_path))
    data = json.loads((tmp_path / "takeover.json").read_text())
    assert (data["complete"], data["stop_reason"], data["unchecked"], len(data["findings"])) == (True, None, 0, 4)


def test_a_program_that_runs_charon_can_stop_it(tmp_path, monkeypatch, capsys):
    read_end, write_end = os.pipe()
    monkeypatch.setattr(sys, "stdin", os.fdopen(read_end))

    async def slow_chain(*args, **kwargs):
        os.write(write_end, b'{"do": "stop"}\n')
        await asyncio.sleep(30)
    monkeypatch.setattr(CharonDNS, "chain", slow_chain)
    result = Charon.run(make_config(tmp_path, output="events"), stopping_input(tmp_path))
    os.close(write_end)
    assert (result.complete, result.unchecked) == (False, 4)
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]["event"] == "start" and [line["name"] for line in lines if line["event"] == "phase"] == ["DNS checks"]


def main(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["charon", *map(str, argv)])
    with pytest.raises(SystemExit) as exit_info:
        Charon.main()
    return exit_info.value.code


def test_the_exit_code_says_what_happened(tmp_path, monkeypatch, capsys):
    path, out = stopping_input(tmp_path), tmp_path / "t.json"
    scope = ("--scope", "*.example.com", "--output-path", out, "-s")
    assert main(monkeypatch, path, *scope) == 0
    assert main(monkeypatch, path, "--output-path", out) == 2 and "scope is required" in capsys.readouterr().err
    assert main(monkeypatch, tmp_path / "missing.json", *scope) == 2
    assert main(monkeypatch, out, *scope) == 2 and "is a 'takeover' file" in capsys.readouterr().err     # its own output by mistake

    async def slow_chain(*args, **kwargs):
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(30)
    monkeypatch.setattr(CharonDNS, "chain", slow_chain)
    assert main(monkeypatch, path, *scope) == 130


def test_the_real_command_speaks_events_and_stops_when_left_alone(tmp_path):
    # a separate process whose stdin is closed at once: whatever ran it is gone. It can't send anything (run_module)
    completed = run_module("Charon", str(stopping_input(tmp_path)), "--scope", "*.example.com", "--output", "events", "--output-path", str(tmp_path / "t.json"), cwd=tmp_path)
    lines = [json.loads(line) for line in completed.stdout.splitlines()]
    assert lines[0]["format"] == "events" and completed.stderr == ""
    assert completed.returncode == 130 and json.loads((tmp_path / "t.json").read_text())["complete"] is False


# --- the gate (Bifrost) ---

TARGET = '''rules_checked = 2026-12-22
[scope]
include = ["*.example.com"]
[rules]
allowed = ["dns", "http"]
headers = ["X-Bug-Bounty: me"]
[rules.rate_limits]
http = 1000
dns = 1000
'''


def test_with_a_target_every_request_is_held_to_its_rules(tmp_path, monkeypatch):
    # its headers go along, and its limits are taken from the files every process shares
    seen = []

    def handler(request):
        seen.append(request.headers.get("x-bug-bounty"))
        return httpx.Response(404)
    monkeypatch.setattr(Charon, "HTTP_STAND_IN", httpx.MockTransport(handler))
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "target.toml").write_text(TARGET)
    assert main(monkeypatch, stopping_input(tmp_path), "--target", tmp_path / "acme" / "target.toml", "--output-path", tmp_path / "t.json", "-s") == 0
    written = [json.loads(line) for line in gzip.open(tmp_path / "t.traffic.jsonl.gz", "rt")]
    assert (written[0]["module"], written[0]["target"], written[-1]["ended"]) == ("Charon", "acme", True) and written[-1]["requests"] == len(seen)
    assert "me" in seen and float((tmp_path / "acme" / "limits" / "http").read_text()) > 0


def test_a_target_file_that_breaks_between_two_reads_is_a_message(tmp_path, monkeypatch, capsys):
    def broken(args, config):
        raise ValueError("target.toml: something is wrong")
    monkeypatch.setattr(CharonCLI, "build_rules", broken)
    assert main(monkeypatch, stopping_input(tmp_path), "--scope", "*.example.com") == 2
    assert "charon: error: target.toml: something is wrong" in capsys.readouterr().err


# --- the network check (Skuld step W2) ---

def test_on_a_network_that_tampers_with_dns_nothing_is_checked_or_written(tmp_path, monkeypatch, fake_dns, fake_http, capsys):
    async def ask(gate, server, name, rtype):
        return ["192.0.2.99"]
    monkeypatch.setattr(BifrostNetworkCheck, "ask", ask)
    path, out = stopping_input(tmp_path), tmp_path / "t.json"
    argv = (path, "--scope", "*.example.com", "--output-path", out, "--output", "plain")
    assert main(monkeypatch, *argv) == 4
    assert "charon: error: this network can't be used: " in capsys.readouterr().err
    assert (fake_dns.asked, fake_http.asked, out.exists()) == ([], [], False) and not list(tmp_path.glob("*.traffic*"))
    assert main(monkeypatch, *argv, "--no-network-check") == 0 and out.exists()


def test_with_nothing_to_check_the_network_doesnt_matter(tmp_path, monkeypatch):
    async def ask(gate, server, name, rtype):
        raise AssertionError("asked for nothing")
    monkeypatch.setattr(BifrostNetworkCheck, "ask", ask)
    assert Charon.run(make_config(tmp_path, scope=["*.example.org"]), stopping_input(tmp_path)).findings == []


def test_input_from_the_store_is_said_and_passed_on(tmp_path, capsys):
    # Mimir's last known state, when there was no fresh run (Skuld, decision OR6)
    path = tmp_path / "known.json"
    path.write_text(json.dumps(json.loads(stopping_input(tmp_path).read_text()) | {"from_store": True}))
    Charon.run(make_config(tmp_path), path)
    assert "is what the store last knew, not a fresh run" in capsys.readouterr().err
    assert json.loads((tmp_path / "takeover.json").read_text())["input"]["from_store"] is True


def test_the_network_check_goes_through_the_gate_of_the_run(tmp_path, monkeypatch):
    gates = []
    real = Gate.for_run

    async def ask(gate, server, name, rtype):
        gates.append(gate)
        return None if server == BifrostNetworkCheck.NOBODY else [BifrostNetworkCheck.provider_of(server).networks[0].split("/")[0]]
    monkeypatch.setattr(BifrostNetworkCheck, "ask", ask)
    monkeypatch.setattr(Gate, "for_run", lambda *args, **kwargs: gates.append(real(*args, **kwargs)) or gates[-1])
    Charon.run(make_config(tmp_path, silent=True), stopping_input(tmp_path))
    assert len(gates) == 4 and all(gate is gates[0] for gate in gates)       # made once, and used by all three questions


def test_a_low_dns_limit_doesnt_end_the_run_in_its_second_phase(tmp_path, monkeypatch):
    # each phase has its own event loop, and the shared limit broke in the second one that had to wait: nothing was written
    from Bifrost import BifrostHTTP
    from Charon.CharonDNS import chain as fake_chain
    from Heimdall.HeimdallDecision import Rules

    async def waiting_chain(gate, *args, **kwargs):
        await gate.turn("dns")
        return await fake_chain(gate, *args, **kwargs)

    async def addresses(gate, *args):
        await asyncio.gather(gate.turn("dns"), gate.turn("dns"))
        raise OSError("it has no address")
    monkeypatch.setattr(CharonDNS, "chain", waiting_chain)
    monkeypatch.setattr(BifrostHTTP, "addresses", addresses)
    monkeypatch.setattr(Charon, "HTTP_STAND_IN", None)
    names = [dangling(f"d{n}.example.com", f"gone{n}.azurewebsites.net") for n in range(4)]
    resolving = [entry(f"r{n}.example.com", cname(f"r{n}.example.com", f"app{n}.azurewebsites.net"), a(f"app{n}.azurewebsites.net", "192.0.2.1")) for n in range(3)]
    path = write_huginn_json(tmp_path / "resolved.json", dangling=names, resolved=resolving)
    config = make_config(tmp_path, silent=True, network_check=False)
    rules = Rules(scope=config.scope, folder=tmp_path / "acme", target="acme", allowed=frozenset({"dns", "http"}), rate_limits={"dns": 50})
    assert Charon.run(config, path, rules).complete and (tmp_path / "takeover.json").exists()


# --- the logic review of 2026-12-25 ---

def test_a_takeover_that_was_fixed_since_the_file_was_made(tmp_path, fake_dns, fake_http, capsys):
    path = write_huginn_json(tmp_path / "resolved.json", dangling=[dangling("app.example.com", "gone.azurewebsites.net")],
                             resolved=[entry("files.example.com", cname("files.example.com", "files.s3.amazonaws.com"), a("files.s3.amazonaws.com", "192.0.2.9"))])
    fake_dns.chains = {"app.example.com": [], "files.example.com": ["www.example.com"]}
    result = Charon.run(make_config(tmp_path), path)
    assert {f.candidate.name: f.verdict for f in result.findings} == {"app.example.com": "not_claimable", "files.example.com": "needs_review"}
    assert fake_http.asked == [] and "2 names lead somewhere else than in the file" in capsys.readouterr().err      # no page asked for either


def test_a_listed_host_at_a_service_can_be_claimable(tmp_path, fake_dns):
    path = write_huginn_json(tmp_path / "resolved.json", dangling=[dangling("www.example.com", "acme.azurewebsites.net")])
    fake_dns.answers[("azurewebsites.net", "NS")] = "exists"
    result = Charon.run(make_config(tmp_path, scope=["*.example.com", "acme.azurewebsites.net"], silent=True), path)
    assert result.findings[0].verdict in ("claimable", "edge_case") and not result.findings[0].dns.own_zone


def test_a_crash_while_writing_leaves_the_last_file(tmp_path, monkeypatch):
    out = tmp_path / "takeover.json"
    out.write_text("the last run")

    def crash(data, file, **kwargs):
        file.write("{")
        raise OSError("no space left")
    monkeypatch.setattr("Charon.CharonIO.json.dump", crash)
    with pytest.raises(OSError):
        Charon.run(make_config(tmp_path, silent=True), worm_like_input(tmp_path))
    assert out.read_text() == "the last run"


def test_a_mistake_in_a_provider_list_is_one_line(tmp_path, monkeypatch, capsys):
    (tmp_path / "mine.json").write_text('{"providers": [{"name": "X"}]}')
    assert main(monkeypatch, stopping_input(tmp_path), "--scope", "*.example.com", "--output-path", tmp_path / "t.json", "--curated-path", tmp_path / "mine.json") == 2
    assert "charon: error: " in (err := capsys.readouterr().err) and "missing keys" in err


def test_a_domain_two_names_point_below_counts_once(tmp_path, capsys):
    path = write_huginn_json(tmp_path / "resolved.json", dangling=[dangling(f"{n}.example.com", f"{n}.oldcdn-company.net") for n in ("a", "b")])
    Charon.run(make_config(tmp_path), path)
    assert "of 1 domains DNS calls unregistered, 1 confirmed" in capsys.readouterr().err


# --- its pages are kept (Gna's step GF-8) ---

UNCLAIMED = "There isn't a GitHub Pages site here."


def test_the_pages_are_kept_and_the_findings_name_the_list(tmp_path, fake_http):
    fake_http.pages["https://docs.example.com/"] = (404, UNCLAIMED)
    out = tmp_path / "out"
    for _ in range(2):      # always anew: whether a name can be claimed is about now
        Charon.run(make_config(tmp_path, silent=True, output_path=out / "takeover.json"), worm_like_input(tmp_path))
    assert fake_http.asked == ["https://docs.example.com/", "http://docs.example.com/"] * 2
    written = json.loads((out / "takeover.json").read_text())
    used = [json.loads(line) for line in gzip.open(out / written["copies_file"], "rt")]
    assert (used[0]["module"], [line["url"] for line in used[1:-1]], [line["reused"] for line in used[1:-1]], used[-1]["complete"]) == ("Charon", fake_http.asked[:2], [False, False], True)
    with Collection(out / "takeover.copies", create=False) as copies:
        assert copies.read(used[1]["body"]) == UNCLAIMED.encode() and len(copies.index.find("1")) == 4
    assert written["format_version"] == 1 and sorted(path.name for path in out.iterdir()) == ["takeover.copies", "takeover.copies.jsonl.gz", "takeover.json", "takeover.traffic.jsonl.gz"]


def test_the_copies_are_with_the_target_or_where_i_say(tmp_path):
    rules = Rules(["*.example.com"], target="acme", folder=tmp_path / "acme")
    Charon.run(make_config(tmp_path, silent=True), worm_like_input(tmp_path), rules)
    Charon.run(make_config(tmp_path, silent=True, copies_path=tmp_path / "mine"), worm_like_input(tmp_path), rules)
    assert (tmp_path / "acme" / "copies" / "index.db").is_file() and (tmp_path / "mine" / "index.db").is_file() and not (tmp_path / "takeover.copies").exists()


def test_copies_that_cant_be_opened_stop_the_run_before_anything_is_sent(tmp_path, fake_http, fake_dns):
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "index.db").write_text("something else, and longer than the header of a database would be. " * 3)
    with pytest.raises(WrongInput, match="can't be used"):
        Charon.run(make_config(tmp_path, silent=True, copies_path=tmp_path / "mine"), worm_like_input(tmp_path))
    assert fake_http.asked == fake_dns.asked == [] and not (tmp_path / "takeover.json").exists()


def test_without_a_page_there_is_no_list(tmp_path):
    path = write_huginn_json(tmp_path / "resolved.json", dangling=[dangling("dangling.example.com", "gone.example.com")])
    Charon.run(make_config(tmp_path, silent=True), path)
    assert json.loads((tmp_path / "takeover.json").read_text())["copies_file"] is None and not list(tmp_path.glob("*.jsonl.gz.new"))


def test_a_crash_leaves_the_old_list_with_the_old_findings(tmp_path, monkeypatch):
    Charon.run(make_config(tmp_path, silent=True), worm_like_input(tmp_path))
    old = (tmp_path / "takeover.copies.jsonl.gz").read_bytes()
    real = Charon.HttpChecker.check_all

    async def crash(self, *args, **kwargs):
        await real(self, *args, **kwargs)
        raise MemoryError
    monkeypatch.setattr(Charon.HttpChecker, "check_all", crash)
    with pytest.raises(MemoryError):
        Charon.run(make_config(tmp_path, silent=True), worm_like_input(tmp_path))
    assert (tmp_path / "takeover.copies.jsonl.gz").read_bytes() == old and not (tmp_path / "takeover.copies.jsonl.gz.new").exists()


def test_a_server_that_says_too_many_requests_in_a_run(tmp_path, monkeypatch, recording_display):
    # the remark about its server is an event of its own kind, which Skuld shows with -v; the phase's line counts the names it cost
    monkeypatch.setattr(Charon, "HTTP_STAND_IN", httpx.MockTransport(lambda request: httpx.Response(429, text=UNCLAIMED)))
    result = Charon.run(make_config(tmp_path, pause=0.01, max_pauses=1), worm_like_input(tmp_path))
    assert next(f for f in result.findings if f.candidate.name == "docs.example.com").verdict == "needs_review" and result.complete
    display = recording_display[0][1]
    assert {"docs.example.com: its server wants to be left alone for 0 seconds; the others go on", "https://docs.example.com/: too many requests; giving up on its server"} <= {text for kind, text, level in display.events if kind == "server" and level == 1}
    assert display.phases[-1][2]().endswith("a fingerprint found: curated 0, community 0 (0 recognised by the page alone); 1 not seen whole: too many requests")
