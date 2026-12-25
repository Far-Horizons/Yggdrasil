import asyncio
import gzip
import json
import pathlib
import signal
import os
import sys
import httpx
import pytest
from Bifrost import BifrostNetworkCheck
from Vor import Vor
from Vor import VorConfig as config_module
from Vor.VorConfig import VorConfig
from Vor.VorSources import ALL
from common.exit_codes import WrongInput
from tests.separate_process import run_module

ANSWERS = pathlib.Path(__file__).parent / "answers"
FREE = ["certspotter", "hexawatch", "thc"]


class Services:
    # stands in for every source: host -> an answer, or an error status. asked: every request
    def __init__(self):
        self.asked, self.status = [], {}
        self.answers = {
            "api.certspotter.com": [{"id": "17", "dns_names": ["www.example.com", "*.dev.example.com", "www.example.net"], "not_before": "2026-10-01T00:00:00Z", "not_after": "2026-12-30T00:00:00Z"}],
            "api.hexawatch.eu": {"hits": [{"san": "www.example.com", "not_before": "2025-01-01T00:00:00Z", "not_after": "2025-04-01T00:00:00Z"}]},
            "ip.thc.org": {"domains": [{"domain": "old.example.com", "last_seen_on": "2024-05-06"}, {"domain": "_dmarc.example.com"}]},
            "dns.projectdiscovery.io": {"subdomains": ["chaos"]}, "www.virustotal.com": {"data": [{"id": "vt.example.com"}]},
            "otx.alienvault.com": {"passive_dns": [{"hostname": "otx.example.com"}]}}

    def __call__(self, request):
        self.asked.append(request)
        host = request.url.host
        return httpx.Response(self.status[host]) if host in self.status else httpx.Response(200, json=self.answers[host], headers={"link": 'results="false"'})

    @property
    def hosts(self):
        return sorted(request.url.host for request in self.asked)


@pytest.fixture(autouse=True)
def services(monkeypatch, tmp_path):
    fake = Services()
    monkeypatch.setattr(Vor, "HTTP_STAND_IN", httpx.MockTransport(fake))
    monkeypatch.setattr(config_module, "VOR_CONFIG", tmp_path / "no_default_config.json")
    return fake


def config(tmp_path, **settings):
    return VorConfig(**({"scope": ["*.example.com"], "output_path": tmp_path / "collected.json", "names_path": tmp_path / "names.txt", "keys_path": tmp_path / "keys.toml",
                         "tries": 1, "source_rate": 1000, "output": "plain"} | settings))


def written(tmp_path):
    return json.loads((tmp_path / "collected.json").read_text())


def outcomes(result):
    return {report.source: report.outcome for report in result.sources}


# --- a whole run ---

def test_a_run_from_scope_to_files(tmp_path, services, capsys):
    result = Vor.run(config(tmp_path))
    assert outcomes(result) == {"certspotter": "done", "hexawatch": "done", "thc": "done", "chaos": "skipped", "virustotal": "skipped", "otx": "skipped"}
    assert services.hosts == ["api.certspotter.com", "api.hexawatch.eu", "ip.thc.org"]
    data = written(tmp_path)
    assert [one["name"] for one in data["names"]] == ["dev.example.com", "old.example.com", "www.example.com"]
    assert data["names"][2]["found_by"] == [
        {"source": "certspotter", "wildcard": False, "first_seen": "2026-10-01", "last_seen": None, "valid_until": "2026-12-30"},
        {"source": "hexawatch", "wildcard": False, "first_seen": "2025-01-01", "last_seen": None, "valid_until": "2025-04-01"}]
    assert (data["complete"], data["questions"], data["outside_scope"], data["invalid"], data["continue_from"]) == (True, ["example.com"], 1, 1, {"certspotter": {"example.com": "17"}})
    assert (tmp_path / "names.txt").read_text().split() == ["dev.example.com", "old.example.com", "www.example.com"]
    said = capsys.readouterr().err
    assert "3 names below example.com" in said and "certspotter: done, 2 names in 1 requests" in said
    assert "chaos: not asked: it needs a key (chaos in" in said and f"written to {tmp_path / 'names.txt'}" in said


