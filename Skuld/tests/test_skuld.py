import io
import json
import sys
import pytest
from Mimir.tests.helpers import change, changes_json, finding, technologies_json, web_json
from datetime import timedelta
from Skuld import Skuld, SkuldRunner
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldQueue import SkuldQueue, next_due
from Skuld.SkuldSignatures import SignatureLists
from Skuld.tests.conftest import TARGET, checked, found
from tests.separate_process import run_module


def main(monkeypatch, *arguments):
    monkeypatch.setattr(sys, "argv", ["skuld", *arguments])
    with pytest.raises(SystemExit) as exit_info:
        Skuld.main()
    return exit_info.value.code


def test_add_makes_the_file_that_run_needs(world, monkeypatch, capsys):
    folder = world.targets / "acme"
    folder.mkdir(parents=True)
    (folder / "target.toml").write_text(TARGET)
    assert main(monkeypatch, "run", "acme", "check") == 2 and "skuld add acme" in capsys.readouterr().err
    assert main(monkeypatch, "add", "acme") == 0 and (folder / "pipeline.toml").exists()
    assert main(monkeypatch, "add", "acme") == 2 and "already exists" in capsys.readouterr().err


def test_run_follows_the_steps_and_sums_them_up(world, monkeypatch, capsys):
    world.target()
    world.modules(Huginn={"writes": found("www.example.com"), "warning": "slow resolver"}, Charon={"writes": checked()})
    assert main(monkeypatch, "run", "acme", "check") == 0
    said = capsys.readouterr()
    assert "acme check: done" in said.out and "huginn: slow resolver" in said.err and "huginn: resolving 5/10" in said.err


@pytest.mark.parametrize("code, expected", [(1, 1), (4, 4), (130, 130)])
def test_the_exit_code_says_how_it_went(world, monkeypatch, code, expected):
    world.target()
    world.modules(Huginn={"code": code})
    assert main(monkeypatch, "run", "acme", "check") == expected


@pytest.mark.parametrize("arguments, message", [
    (("run", "nope", "check"), "no target file"),
    (("run", "acme", "nightly"), "no pipeline called 'nightly'; it has check, full"),
    (("run", "../acme", "check"), "isn't a target's name"),
    (("add", "nope"), "no target file"),
])
def test_what_isnt_there_is_said(world, monkeypatch, capsys, arguments, message):
    world.target()
    assert main(monkeypatch, *arguments) == 2 and message in capsys.readouterr().err


@pytest.mark.parametrize("result, said", [((True, "recog: new"), "signatures: recog: new"), ((False, "no answer"), "couldn't be updated: no answer; the old ones are still used"), ((True, ""), None)])
def test_a_run_by_hand_updates_the_signatures_as_well(world, monkeypatch, capsys, result, said):
    # Kuebiko's decision TC7; and whatever came of it, the run goes on
    async def refresh(self, pipeline):
        return result
    monkeypatch.setattr(SignatureLists, "refresh", refresh)
    world.target(pipelines='[pipelines.web]\nevery = "1d"\nsteps = ["huginn", "muninn", "kuebiko"]\n[pipelines.check]\nevery = "1d"\nsteps = ["huginn"]\n')
    world.modules(Huginn={"writes": found("www.example.com")}, Muninn={"writes": web_json()}, Kuebiko={"writes": technologies_json()})
    assert main(monkeypatch, "--signatures-update", "run", "acme", "web") == 0
    heard = capsys.readouterr().err
    assert (said in heard) if said else ("signatures" not in heard)
    world.modules(Huginn={"writes": found("www.example.com", at="2026-12-25T10:00:00Z")})
    assert main(monkeypatch, "--signatures-update", "run", "acme", "check") == 0 and "signatures" not in capsys.readouterr().err


def test_python_m_skuld_starts_it(tmp_path):
    done = run_module("Skuld", "--help", cwd=tmp_path)
    assert done.returncode == 0 and "orchestrator" in done.stdout


# --- the logic review of 2026-12-25: a report in the store counts as told, so somebody has to see it ---

WITH_ARGUS = '[pipelines.check]\nevery = "6h"\nsteps = ["huginn", "charon", "argus"]\n'


def test_a_run_by_hand_says_what_the_service_would_show_on_the_desktop(world, monkeypatch, capsys):
    world.target(pipelines=WITH_ARGUS)
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked(findings=[finding(verdict="claimable")])})
    main(monkeypatch, "run", "acme", "check")
    assert "acme: 1 claimable\n  takeover: old.example.com claimable" in capsys.readouterr().err


def test_a_report_nobody_saw_is_told_when_it_is_brought_in(world, monkeypatch, capsys):
    # Skuld was killed while Argus wrote it
    plan = world.target(pipelines='[pipelines.check]\nevery = "6h"\nsteps = ["huginn"]\n')
    folder = plan.folder / "runs" / ".20261224-100000-check-argus"
    folder.mkdir(parents=True)
    (folder / "changes.json").write_text(json.dumps(changes_json(changes=[change()]) | {"message": {"title": "acme: 1 gone", "text": "gone: www.example.com", "urgent": False}}))
    world.modules(Huginn={"writes": found("www.example.com")})
    main(monkeypatch, "run", "acme", "check")
    assert "acme: 1 gone\n  gone: www.example.com" in capsys.readouterr().err


