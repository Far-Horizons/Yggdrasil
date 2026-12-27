import json
import pathlib
import sys
from types import SimpleNamespace
import dns.rdatatype
import pytest
from Huginn import Huginn
from Huginn.HuginnLookup import Lookups
from Huginn.HuginnConfig import HuginnConfig
from Huginn.HuginnResolver import HuginnResolver
from Huginn.HuginnLookup import LookupResult
from Huginn.HuginnResults import DNSRecord, NameSource, ResolverResult, StopReason
from Bifrost import BifrostNetworkCheck
from tests.separate_process import run_module



@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    # every test here: Lookups.lookup (the only place that asks dnspython) is replaced.
    # Every name is NXDOMAIN unless a test puts it in fake_dns.hits (name -> IP); fake_dns.asked records the lookups
    fake = SimpleNamespace(hits={}, asked=[])

    async def fake_lookup(self, name, rtypes, pacer=None, attempt=0, trusted=False, again=False, unreachable=False, besides=None):
        fake.asked.append(name)
        ip = fake.hits.get(name)
        if ip is None:
            return LookupResult(nxdomain=True, records=[], answered_types=[], failed_types=[])
        record = DNSRecord(owner=name, rtype=dns.rdatatype.RdataType.A, value=ip)
        return LookupResult(nxdomain=False, records=[record], answered_types=list(rtypes), failed_types=[])

    monkeypatch.setattr(Lookups, "lookup", fake_lookup)
    return fake


def write_lines(path, lines):
    path.write_text("".join(line + "\n" for line in lines))
    return path


def make_config(tmp_path, **settings):
    settings.setdefault("scope", ["example.com", "*.example.com"])
    settings.setdefault("resolved_path", tmp_path / "resolved.json")
    settings.setdefault("resolver_rate", 1_000_000)     # the fake answers instantly; pacing would only slow the tests
    settings.setdefault("resolver_workers", 20)          # and a fixed number of workers, not rate x timeout (2 million)
    return HuginnConfig(**settings)


def read_resolved(tmp_path):
    return json.loads((tmp_path / "resolved.json").read_text())


# --- run() ---

def test_run_resolves_known_names_as_input_and_candidates_as_generated(tmp_path, fake_dns):
    fake_dns.hits.update({"api.example.com": "192.0.2.1", "dev.example.com": "192.0.2.2"})
    known = write_lines(tmp_path / "known.txt", ["api.example.com"])
    candidates = write_lines(tmp_path / "candidates.txt", ["dev.example.com", "nope.example.com"])
    result = Huginn.run(make_config(tmp_path), known_path=known, candidates_path=candidates)
    assert {(d.name, d.source) for d in result.resolved} == {("api.example.com", NameSource.INPUT), ("dev.example.com", NameSource.GENERATED)}
    assert {d["name"] for d in read_resolved(tmp_path)["resolved"]} == {"api.example.com", "dev.example.com"}


def test_a_name_in_both_files_counts_as_known(tmp_path, fake_dns):
    fake_dns.hits["api.example.com"] = "192.0.2.1"
    both = ["api.example.com"]
    result = Huginn.run(make_config(tmp_path), known_path=write_lines(tmp_path / "k.txt", both),
                        candidates_path=write_lines(tmp_path / "c.txt", both))
    assert [(d.name, d.source) for d in result.resolved] == [("api.example.com", NameSource.INPUT)]


@pytest.mark.parametrize("which", ["known_path", "candidates_path"])
def test_either_file_alone_is_enough(tmp_path, fake_dns, which):
    fake_dns.hits["api.example.com"] = "192.0.2.1"
    result = Huginn.run(make_config(tmp_path), **{which: write_lines(tmp_path / "names.txt", ["api.example.com"])})
    assert [d.name for d in result.resolved] == ["api.example.com"]


def test_names_outside_the_scope_or_invalid_are_skipped_and_counted(tmp_path, fake_dns, capsys):
    known = write_lines(tmp_path / "known.txt", ["api.example.com", "api.example.org", "not a domain", "corp.example.com"])
    Huginn.run(make_config(tmp_path, scope_exclude=["corp.example.com", "*.corp.example.com"]), known_path=known)
    assert "Skipped 3 known names outside the scope or not a valid domain name" in capsys.readouterr().err
    # nothing outside the scope was ever looked up (probes included)
    assert all(name == "example.com" or name.endswith(".example.com") for name in fake_dns.asked)
    assert not any(name.endswith("corp.example.com") for name in fake_dns.asked)


def test_the_scopes_exact_hosts_are_resolved_as_known_names_without_any_file(tmp_path, fake_dns, capsys):
    fake_dns.hits["www.example.com"] = "192.0.2.1"
    Huginn.run(make_config(tmp_path, scope=["www.example.com", "shop.example.net"]))
    assert set(fake_dns.asked) == {"www.example.com", "shop.example.net"}
    data = read_resolved(tmp_path)
    assert [(d["name"], d["source"]) for d in data["resolved"]] == [("www.example.com", "input")]
    assert "Added 2 exact hosts of the scope to the known names" in capsys.readouterr().err


