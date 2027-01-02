from datetime import datetime
import asyncio
import json
import pytest
from Mimir.MimirQuery import MimirQuery, NeedsRebuild
from Mimir.MimirSchema import open_db
from Mimir.tests.helpers import collected_json, found_by, mention, mentions_json, technologies_json, text, web_json
from Skuld import SkuldInputs, SkuldModules, SkuldRunner
from Skuld.SkuldFolders import rescue
from Skuld.SkuldPipeline import STEPS
from Skuld.SkuldRunner import PipelineRun
from Skuld.tests.conftest import checked, found


def run(plan, pipeline="check", on_event=None, during=None, test=False):
    # during(run, step, event): called for every event, e.g. to stop at one
    async def go():
        going = PipelineRun(plan, plan.pipelines[pipeline], test=test)

        def heard(step, event):
            if on_event is not None:
                on_event(step, event)
            if during is not None:
                during(going, step, event)
        going.on_event = heard
        return await going.run()
    return asyncio.run(go())


def outcomes(result):
    return [(step.step, step.outcome) for step in result.steps]


def folders(plan, where):
    path = plan.folder / where
    return sorted(p.name for p in path.iterdir()) if path.exists() else []


def store_runs(world, target="acme"):
    with MimirQuery(world.db) as store:
        return store.runs(target)


# --- a run where all goes well ---

def test_a_whole_pipeline_ends_up_in_the_store(world):
    plan = world.target()
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked()})
    result = run(plan)
    assert (result.outcome, outcomes(result)) == ("done", [("huginn", "done"), ("charon", "done")])
    assert folders(plan, "runs") == ["20261224-100000-resolved", "20261224-100500-takeover"] and folders(plan, "failed") == []
    assert len(store_runs(world)) == 2
    huginn, charon = world.calls()
    assert huginn["known"] == ["www.example.com"]
    # Charon read the fresh run where it now stands, so the store can link the two
    assert charon["arguments"][0] == str(result.steps[0].folder / "resolved.json") and not result.steps[1].from_store
    assert "from_store" not in charon["input"]


def test_a_step_gets_its_target_settings_and_files(world):
    plan = world.target(pipelines='[pipelines.big]\nevery = "7d"\nsteps = ["proteus"]\n[pipelines.big.proteus]\nresolver_rate = 7\n')
    world.modules(Proteus={"writes": found("www.example.com")})
    run(plan, "big")
    (call,) = world.calls()
    assert call["settings"] == {"resolver_rate": 7, "gen_domains_path": None, "resolve": True}
    assert call["arguments"][1:3] == ["--target", str(plan.folder / "target.toml")] and call["arguments"][-2:] == ["--output", "events"]


def test_everything_a_step_said_is_kept_with_the_run(world):
    plan = world.target()
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked()})
    heard = []
    result = run(plan, on_event=lambda step, event: heard.append((step, event["event"])))
    log = (result.steps[0].folder / "events.jsonl").read_text().splitlines()
    assert [json.loads(line)["event"] for line in log if line.startswith("{")] == ["start", "progress"] and "not an event" in log
    assert heard[:4] == [("huginn", "step"), ("huginn", "start"), ("huginn", "progress"), ("huginn", "step_end")]
    assert not (result.steps[0].folder / "stderr.txt").exists()


def test_known_names_are_the_file_and_everything_the_store_has_seen(world):
    plan = world.target()
    world.modules(Huginn={"writes": found("www.example.com", "new.example.com", gone=["never.example.com"])}, Charon={"writes": checked()})
    run(plan)
    world.modules(Huginn={"writes": found("www.example.com", at="2026-12-24T16:00:00Z", gone=["new.example.com"])}, Charon={"writes": checked(at="2026-12-24T16:05:00Z")})
    run(plan)
    run(plan)
    assert [call["known"] for call in world.calls() if call["module"] == "Huginn"] == [
        ["www.example.com"], ["new.example.com", "www.example.com"], ["new.example.com", "www.example.com"]]     # gone may come back