@pytest.mark.parametrize("code, again", [(2, False), (1, True)])
def test_wrong_settings_in_a_run_by_hand_arent_tried_again_by_the_service_either(world, monkeypatch, code, again):
    world.target(pipelines='[pipelines.check]\nevery = "6h"\nsteps = ["huginn"]\n')
    world.modules(Huginn={"code": code})
    main(monkeypatch, "run", "acme", "check")
    last = SkuldQueue(SkuldConfig.from_json().db_path).last("acme", "check")
    assert (last.state, next_due(last, timedelta(hours=6), timedelta(hours=1))[1]) == ("failed", again)


# --- the review of 2026-12-26: a run by hand that breaks down ---

def test_a_run_by_hand_that_breaks_down_is_over_and_says_why(world, monkeypatch, tmp_path, capsys):
    # its job stayed "running": the next Skuld called that cut off, and ran it again at once
    plan = world.target()
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked()})
    real = SkuldRunner.own_settings
    monkeypatch.setattr(SkuldRunner, "own_settings", lambda step: real(step) if step.module != "Charon" else (_ for _ in ()).throw(ValueError("charon_config.json isn't valid JSON")))
    assert main(monkeypatch, "run", "acme", "check") == 1
    assert "acme check: failed in Skuld itself: ValueError: charon_config.json isn't valid JSON" in capsys.readouterr().err
    queue = SkuldQueue(tmp_path / "skuld.db")
    (job,) = queue.history()
    assert (job.state, job.message) == ("failed", "Skuld itself: ValueError: charon_config.json isn't valid JSON") and queue.cut_off(job.ended_at) == []
    queue.close()
    assert not [folder.name for folder in (plan.folder / "runs").iterdir() if folder.name.startswith(".")]       # what the step left is out of the way


def test_what_a_module_said_does_nothing_to_the_terminal(world, monkeypatch, capsys):
    world.target()
    world.modules(Huginn={"writes": found("www.example.com"), "warning": "odd \x1b[2Janswer"}, Charon={"code": 1, "stderr": "broken \x1b[2J"})
    main(monkeypatch, "run", "acme", "check")
    main(monkeypatch, "log")
    said = capsys.readouterr()
    assert "\x1b" not in said.err + said.out and "odd [2Janswer" in said.err and "broken" in said.out


# --- the dashboard (decisions SD1 to SD5) ---

class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.mark.parametrize("piped", [False, True])
def test_in_a_terminal_a_run_is_a_dashboard_and_nothing_is_said_twice(world, monkeypatch, piped):
    world.target()
    world.modules(Huginn={"writes": found("www.example.com"), "warning": "slow resolver"}, Charon={"writes": checked()})
    err, out = Terminal(), io.StringIO() if piped else Terminal()
    monkeypatch.setattr(sys, "stderr", err)
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setenv("COLUMNS", "200")
    assert main(monkeypatch, "run", "acme", "check") == 0
    assert "acme check: done in 0m0" in err.getvalue() and "huginn: slow resolver" in err.getvalue() and "✔" in err.getvalue() and "huginn: started" not in err.getvalue()
    assert ("acme check: done\n  huginn: done in" in out.getvalue()) is piped and (piped or out.getvalue() == "")


def test_a_test_in_a_terminal_still_says_how_to_keep_it(world, monkeypatch):
    world.target()
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked()})
    out, err = Terminal(), Terminal()
    monkeypatch.setattr(sys, "stderr", err)
    monkeypatch.setattr(sys, "stdout", out)
    assert main(monkeypatch, "run", "acme", "check", "--test") == 0
    assert out.getvalue().startswith("a test: nothing went into the store") and "mimir import" in out.getvalue() and "acme check (test): done" in err.getvalue()


@pytest.mark.parametrize("flags, expected", [((), None), (("-v",), None), (("-vv",), 2)])
def test_what_only_vv_shows_is_asked_of_the_modules(world, monkeypatch, flags, expected):
    world.target()
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked()})
    assert main(monkeypatch, *flags, "--no-network-check", "run", "acme", "check") == 0
    assert [call["settings"].get("verbose") for call in world.calls()] == [expected] * 2 and world.calls()[0]["settings"]["network_check"] is False


def test_what_a_pipeline_sets_itself_wins(world, monkeypatch):
    world.target(pipelines='[pipelines.check]\nevery = "6h"\nsteps = ["huginn"]\n[pipelines.check.huginn]\nverbose = 1\nnetwork_check = true\n')
    world.modules(Huginn={"writes": found("www.example.com")})
    assert main(monkeypatch, "-vv", "--no-network-check", "run", "acme", "check") == 0
    assert (world.calls()[0]["settings"]["verbose"], world.calls()[0]["settings"]["network_check"]) == (1, True)