def test_with_keys_every_source_is_asked_and_no_key_is_seen_anywhere(tmp_path, services, capsys):
    (tmp_path / "keys.toml").write_text("".join(f'{name} = "SECRET{name}"\n' for name in ALL if name != "thc"))
    (tmp_path / "keys.toml").chmod(0o644)
    result = Vor.run(config(tmp_path))
    assert set(outcomes(result).values()) == {"done"} and len(services.asked) == 6
    assert {"chaos.example.com", "vt.example.com", "otx.example.com"} < set(result.names)
    said = capsys.readouterr()
    files = b"".join(gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes() for path in tmp_path.iterdir() if path.name != "keys.toml")
    assert "SECRET" not in said.err + said.out and b"SECRET" not in files and b"api.certspotter.com" in files
    assert "chmod 600" in said.err
    (tmp_path / "keys.toml").chmod(0o600)
    Vor.run(config(tmp_path))
    assert "chmod" not in capsys.readouterr().err


def test_the_record_is_kept_next_to_whichever_file_there_is(tmp_path):
    Vor.run(config(tmp_path, output_path=None))
    assert sorted(path.name for path in tmp_path.iterdir()) == ["names.traffic.jsonl.gz", "names.txt"]
    lines = [json.loads(line) for line in gzip.decompress((tmp_path / "names.traffic.jsonl.gz").read_bytes()).splitlines()]
    assert lines[0]["module"] == "Vor" and lines[-1]["requests"] == 3
    assert next(line["asked"]["domain"] for line in lines if line.get("request") == "POST") == "example.com"


def test_the_next_run_goes_on_where_this_one_stopped(tmp_path, services):
    Vor.run(config(tmp_path, sources=["certspotter"]))
    services.answers["api.certspotter.com"] = []
    result = Vor.run(config(tmp_path, sources=["certspotter"]), tmp_path / "collected.json")
    assert services.asked[-1].url.params["after"] == "17" and result.names == {}
    assert written(tmp_path)["continue_from"] == {"certspotter": {"example.com": "17"}}


def test_a_place_isnt_lost_when_its_source_isnt_asked_or_fails(tmp_path, services):
    Vor.run(config(tmp_path, sources=["certspotter"]))
    Vor.run(config(tmp_path, sources=["thc"]), tmp_path / "collected.json")
    services.status["api.certspotter.com"] = 500
    Vor.run(config(tmp_path, sources=["certspotter", "thc"]), tmp_path / "collected.json")
    assert written(tmp_path)["continue_from"] == {"certspotter": {"example.com": "17"}}


@pytest.mark.parametrize("scope, said", [(["www.example.com"], "1 exact host of the scope, which is known"), (["www.example.com", "a.example.com"], "2 exact hosts of the scope, which are known")])
def test_a_scope_without_wildcards_has_nothing_to_ask(tmp_path, services, capsys, scope, said):
    result = Vor.run(config(tmp_path, scope=scope))
    assert (services.asked, result.complete, result.sources, written(tmp_path)["names"]) == ([], True, [], [])
    err = capsys.readouterr().err
    assert said in err and "nothing to ask" in err


def test_an_exclusion_that_leaves_names_open_is_pointed_out(tmp_path, capsys):
    Vor.run(config(tmp_path, scope_exclude=["corp.example.com"]))
    assert "Excluded without the names below: corp.example.com" in capsys.readouterr().err


# --- sources that fail (decision CO9) ---

def test_a_source_that_fails_is_warned_about_and_the_run_is_still_done(tmp_path, services, capsys):
    services.status["ip.thc.org"] = 502
    result = Vor.run(config(tmp_path, silent=True))
    assert outcomes(result)["thc"] == "failed" and result.stop_reason is None
    assert capsys.readouterr().err == "thc: nothing: it answers 502\n"       # also when silent


def test_a_source_that_gave_a_part_is_warned_about_too(tmp_path, services, capsys):
    services.answers["ip.thc.org"]["next_page_state"] = "2"
    Vor.run(config(tmp_path, silent=True, max_pages=1))
    assert capsys.readouterr().err == "thc: not everything: stopped after 1 pages (max_pages)\n"


def test_when_every_source_that_was_asked_fails_the_run_is_stalled(tmp_path, services, capsys):
    services.status = dict.fromkeys(services.answers, 502)
    result = Vor.run(config(tmp_path))
    assert (result.stop_reason, written(tmp_path)["complete"]) == ("stalled", False)
    assert "stalled: none of the sources gave an answer" in capsys.readouterr().err