# --- a step that fails takes out its own part only ---

def test_after_a_crash_the_next_step_works_with_what_the_store_last_knew(world):
    plan = world.target()
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked()})
    run(plan)
    late = checked(at="2026-12-24T16:05:00Z")
    late["input"]["from_store"] = True
    world.modules(Huginn={"code": 1, "stderr": "Traceback (most recent call last):\nKeyError: 'x'"}, Charon={"writes": late})
    result = run(plan)
    assert (result.outcome, outcomes(result)) == ("failed", [("huginn", "crashed"), ("charon", "done")])
    assert result.steps[0].message == "KeyError: 'x'" and result.steps[1].from_store
    assert world.calls()[-1]["input"]["from_store"] is True and [d["name"] for d in world.calls()[-1]["input"]["resolved"]] == ["www.example.com"]
    (kept,) = folders(plan, "failed")
    assert kept.endswith("-check-huginn") and "KeyError" in (plan.folder / "failed" / kept / "stderr.txt").read_text()
    assert len(store_runs(world)) == 3


def test_what_a_crash_left_behind_isnt_trusted(world):
    plan = world.target()
    world.modules(Huginn={"code": 1, "writes": found("www.example.com")})
    result = run(plan)
    assert outcomes(result) == [("huginn", "crashed"), ("charon", "skipped")]
    assert (result.steps[0].folder / "resolved.json").exists() and folders(plan, "runs") == []


def test_two_failures_at_the_same_moment_are_both_kept(world):
    plan = world.target()
    world.modules(Huginn={"code": 1, "stderr": "first"})
    moment = datetime(2026, 12, 24, 12, 0, 0)
    for _ in range(2):
        asyncio.run(PipelineRun(plan, plan.pipelines["check"], now=lambda: moment).run())
    assert folders(plan, "failed") == ["20261224-120000-check-huginn", "20261224-120000-check-huginn-2"]


def test_with_nothing_in_the_store_either_the_next_step_is_skipped(world):
    plan = world.target()
    world.modules(Huginn={"code": 1})
    result = run(plan)
    assert outcomes(result) == [("huginn", "crashed"), ("charon", "skipped")] and "nothing for it to read" in result.steps[1].message
    assert [call["module"] for call in world.calls()] == ["Huginn"] and folders(plan, "runs") == []


def test_a_stalled_run_is_imported_and_the_next_step_gets_it_with_what_was_known_before(world):
    plan = world.target()
    world.modules(Huginn={"writes": found("www.example.com", "old.example.com")}, Charon={"writes": checked()})
    run(plan)
    half = found("new.example.com", at="2026-12-24T16:00:00Z", complete=False, stop_reason="stalled", unchecked=2)
    world.modules(Huginn={"code": 3, "writes": half, "warning": "no answers for 60 seconds"}, Charon={"writes": checked(at="2026-12-24T16:05:00Z")})
    result = run(plan)
    assert outcomes(result) == [("huginn", "stalled"), ("charon", "done")] and result.steps[0].message == "no answers for 60 seconds"
    assert [d["name"] for d in world.calls()[-1]["input"]["resolved"]] == ["new.example.com", "old.example.com", "www.example.com"]


def test_wrong_settings_are_told_in_the_modules_own_words(world):
    plan = world.target(pipelines='[pipelines.check]\nevery = "6h"\nsteps = ["huginn"]\n')
    world.modules(Huginn={"code": 2, "stderr": "usage: huginn\nhuginn: error: unknown setting resolver_rat"})
    result = run(plan)
    assert outcomes(result) == [("huginn", "wrong settings")] and result.steps[0].message == "huginn: error: unknown setting resolver_rat"


def test_a_result_the_store_refuses_is_kept_apart(world):
    plan = world.target()
    world.modules(Huginn={"writes": found("www.example.org")})
    result = run(plan)
    assert outcomes(result)[0] == ("huginn", "not imported") and "outside acme's scope" in result.steps[0].message
    assert (result.steps[0].folder / "resolved.json").exists() and result.steps[0].folder.parent.name == "failed"


