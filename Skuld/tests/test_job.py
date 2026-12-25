# What the service and `skuld run` share. How each of them uses it is in test_service.py and test_skuld.py
import asyncio
from datetime import datetime, timezone
import pytest
from Skuld import SkuldJob
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldJob import Lists, carry_out
from Skuld.SkuldPipeline import parse_pipeline
from Skuld.SkuldQueue import SkuldQueue
from Skuld.SkuldRunner import PipelineResult, StepResult

NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)


class Going:
    def __init__(self, *steps, cut_short=False, error=None):
        self.result, self.error = PipelineResult("acme", "check", [StepResult(*step) for step in steps], cut_short), error

    async def run(self):
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture
def queue(tmp_path):
    queue = SkuldQueue(tmp_path / "skuld.db")
    yield queue
    queue.close()


def end(queue, going, **how):
    job = queue.add("acme", "check", NOW)
    queue.start(job.id, NOW)
    return asyncio.run(carry_out(job, going, queue, lambda: NOW, **how)), queue.job(job.id)


@pytest.mark.parametrize("going, state, why", [
    (Going(("huginn", "done"), ("charon", "done")), "done", ""), (Going(("huginn", "stalled", "slow"), ("charon", "crashed", "oh"), ("argus", "done")), "failed", "huginn stalled: slow; charon crashed: oh"),
    (Going(("huginn", "stopped"), cut_short=True), "stopped", "huginn stopped"), (Going(("huginn", "network", "no internet")), "failed", "huginn network: no internet"),
])
def test_how_a_job_ends(queue, going, state, why):
    ended, job = end(queue, going)
    assert (ended.state, ended.why, ended.result) == (state, why, going.result) and (job.state, job.message) == (state, why)
    assert [step["step"] for step in job.steps] == [step.step for step in going.result.steps] and not job.retry


def test_wrong_settings_get_no_second_try(queue):
    assert end(queue, Going(("huginn", "wrong settings")))[1].retry


def test_a_stop_because_skuld_ends_isnt_a_stop_of_the_job(queue):
    assert end(queue, Going(("huginn", "stopped"), cut_short=True), cut_short=lambda: True)[1].state == "interrupted"
    assert end(queue, Going(("huginn", "done")), cut_short=lambda: True)[1].state == "done"


def test_a_job_that_is_put_back_isnt_over(queue):
    asked = []
    ended, job = end(queue, Going(("huginn", "network", "x")), put_back=lambda result, why: asked.append((result.outcome, why)) or True)
    assert (ended.state, job.state) == (None, "running") and asked == [("network", "huginn network: x")]        # putting it back is up to who asked for that


@pytest.mark.parametrize("error", [ValueError("a bad file"), OSError("disk full")])
def test_a_job_that_breaks_down_is_over_too(queue, error):
    ended, job = end(queue, Going(error=error))
    assert (ended.state, ended.why, ended.result, ended.message) == ("failed", f"{type(error).__name__}: {error}", None, None) and (job.state, job.message) == ("failed", f"Skuld itself: {ended.why}")


def test_a_report_that_cant_be_read_doesnt_leave_the_job_running(queue, monkeypatch):
    monkeypatch.setattr(SkuldJob, "message_about", lambda result: 1 / 0)
    assert end(queue, Going(("huginn", "done")))[1].state == "failed"


# --- the lists ---

class Fake:
    # a resolver list, or the signatures
    def __init__(self, *answers, there=True, step="huginn"):
        self.step, self.answers, self.there, self.problem, self.asked = step, list(answers), there, None, 0

    def takers(self, pipeline):
        return [step for step in pipeline.steps if step == self.step]

    async def refresh(self, *_):
        self.asked += 1
        worked, said = self.answers.pop(0)
        self.problem = None if worked else said
        return worked, said


def ready(resolvers, signatures, times=1, steps=("huginn", "muninn", "kuebiko")):
    told, said = [], []
    lists = Lists(SkuldConfig(), lambda *message: told.append(message), said.append, resolvers=resolvers, signatures=signatures)
    pipeline = parse_pipeline("x", {"every": "1d", "steps": list(steps)})
    return [asyncio.run(lists.ready(pipeline)) for _ in range(times)], told, said, lists


def test_both_lists_are_refreshed_and_only_one_is_worth_a_message():
    assert ready(Fake((True, "new")), Fake((True, "recog: new"), step="kuebiko"))[:3] == ([None], [("Resolver list", "new")], ["signatures: recog: new"])
    assert ready(Fake((True, "new")), Fake((True, ""), step="kuebiko"))[2] == []


def test_a_failure_is_told_once_and_nothing_waits_for_it():
    answers, told, said, lists = ready(Fake((False, "404"), (False, "404"), (True, "new")), Fake((False, "no"), (False, "no"), (True, "x"), step="kuebiko"), times=3)
    assert answers == [None] * 3 and said == ["signatures: x"] and lists.problem is None
    assert told == [("The resolver list couldn't be refreshed", "404; the old one is still used"), ("The lists of signatures couldn't be updated", "no; the old ones are still used"), ("Resolver list", "new")]


def test_without_any_resolver_list_it_cant_start_and_the_rest_isnt_asked():
    signatures = Fake(step="kuebiko")
    answers, told, _, lists = ready(Fake((False, "404"), there=False), signatures)
    assert answers == ["there is no resolver list: 404"] and signatures.asked == 0 and told == [("The resolver list couldn't be refreshed", "404")] and lists.problem == "404"


def test_only_what_the_pipeline_uses():
    resolvers, signatures = Fake(), Fake(step="kuebiko")
    assert ready(resolvers, signatures, steps=["vor"])[0] == [None] and resolvers.asked == signatures.asked == 0
    assert ready(Fake((True, "")), signatures, steps=["huginn"])[:2] == ([None], []) and signatures.asked == 0