def test_only_sources_without_their_key_is_a_mistake_in_the_settings(tmp_path, services):
    with pytest.raises(WrongInput, match=r"every chosen source \(chaos, otx\) needs a key"):
        Vor.run(config(tmp_path, sources=["chaos", "otx"]))
    assert services.asked == [] and list(tmp_path.iterdir()) == []


def test_a_keys_file_that_isnt_right_stops_the_run_before_it_starts(tmp_path, services):
    (tmp_path / "keys.toml").write_text("chaos = SECRET")
    with pytest.raises(WrongInput, match="isn't valid TOML"):
        Vor.run(config(tmp_path))
    assert services.asked == []


# --- the network check ---

def tampered(monkeypatch):
    async def ask(gate, server, name, rtype):
        return ["203.0.113.9"]
    monkeypatch.setattr(BifrostNetworkCheck, "ask", ask)


def test_on_a_network_that_answers_dns_itself_nothing_is_asked(tmp_path, monkeypatch, services):
    tampered(monkeypatch)
    with pytest.raises(BifrostNetworkCheck.NetworkUnusable):
        Vor.run(config(tmp_path))
    assert services.asked == [] and list(tmp_path.iterdir()) == []
    assert Vor.run(config(tmp_path, network_check=False)).complete


# --- stopping ---

def hangs_at(host, services, then):
    # an answer that never comes, from one host; `then` is called once it is waited for
    async def handler(request):
        if request.url.host == host:
            then()
            await asyncio.sleep(30)
        return services(request)
    return httpx.MockTransport(handler)


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_a_stop_keeps_what_was_found(tmp_path, monkeypatch, services, capsys, sig):
    monkeypatch.setattr(Vor, "HTTP_STAND_IN", hangs_at("ip.thc.org", services, lambda: asyncio.get_running_loop().call_later(0.3, os.kill, os.getpid(), sig)))
    before = signal.getsignal(sig)
    result = Vor.run(config(tmp_path, silent=True))
    assert signal.getsignal(sig) is before
    assert (result.stop_reason, outcomes(result)["thc"], outcomes(result)["certspotter"]) == ("interrupted", "cut off", "done")
    data = written(tmp_path)
    assert (data["complete"], data["stop_reason"], len(data["names"])) == (False, "interrupted", 2)
    assert "interrupted: stopped before every source was done" in capsys.readouterr().err


# --- the command ---

def main(monkeypatch, tmp_path, *argv):
    monkeypatch.setattr(sys, "argv", ["vor", "--output-path", str(tmp_path / "collected.json"), "--names-path", str(tmp_path / "names.txt"), "--keys-path", str(tmp_path / "keys.toml"),
                                      "--tries", "1", "--source-rate", "1000", "--output", "plain", *argv])
    with pytest.raises(SystemExit) as ended:
        Vor.main()
    return ended.value.code


SCOPE = ("--scope", "*.example.com")


def test_what_the_exit_codes_say(tmp_path, monkeypatch, services, capsys):
    assert main(monkeypatch, tmp_path, *SCOPE) == 0
    assert main(monkeypatch, tmp_path) == 2 and "scope is required" in capsys.readouterr().err
    assert main(monkeypatch, tmp_path, *SCOPE, "--sources", "chaos") == 2 and "vor: error: every chosen source (chaos) needs a key" in capsys.readouterr().err
    assert main(monkeypatch, tmp_path, *SCOPE, "--previous", str(tmp_path / "nope.json")) == 2 and "nope.json doesn't exist" in capsys.readouterr().err
    services.status = dict.fromkeys(services.answers, 502)
    assert main(monkeypatch, tmp_path, *SCOPE) == 3
    monkeypatch.setattr(Vor, "HTTP_STAND_IN", hangs_at("ip.thc.org", Services(), lambda: os.kill(os.getpid(), signal.SIGINT)))
    assert main(monkeypatch, tmp_path, *SCOPE) == 130
    tampered(monkeypatch)
    assert main(monkeypatch, tmp_path, *SCOPE) == 4 and "vor: error: this network can't be used" in capsys.readouterr().err