def test_done_without_a_file_isnt_done(world):
    plan = world.target()
    world.modules(Huginn={"code": 0})
    assert run(plan).steps[0].message == "it said it was done, but left no resolved.json"


def test_an_unusable_network_ends_the_whole_pipeline(world):
    plan = world.target()
    world.modules(Huginn={"code": 4, "warning": "huginn: error: this network can't be used: no internet"})
    result = run(plan)
    assert (result.outcome, outcomes(result)) == ("network", [("huginn", "network")]) and "no internet" in result.steps[0].message


# --- Argus, the real one: it works with what the other steps brought into the store ---

WITH_ARGUS = '[pipelines.check]\nevery = "6h"\nsteps = ["huginn", "charon", "argus"]\n'


def report_of(result):
    return json.loads((result.steps[-1].folder / "changes.json").read_text())


def test_argus_reports_what_the_steps_before_it_found(world):
    plan = world.target(pipelines=WITH_ARGUS)
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked()})
    first = run(plan)
    assert outcomes(first) == [("huginn", "done"), ("charon", "done"), ("argus", "done")] and report_of(first)["first_report"]
    world.modules(Huginn={"writes": found("www.example.com", "new.example.com", at="2026-12-24T16:00:00Z")}, Charon={"writes": checked(at="2026-12-24T16:05:00Z")})
    second = report_of(run(plan))
    assert [(one["kind"], one["name"]) for one in second["changes"]] == [("first_seen", "new.example.com")]
    assert second["runs"] == ["20261224-160000-resolved", "20261224-160500-takeover"]
    # the report is in the store as a run of its own, and is what the next one goes on from
    assert [run.format for run in store_runs(world)].count("changes") == 2


def test_after_a_failed_step_argus_still_reports_what_did_come_in(world):
    plan = world.target(pipelines=WITH_ARGUS)
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"code": 1})
    result = run(plan)
    assert outcomes(result) == [("huginn", "done"), ("charon", "crashed"), ("argus", "done")] and report_of(result)["runs"] == ["20261224-100000-resolved"]


def test_with_an_empty_store_argus_has_nothing_to_look_at(world):
    plan = world.target(pipelines=WITH_ARGUS)
    world.modules(Huginn={"code": 1})
    result = run(plan)
    assert outcomes(result) == [("huginn", "crashed"), ("charon", "skipped"), ("argus", "skipped")] and "nothing in the store yet" in result.steps[-1].message
    # a store with only another target in it is just as empty
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked()})
    run(world.target("beta"))
    world.modules(Huginn={"code": 1})
    assert outcomes(run(plan))[-1] == ("argus", "skipped")


def test_a_test_run_leaves_argus_out(world):
    # its results aren't in the store, so there is nothing to compare; the run is no less done for it
    plan = world.target(pipelines=WITH_ARGUS)
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked()})
    result = run(plan, test=True)
    assert (result.outcome, outcomes(result)) == ("done", [("huginn", "done"), ("charon", "done")])


def test_a_test_that_was_told_to_stop_after_its_last_step_is_done(world):
    plan = world.target(pipelines=WITH_ARGUS)
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked()})
    result = run(plan, test=True, during=lambda going, step, event: going.stop() if (step, event["event"]) == ("charon", "step_end") else None)
    assert result.outcome == "done"


# --- Vor: names from outside sources ---

WITH_VOR = '''[pipelines.collect]
every = "1d"
steps = ["vor", "huginn"]
[pipelines.full]
every = "7d"
steps = ["proteus"]
'''


def collected(*names, at="2026-12-24T09:00:00Z", **more):
    return collected_json(generated_at=at, names={name: [found_by()] for name in names}, **more)