def test_a_forgotten_star_and_a_half_closed_exclusion_are_pointed_out(tmp_path, capsys):
    known = write_lines(tmp_path / "known.txt", ["example.com", "a.example.com", "x.example.net"])
    Huginn.run(make_config(tmp_path, scope=["example.com", "*.example.net"], scope_exclude=["corp.example.net"]), known_path=known)
    err = capsys.readouterr().err
    assert "Skipped 1 known names" in err and "1 of them lies below example.com" in err and "Added" not in err
    assert "Excluded without the names below: corp.example.net" in err


def test_nothing_skipped_means_no_skip_message(tmp_path, capsys):
    Huginn.run(make_config(tmp_path), candidates_path=write_lines(tmp_path / "c.txt", ["api.example.com"]))
    assert "Skipped" not in capsys.readouterr().err


def test_resolved_path_none_writes_no_json(tmp_path):
    Huginn.run(make_config(tmp_path, resolved_path=None), candidates_path=write_lines(tmp_path / "c.txt", ["api.example.com"]))
    assert not (tmp_path / "resolved.json").exists()


# --- main() ---

def stopped_result(reason):
    return ResolverResult(resolved=[], exist_without_ip=[], wildcards={}, failed=[], complete=reason is None, stop_reason=reason)


def set_command_line(monkeypatch, tmp_path):
    names = write_lines(tmp_path / "c.txt", ["api.example.com"])
    monkeypatch.setattr(sys, "argv", ["huginn", "--candidates", str(names), "--scope", "example.com", "*.example.com", "--resolved-path", str(tmp_path / "resolved.json")])


@pytest.mark.parametrize("reason, code", [(StopReason.STALLED, 3), (StopReason.INTERRUPTED, 130)])
def test_main_exit_code_after_a_stopped_run(tmp_path, monkeypatch, reason, code):
    set_command_line(monkeypatch, tmp_path)
    monkeypatch.setattr(Huginn, "run", lambda config, known_path, candidates_path, rules, collected_path: stopped_result(reason))
    with pytest.raises(SystemExit) as exit_info:
        Huginn.main()
    assert exit_info.value.code == code


def test_main_returns_normally_after_a_complete_run(tmp_path, monkeypatch):
    set_command_line(monkeypatch, tmp_path)
    monkeypatch.setattr(Huginn, "run", lambda config, known_path, candidates_path, rules, collected_path: stopped_result(None))
    Huginn.main()


def test_main_runs_the_whole_thing(tmp_path, monkeypatch, fake_dns):
    fake_dns.hits["api.example.com"] = "192.0.2.1"
    set_command_line(monkeypatch, tmp_path)
    Huginn.main()
    assert [d["name"] for d in read_resolved(tmp_path)["resolved"]] == ["api.example.com"]


# --- running Huginn as a command ---
# A separate process, like a terminal (`python -m Huginn`, which is what the `huginn` command runs too). No names are
# resolved here: the fake DNS doesn't exist in that process (and run_module keeps it from sending anything), so these only
# use --help and a missing-arguments error.

def run_command(tmp_path, *arguments):
    return run_module("Huginn", *arguments, cwd=tmp_path)


def test_command_help(tmp_path):
    result = run_command(tmp_path, "--help")
    assert result.returncode == 0
    assert result.stdout.startswith("usage: huginn ")
    assert "--candidates" in result.stdout and "--resolver-rate" in result.stdout


def test_command_without_names_fails(tmp_path):
    # only a wildcard in the scope: with an exact host there would be something to resolve
    result = run_command(tmp_path, "--scope", "*.example.com", "--resolved-path", str(tmp_path / "resolved.json"))
    assert result.returncode == 2 and "Traceback" not in result.stderr
    assert "--known FILE, --collected FILE or --candidates FILE, or a scope with exact hosts" in result.stderr
    assert not (tmp_path / "resolved.json").exists()


# --- the network check (Skuld step W2) ---

def tampered(monkeypatch):
    async def ask(gate, server, name, rtype):
        return ["192.0.2.99"]           # everything answers, from an address that is no provider's
    monkeypatch.setattr(BifrostNetworkCheck, "ask", ask)


def test_on_a_network_that_tampers_with_dns_nothing_is_asked_or_written(tmp_path, monkeypatch, fake_dns, capsys):
    tampered(monkeypatch)
    resolvers = write_lines(tmp_path / "resolvers.txt", ["192.0.2.1"])
    monkeypatch.setattr(HuginnResolver, "_prepare_pool", None)      # not even the canary checks: calling this would crash
    argv = ["huginn", "--scope", "www.example.com", "--resolved-path", str(tmp_path / "resolved.json")]
    monkeypatch.setattr(sys, "argv", [*argv, "--resolvers-path", str(resolvers)])
    with pytest.raises(SystemExit) as exit_info:
        Huginn.main()
    err = capsys.readouterr().err
    assert exit_info.value.code == 4 and "huginn: error: this network can't be used: " in err and "Traceback" not in err
    assert fake_dns.asked == [] and not (tmp_path / "resolved.json").exists()