def test_previous_and_the_targets_rules_reach_the_run(tmp_path, monkeypatch, services):
    folder = tmp_path / "acme"
    folder.mkdir()
    (folder / "target.toml").write_text('rules_checked = 2026-12-22\n[scope]\ninclude = ["*.example.com"]\n[rules]\nallowed = ["passive"]\nheaders = ["X-Bug-Bounty: me"]\n')
    (tmp_path / "old.json").write_text('{"format": "collected", "format_version": 1, "continue_from": {"certspotter": {"example.com": "5"}}}')
    assert main(monkeypatch, tmp_path, "--target", str(folder / "target.toml"), "--previous", str(tmp_path / "old.json")) == 0
    first = next(request for request in services.asked if request.url.host == "api.certspotter.com")
    assert first.url.params["after"] == "5"
    assert not any("x-bug-bounty" in request.headers for request in services.asked)      # the program's header is for its own servers
    assert json.loads(gzip.decompress((tmp_path / "collected.traffic.jsonl.gz").read_bytes()).splitlines()[0])["target"] == "acme"


def test_the_real_command_speaks_events_and_stops_when_left_alone(tmp_path):
    # a separate process whose stdin is closed at once: whatever ran it is gone. It can't send anything (run_module)
    completed = run_module("Vor", *SCOPE, "--output", "events", "--output-path", str(tmp_path / "c.json"), "--names-path", str(tmp_path / "n.txt"), cwd=tmp_path)
    lines = [json.loads(line) for line in completed.stdout.splitlines()]
    assert lines[0]["format"] == "events" and completed.stderr == ""
    assert completed.returncode == 130 and json.loads((tmp_path / "c.json").read_text())["stop_reason"] == "interrupted"


def test_the_dashboard_shows_how_far_it_is(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Vor, "HTTP_STAND_IN", hangs_at("ip.thc.org", Services(), lambda: asyncio.get_running_loop().call_later(1.3, os.kill, os.getpid(), signal.SIGINT)))
    monkeypatch.setattr("common.display.EventDisplay.__init__.__defaults__", (None, 0, __import__("time").monotonic, 0.2))
    monkeypatch.setattr(Vor, "Instructions", lambda *a, **k: None)
    Vor.run(config(tmp_path, output="events", source_rate=2, verbose=2))
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    title = next(line["text"] for line in lines if line["event"] == "title")
    progress = [line for line in lines if line["event"] == "progress"][-1]
    assert title == "Vor · *.example.com · 3 sources" and (progress["done"], progress["total"]) == (5, 6)
    assert progress["panels"] == {"names": {"in scope": "2", "outside the scope": "1", "not a host's name": "0"},
                                  "per source": {"certspotter": "2", "hexawatch": "1", "thc": "0", "chaos": "0", "virustotal": "0", "otx": "0"},
                                  "requests": {"certspotter": "1", "hexawatch": "1", "thc": "0", "chaos": "0", "virustotal": "0", "otx": "0", "each at most": "2/s"}}
    report = next(line for line in lines if line["event"] == "report")
    assert "stopped after" in report["headline"] and ["known by one source only", "1"] in report["sections"][1]["rows"]
    assert any(line["event"] == "happened" and "certspotter: 3 names about example.com, 2 new" in line["text"] for line in lines)


# --- the logic review of 2026-12-25: more in scope than last time (decision RV3) ---

def test_a_source_starts_over_when_more_is_in_scope(tmp_path, services, capsys):
    # the names below vpn were left out last time, and the source goes on after them: they never came
    Vor.run(config(tmp_path, sources=["certspotter"], scope_exclude=["*.vpn.example.com"]))
    assert (written(tmp_path)["scope"], written(tmp_path)["scope_exclude"]) == (["*.example.com"], ["*.vpn.example.com"]) and list(written(tmp_path)["last_asked"]) == ["certspotter"]
    Vor.run(config(tmp_path, sources=["certspotter"]), tmp_path / "collected.json")
    assert "after" not in services.asked[-1].url.params and "More of example.com is in scope than last time" in capsys.readouterr().err
    Vor.run(config(tmp_path, sources=["certspotter"]), tmp_path / "collected.json")
    assert services.asked[-1].url.params["after"] == "17" and "More of" not in capsys.readouterr().err