def test_huginn_checks_what_vor_found_and_proteus_guesses_only_on_what_exists(world):
    plan = world.target(pipelines=WITH_VOR)
    world.modules(Vor={"writes": collected("real.example.com", "dead.example.com")}, Huginn={"writes": found("www.example.com", "real.example.com", gone=["dead.example.com"])},
                  Proteus={"writes": found("www.example.com", at="2026-12-24T11:00:00Z")})
    assert outcomes(run(plan, "collect")) == [("vor", "done"), ("huginn", "done")] and run(plan, "full").outcome == "done"
    vor, huginn, proteus = world.calls()
    assert vor["settings"] == {"names_path": None} and (vor["known"], vor["words"], vor["previous"]) == (None, None, None)
    assert (huginn["known"], huginn["collected"], huginn["words"]) == (["www.example.com"], ["dead.example.com", "real.example.com"], None)
    # the dead name only gives its words
    assert (proteus["known"], proteus["words"]) == (["real.example.com", "www.example.com"], ["dead.example.com", "real.example.com"])


def test_a_module_that_guesses_gets_no_file_of_words_when_there_are_none(world):
    plan = world.target(pipelines=WITH_VOR)
    world.modules(Proteus={"writes": found("www.example.com")})
    run(plan, "full")
    assert "--words-path" not in world.calls()[0]["arguments"]


def test_vor_goes_on_from_its_own_last_file(world):
    plan = world.target(pipelines=WITH_VOR)
    world.modules(Vor={"writes": collected("a.example.com", continue_from={"certspotter": {"example.com": "1"}})}, Huginn={"writes": found("www.example.com")})
    run(plan, "collect")
    world.modules(Vor={"writes": collected("b.example.com", at="2026-12-25T09:00:00Z", continue_from={"certspotter": {"example.com": "2"}})}, Huginn={"writes": found("www.example.com", at="2026-12-25T10:00:00Z")})
    run(plan, "collect")
    run(plan, "collect")
    assert [call["previous"] and call["previous"]["continue_from"]["certspotter"]["example.com"] for call in world.calls() if call["module"] == "Vor"] == [None, "1", "2"]
    # the second file only had what was new; the names of the first still count
    assert world.calls()[3]["collected"] == ["a.example.com", "b.example.com"]


def test_a_last_file_that_is_gone_means_starting_over(world):
    plan = world.target(pipelines=WITH_VOR)
    world.modules(Vor={"writes": collected("a.example.com")}, Huginn={"writes": found("www.example.com")})
    result = run(plan, "collect")
    (result.steps[0].folder / "collected.json").unlink()
    run(plan, "collect")
    assert "--previous" not in world.calls()[2]["arguments"]


@pytest.mark.parametrize("code, outcome", [(1, "crashed"), (2, "wrong settings"), (3, "stalled")])
def test_without_new_names_huginn_goes_on_with_the_ones_there_are(world, code, outcome):
    # wrong settings: also a program that doesn't allow passive traffic
    plan = world.target(pipelines=WITH_VOR)
    world.modules(Vor={"code": code, "writes": collected(complete=False, stop_reason="stalled")} if code == 3 else {"code": code}, Huginn={"writes": found("www.example.com")})
    result = run(plan, "collect")
    assert outcomes(result) == [("vor", outcome), ("huginn", "done")] and result.outcome == "failed"
    assert world.calls()[-1]["known"] == ["www.example.com"] and world.calls()[-1]["collected"] is None


def test_in_a_test_vors_names_come_from_the_tests_own_file(world):
    plan = world.target(pipelines=WITH_VOR + '[pipelines.both]\nevery = "1d"\nsteps = ["vor", "proteus"]\n')
    world.modules(Vor={"writes": collected("old.example.com")}, Huginn={"writes": found("www.example.com")}, Proteus={"writes": found("www.example.com")})
    run(plan, "collect")
    world.modules(Vor={"writes": collected("new.example.com", at="2026-12-25T09:00:00Z")}, Huginn={"writes": found("www.example.com")}, Proteus={"writes": found("www.example.com")})
    run(plan, "collect", test=True)
    assert world.calls()[-1]["collected"] == ["new.example.com", "old.example.com"] and world.calls()[-1]["known"] == ["www.example.com"]
    run(plan, "both", test=True)
    assert world.calls()[-1]["words"] == ["new.example.com", "old.example.com"]
    world.modules(Vor={"code": 1, "writes": {"names": [{"name": "half.example.com"}]}}, Huginn={"writes": found("www.example.com")})
    run(plan, "collect", test=True)
    assert world.calls()[-1]["collected"] == ["old.example.com"]       # what a crash left behind isn't trusted