@pytest.mark.parametrize("how", ["without a resolver list", "turned off"])
def test_the_network_isnt_checked_when_it_doesnt_matter_or_when_told_not_to(tmp_path, monkeypatch, fake_dns, how):
    tampered(monkeypatch)
    settings = {}
    if how == "turned off":
        settings = {"resolvers_path": write_lines(tmp_path / "resolvers.txt", ["192.0.2.1"]), "network_check": False}

        async def no_pool(self, *args):
            pass
        monkeypatch.setattr(HuginnResolver, "_prepare_pool", no_pool)
    Huginn.run(make_config(tmp_path, scope=["www.example.com"], **settings))
    assert fake_dns.asked == ["www.example.com"]


# --- the gate (Bifrost) ---

TARGET = '''rules_checked = 2026-12-22
[scope]
include = ["*.example.com"]
[rules]
allowed = ["dns"]
[rules.rate_limits]
dns = 40
'''


def test_the_targets_rules_reach_the_gate_of_the_run_which_is_closed_at_the_end(tmp_path, monkeypatch):
    seen = []
    real = HuginnResolver.resolve_all

    def looking(self, *args, **kwargs):
        seen.append((self.gate, self.gate.rules, self.gate.limits["dns"].interval, self.gate.record.path))
        self.gate.sending("www.example.com")
        return real(self, *args, **kwargs)
    monkeypatch.setattr(HuginnResolver, "resolve_all", looking)
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "target.toml").write_text(TARGET)
    known = write_lines(tmp_path / "known.txt", ["www.example.com"])
    monkeypatch.setattr("sys.argv", ["huginn", "--known", str(known), "--target", str(tmp_path / "acme" / "target.toml"), "--resolved-path", str(tmp_path / "r.json"), "-s"])
    Huginn.main()
    gate, rules, interval, path = seen[0]
    assert (rules.target, rules.allowed, interval, path) == ("acme", {"dns"}, 1 / 40, tmp_path / "r.traffic.jsonl")
    assert gate.limits == {} and (tmp_path / "r.traffic.jsonl.gz").is_file()


def test_the_gate_warns_on_the_dashboard_during_a_run_and_on_the_console_around_it(tmp_path, monkeypatch, capsys):
    warned = []

    async def look(self, *args):
        self.gate.warn("warning: from the gate")
        warned.append(self.gate.warn.__self__ is self.display)
        return await real(self, *args)
    real = HuginnResolver._run_phases
    monkeypatch.setattr(HuginnResolver, "_run_phases", look)
    resolver = HuginnResolver(make_config(tmp_path, silent=True))
    before = resolver.gate.warn
    resolver.resolve_all(["a.example.com"])
    assert warned == [True] and resolver.gate.warn is before and "warning: from the gate" in capsys.readouterr().err


def test_the_network_check_goes_through_the_gate_of_the_run(tmp_path, monkeypatch):
    asked = []

    async def ask(gate, server, name, rtype):
        asked.append(gate)
        return ["192.0.2.99"]
    monkeypatch.setattr(BifrostNetworkCheck, "ask", ask)
    resolver = HuginnResolver(make_config(tmp_path, silent=True, resolvers_path=write_lines(tmp_path / "resolvers.txt", ["192.0.2.1"])))
    with pytest.raises(BifrostNetworkCheck.NetworkUnusable):
        resolver.resolve_all(["a.example.com"])
    assert asked and all(gate is resolver.gate for gate in asked)


def test_names_from_outside_sources_have_a_file_of_their_own(tmp_path, fake_dns, capsys):
    fake_dns.hits["api.example.com"] = fake_dns.hits["www.example.com"] = "192.0.2.1"
    result = Huginn.run(make_config(tmp_path), known_path=write_lines(tmp_path / "k.txt", ["www.example.com"]),
                        collected_path=write_lines(tmp_path / "v.txt", ["www.example.com", "api.example.com", "old.example.com", "x.example.org"]))
    assert {d.name: d.source for d in result.resolved} == {"www.example.com": NameSource.INPUT, "api.example.com": NameSource.COLLECTED}
    assert "old.example.com" in result.gone and "Skipped 1 collected names" in capsys.readouterr().err


def test_a_file_of_collected_names_that_isnt_there_is_a_mistake(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["huginn", "--collected", str(tmp_path / "nope.txt"), "--scope", "*.example.com"])
    with pytest.raises(SystemExit) as exit_info:
        Huginn.main()
    assert exit_info.value.code == 2 and "nope.txt" in capsys.readouterr().err