# --- Muninn: what answers over HTTP ---

def test_muninn_reads_the_fresh_names_and_its_certificate_names_go_to_huginn(world):
    plan = world.target(pipelines='[pipelines.web]\nevery = "1d"\nsteps = ["huginn", "muninn"]\n')
    world.modules(Huginn={"writes": found("www.example.com")}, Muninn={"writes": web_json(certificate_names=[("intranet.example.com", False, "2026-01-01", "2027-01-01")])})
    result = run(plan, "web")
    assert outcomes(result) == [("huginn", "done"), ("muninn", "done")]
    huginn, muninn = world.calls()
    assert muninn["arguments"][0] == str(result.steps[0].folder / "resolved.json") and [one["name"] for one in muninn["input"]["resolved"]] == ["www.example.com"]
    run(plan, "web")
    assert (world.calls()[2]["known"], world.calls()[2]["collected"]) == (["www.example.com"], ["intranet.example.com"])


SOFTWARE = '[pipelines.web]\nevery = "1d"\nsteps = ["huginn", "muninn", "kuebiko"]\n'


@pytest.mark.parametrize("code, outcome", [(0, "done"), (3, "stalled")])
def test_kuebiko_reads_what_muninn_found_also_when_that_stalled(world, code, outcome):
    plan = world.target(pipelines=SOFTWARE)
    world.modules(Huginn={"writes": found("www.example.com")}, Muninn={"code": code, "writes": web_json()}, Kuebiko={"writes": technologies_json()})
    result = run(plan, "web")
    assert outcomes(result) == [("huginn", "done"), ("muninn", outcome), ("kuebiko", "done")] and not result.steps[2].from_store
    kuebiko = world.calls()[-1]
    assert kuebiko["arguments"][0] == str(result.steps[1].folder / "web.json") and kuebiko["input"]["format"] == "web"
    assert [run.input_folder for run in store_runs(world) if run.format == "technologies"] == [result.steps[1].folder.name]


def test_without_a_web_file_kuebiko_has_nothing_to_read(world):
    # what the store knows is a resolved.json: handed over, it would be the wrong file
    plan = world.target(pipelines=SOFTWARE)
    world.modules(Huginn={"writes": found("www.example.com")}, Muninn={"code": 1}, Kuebiko={"writes": technologies_json()})
    result = run(plan, "web")
    assert outcomes(result) == [("huginn", "done"), ("muninn", "crashed"), ("kuebiko", "skipped")] and result.steps[2].message == "there is nothing for it to read: muninn made no web file"


def test_a_test_run_with_kuebiko(world):
    plan = world.target(pipelines=SOFTWARE)
    world.modules(Huginn={"writes": found("www.example.com")}, Muninn={"writes": web_json()}, Kuebiko={"writes": technologies_json()})
    assert outcomes(run(plan, "web", test=True)) == [("huginn", "done"), ("muninn", "done"), ("kuebiko", "done")] and not world.db.exists()


def test_without_a_fresh_file_muninn_asks_the_names_the_store_knows(world):
    plan = world.target(pipelines='[pipelines.web]\nevery = "1d"\nsteps = ["huginn", "muninn"]\n')
    world.modules(Huginn={"writes": found("www.example.com")}, Muninn={"writes": web_json()})
    run(plan, "web")
    world.modules(Huginn={"code": 1}, Muninn={"writes": web_json(generated_at="2026-12-25T12:00:00Z")})
    result = run(plan, "web")
    assert outcomes(result) == [("huginn", "crashed"), ("muninn", "done")] and result.steps[1].from_store and world.calls()[-1]["input"]["from_store"]


# --- a test run (decision TR1) ---

def test_a_test_run_leaves_the_store_and_the_runs_as_they_were(world):
    plan = world.target()
    world.modules(Huginn={"writes": found("old.example.com")}, Charon={"writes": checked()})
    run(plan)
    before = world.db.read_bytes(), folders(plan, "runs")
    world.modules(Huginn={"writes": found("new.example.com", at="2026-12-24T16:00:00Z")}, Charon={"writes": checked(at="2026-12-24T16:05:00Z")})
    result = run(plan, test=True)
    assert outcomes(result) == [("huginn", "done"), ("charon", "done")]
    assert (world.db.read_bytes(), folders(plan, "runs")) == before and folders(plan, "failed") == []
    huginn, charon = world.calls()[-2:]
    assert huginn["known"] == ["old.example.com", "www.example.com"]            # like a real run: the store's names too
    assert charon["arguments"][0] == str(result.steps[0].folder / "resolved.json") and not result.steps[1].from_store
    (test,) = folders(plan, "tests")
    assert test.endswith("-check") and folders(plan, f"tests/{test}") == ["charon", "huginn"]
    assert "events.jsonl" in folders(plan, f"tests/{test}/huginn")


def test_in_a_test_the_next_step_reads_a_stalled_run_itself(world):
    plan = world.target()
    half = found("www.example.com", complete=False, stop_reason="stalled", unchecked=2)
    world.modules(Huginn={"code": 3, "writes": half}, Charon={"writes": checked()})
    result = run(plan, test=True)
    assert outcomes(result) == [("huginn", "stalled"), ("charon", "done")] and world.calls()[-1]["input"]["complete"] is False


def test_in_a_test_a_crash_still_means_working_with_the_store(world):
    plan = world.target()
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked()})
    run(plan)
    world.modules(Huginn={"code": 1, "writes": found("wrong.example.com")}, Charon={"writes": checked()})
    result = run(plan, test=True)
    assert outcomes(result) == [("huginn", "crashed"), ("charon", "done")] and result.steps[1].from_store
    assert result.steps[0].folder.parent.parent.name == "tests" and len(store_runs(world)) == 2


def test_a_test_that_leaves_no_file_isnt_done(world):
    plan = world.target()
    world.modules(Huginn={"code": 0})
    assert outcomes(run(plan, test=True)) == [("huginn", "crashed"), ("charon", "skipped")]


# --- stopping ---

def stop_at(event_name):
    return lambda going, step, event: going.stop() if event["event"] == event_name else None


def test_stop_ends_the_step_cleanly_keeps_its_results_and_goes_no_further(world):
    plan = world.target()
    half = found("www.example.com", complete=False, stop_reason="interrupted", unchecked=1)
    world.modules(Huginn={"runs_until_stopped": True, "writes": half}, Charon={"writes": checked()})
    result = run(plan, during=stop_at("progress"))
    assert (result.outcome, outcomes(result)) == ("stopped", [("huginn", "stopped")])
    assert world.calls()[-1]["told"] == {"do": "stop"} and len(store_runs(world)) == 1


def test_stop_before_the_process_is_there_still_reaches_it(world):
    plan = world.target()
    world.modules(Huginn={"runs_until_stopped": True})
    result = run(plan, during=stop_at("step"))
    assert result.outcome == "stopped" and world.calls()[-1]["told"] == {"do": "stop"}


def test_a_step_that_wont_stop_is_ended_by_force(world, monkeypatch):
    monkeypatch.setattr(SkuldRunner, "STOP_PATIENCE", 0.2)
    plan = world.target()
    world.modules(Huginn={"ignores_everything": True})
    result = run(plan, during=stop_at("progress"))
    assert outcomes(result) == [("huginn", "crashed")] and result.outcome == "stopped"
    assert result.steps[0].seconds < 10         # the stand-in would go on for a minute


# --- the logic review of 2026-12-25 ---

def go(plan, pipeline="check", **settings):
    return asyncio.run(PipelineRun(plan, plan.pipelines[pipeline], **settings).run())


def test_a_step_that_gets_no_further_is_stopped_and_keeps_what_it_has(world):
    # it sent a sign of life every second, so it looked fine, and nothing else ever got a turn
    plan = world.target()
    world.modules(Huginn={"signs_of_life": "stuck", "writes": found("www.example.com", complete=False, stop_reason="interrupted")}, Charon={"writes": checked()})
    result = go(plan, stall_minutes=0.01)
    assert outcomes(result) == [("huginn", "stalled"), ("charon", "done")] and result.outcome == "failed"
    assert result.steps[0].message == "it got no further for 0.01 minutes, so it was stopped" and len(store_runs(world)) == 2


def test_a_slow_step_isnt_a_stuck_one(world):
    plan = world.target(pipelines='[pipelines.check]\nevery = "6h"\nsteps = ["huginn"]\n')
    world.modules(Huginn={"signs_of_life": "slow", "turns": 15, "writes": found("www.example.com")})
    assert outcomes(go(plan, stall_minutes=0.01)) == [("huginn", "done")]


def test_a_stuck_step_that_doesnt_listen_is_ended_by_force(world, monkeypatch):
    monkeypatch.setattr(SkuldRunner, "STOP_PATIENCE", 0.2)
    plan = world.target(pipelines='[pipelines.check]\nevery = "6h"\nsteps = ["huginn"]\n')
    world.modules(Huginn={"ignores_everything": True})
    result = go(plan, stall_minutes=0.005)
    assert outcomes(result) == [("huginn", "crashed")] and "got no further" in result.steps[0].message


def test_a_step_whose_log_cant_be_written_doesnt_go_on_without_us(world, monkeypatch):
    plan = world.target()
    world.modules(Huginn={"signs_of_life": "slow"})
    started = []
    real = asyncio.create_subprocess_exec

    async def starting(*command, **settings):
        started.append(await real(*command, **settings))
        return started[-1]
    monkeypatch.setattr(asyncio, "create_subprocess_exec", starting)

    def full_disk(step, event):
        if event.get("event") == "progress":
            raise OSError("no space left on device")
    with pytest.raises(OSError):
        run(plan, on_event=full_disk)
    assert [process.returncode is not None for process in started] == [True]


def test_a_job_goes_on_after_the_steps_it_finished(world):
    plan = world.target()
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"code": 4})
    first = run(plan)
    assert outcomes(first) == [("huginn", "done"), ("charon", "network")]
    world.modules(Charon={"writes": checked()})
    second = go(plan, done=first.steps[:1])
    assert outcomes(second) == [("huginn", "done"), ("charon", "done")] and [call["module"] for call in world.calls()] == ["Huginn", "Charon", "Charon"]
    assert not second.steps[1].from_store and second.outcome == "done"


def test_a_test_run_goes_on_in_its_own_folder(world):
    plan = world.target()
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"code": 4})
    first = run(plan, test=True)
    world.modules(Charon={"writes": checked()})
    second = go(plan, test=True, done=first.steps[:1])
    assert second.steps[1].folder.parent == first.steps[0].folder.parent and len(folders(plan, "tests")) == 1


def test_a_store_that_needs_a_rebuild_isnt_an_empty_one(world):
    # every known name would be gone from the run, and whatever it found couldn't be kept
    plan = world.target()
    conn = open_db(world.db)
    conn.execute("PRAGMA user_version = 1")
    conn.close()
    for ask in (PipelineRun(plan, plan.pipelines["check"]).inputs.known_names, PipelineRun(plan, plan.pipelines["check"]).inputs.collected_names, lambda: asyncio.run(PipelineRun(plan, plan.pipelines["check"]).inputs.source(STEPS["argus"], plan.folder)),
                lambda: PipelineRun(plan, plan.pipelines["check"]).inputs.last_file("collected")):
        with pytest.raises(NeedsRebuild):
            ask()
    assert "mimir rebuild" in SkuldInputs.store_problem()


def test_a_config_file_that_isnt_json_says_which(tmp_path, monkeypatch):
    monkeypatch.setattr(SkuldModules, "REPO_ROOT", tmp_path)
    (tmp_path / "Huginn").mkdir()
    (tmp_path / "Huginn" / "huginn_config.json").write_text("{,}")
    with pytest.raises(ValueError, match="huginn_config.json isn't valid JSON"):
        SkuldModules.own_settings(STEPS["huginn"])


def test_a_test_that_goes_on_after_a_skipped_step(world):
    plan = world.target()
    result = PipelineRun(plan, plan.pipelines["check"], test=True, done=[SkuldRunner.StepResult("huginn", "skipped")])
    assert result.test_folder is None


# --- a step that reads what was kept (Seshat) ---

READING = '[pipelines.read]\nevery = "1d"\nsteps = ["huginn", "muninn", "seshat"]\n'
MENTIONS = mentions_json(texts=[text(mentions=[mention("https://new.example.com/")])])


def test_what_was_read_is_marked_once_it_is_in_the_store(world):
    plan = world.target(pipelines=READING)
    world.modules(Huginn={"writes": found("www.example.com")}, Muninn={"writes": web_json()}, Seshat={"writes": MENTIONS})
    result = run(plan, "read")
    assert outcomes(result) == [("huginn", "done"), ("muninn", "done"), ("seshat", "done")]
    *_, read, mark = world.calls()
    # it reads the target's copies and no file, and marks nothing by itself
    assert read["arguments"][:2] == ["--target", str(plan.folder / "target.toml")] and read["settings"] == {"mark": False}
    assert mark == {"module": "Seshat", "arguments": ["mark", "--target", str(plan.folder / "target.toml"), str(result.steps[2].folder / "mentions.json")], "there": True}
    # and the names it found are looked up by the next run
    run(plan, "read")
    assert [call["collected"] for call in world.calls() if call["module"] == "Huginn"][-1] == ["new.example.com"]


def test_what_isnt_in_the_store_isnt_marked(world):
    plan = world.target(pipelines=READING)
    wrong = mentions_json(texts=[text("https://www.example.org/")])         # of another target, so Mimir refuses it
    world.modules(Huginn={"writes": found("www.example.com")}, Muninn={"writes": web_json()}, Seshat={"writes": wrong})
    assert outcomes(run(plan, "read"))[2] == ("seshat", "not imported")
    world.modules(Huginn={"writes": found("www.example.com", at="2026-12-24T12:00:00Z")}, Muninn={"writes": web_json()}, Seshat={"writes": MENTIONS})
    assert outcomes(run(plan, "read", test=True))[2] == ("seshat", "done")
    assert not any(call["arguments"][0] == "mark" for call in world.calls())


def test_marking_that_goes_wrong_is_no_failure(world):
    plan = world.target(pipelines=READING)
    world.modules(**{"Huginn": {"writes": found("www.example.com")}, "Muninn": {"writes": web_json()}, "Seshat": {"writes": MENTIONS}, "Seshat mark": 1})
    assert run(plan, "read").outcome == "done"


def test_a_stopped_reader_is_marked_too_and_so_is_one_that_was_rescued(world):
    plan = world.target(pipelines=READING)
    world.modules(Huginn={"writes": found("www.example.com")}, Muninn={"writes": web_json()}, Seshat={"writes": MENTIONS, "code": 130})
    assert outcomes(run(plan, "read"))[2] == ("seshat", "stopped") and world.calls()[-1]["arguments"][0] == "mark"
    left = plan.folder / "runs" / ".20261225-100000-read-seshat"
    left.mkdir()
    (left / "mentions.json").write_text(json.dumps(MENTIONS | {"generated_at": "2026-12-25T10:00:00Z"}))
    [(said, now_at)] = asyncio.run(rescue(plan))
    assert "brought in" in said and world.calls()[-1]["arguments"][-1] == str(now_at / "mentions.json")
