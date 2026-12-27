import asyncio
import json
from datetime import datetime, timedelta, timezone
import pytest
from Mimir.MimirSchema import SCHEMA_VERSION, open_db
from Mimir.tests.helpers import change, changes_json, finding
from Huginn import HuginnResolverList
from Skuld import SkuldResolvers as resolvers_module
from Skuld import SkuldService as service_module
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldQueue import SkuldQueue
from Skuld.SkuldRunner import PipelineResult, StepResult
from Skuld.SkuldService import SkuldService
from Skuld.SkuldResolvers import ResolverList
from Skuld.tests.conftest import checked, found, resolver_list
from Bifrost.BifrostNetworkCheck import OFFLINE, TAMPERED, Findings, Problem

START = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
CHECK = '[pipelines.check]\nevery = "6h"\nsteps = ["huginn"]\n'
BOTH = CHECK + '[pipelines.full]\nevery = "7d"\nsteps = ["proteus"]\npriority = 1\n'


class FakeRun:
    """A pipeline run that ends when the test says so."""

    def __init__(self, bench, plan, pipeline, on_event, test):
        self.test = test
        self.bench, self.plan, self.pipeline, self.on_event = bench, plan, pipeline, on_event
        self.ending = asyncio.get_running_loop().create_future()

    async def run(self):
        step = self.pipeline.steps[len(self.done)]
        self.on_event(step, {"event": "step"})
        self.on_event(step, {"event": "progress", "phase": "resolving", "done": 5, "total": 10, "note": "found 2"})
        outcome = await self.ending
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, PipelineResult):
            return outcome
        steps = [StepResult("huginn", {"failed": "crashed"}.get(outcome, outcome), "because" if outcome != "done" else "")]
        return PipelineResult(self.plan.target, self.pipeline.name, steps, cut_short=outcome == "stopped")

    def stop(self):
        if not self.ending.done():
            self.ending.set_result("stopped")


class Bench:
    """A service with a clock, a network and runs that the test controls. tick() is one look, as the loop does it."""

    def __init__(self, tmp_path, **settings):
        self.time, self.problems, self.looks, self.runs, self.said, self.messages = START, [], 0, [], [], []
        self.list, self.fetched = resolver_list(600), 0         # what the resolver list's address gives
        self.queue = SkuldQueue(tmp_path / "skuld.db")
        config = SkuldConfig(db_path=tmp_path / "skuld.db", resolvers_path=tmp_path / "list" / "resolvers.txt", **settings)
        self.service = SkuldService(config, self.queue, say=self.said.append, now=lambda: self.time, make_run=self._run, check=self._look,
                                    notify=lambda *message: self.messages.append(message), resolvers=ResolverList(config, self._update))

    def _run(self, plan, pipeline, on_event, test, stall_minutes, done):
        self.runs.append(FakeRun(self, plan, pipeline, on_event, test))
        self.runs[-1].stall_minutes, self.runs[-1].done = stall_minutes, done
        return self.runs[-1]

    def _fetch(self, url):
        self.fetched += 1
        if isinstance(self.list, Exception):
            raise self.list
        return self.list.encode()

    async def _update(self, module, *arguments, patience):
        # `huginn update` as Skuld starts it, with this clock, and with what the test gives as the list
        assert (module, arguments[0], arguments[1], arguments[3]) == ("Huginn", "update", "--older-than", "--resolvers-path")
        said = []
        worked = HuginnResolverList.update(arguments[4], "https://public-dns.info/nameservers.txt", self._fetch, older_than=int(arguments[2]), now=self.time, say=said.append)
        return 0 if worked else 3, "\n".join(said), ""

    async def _look(self, kinds, resolvers):
        self.looks += 1
        return Findings(problems=list(self.problems))

    async def told(self, count):
        # until so many messages have come, which a busy machine can take a moment over; and then a little longer, for one too many
        for _ in range(500):
            if len(self.messages) >= count:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)

    async def tick(self, hours=0.0):
        self.time += timedelta(hours=hours)
        await self.service.tick()
        await asyncio.sleep(0)

    async def finish(self, outcome="done", hours=0.0):
        self.time += timedelta(hours=hours)
        task = self.service.task
        self.runs[-1].ending.set_result(outcome)
        await task

    @property
    def running(self):
        job = self.service.current
        return f"{job.target} {job.pipeline}" if job is not None else None

    @property
    def waiting(self):
        return [f"{job.target} {job.pipeline}" for job in self.queue.queued()]


async def until(condition, seconds=20):
    # a mistake fails the test instead of leaving it waiting forever
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.fixture
def bench(tmp_path, world):
    return lambda **settings: Bench(tmp_path, **settings)


# --- the schedule ---

def test_everything_new_is_due_at_once_and_runs_one_at_a_time(world, bench):
    world.target(pipelines=BOTH)
    world.target("beta", pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        assert b.running == "acme full" and b.waiting == ["acme check", "beta check"]       # priority first
        await b.tick()
        assert len(b.runs) == 1
        await b.finish()
        await b.tick()
        assert b.running == "acme check" and b.waiting == ["beta check"]
    asyncio.run(go())


def test_a_pipeline_comes_back_after_its_interval(world, bench):
    world.target(pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        await b.finish(hours=1)
        await b.tick(hours=4.9)
        assert b.running is None and b.waiting == []
        await b.tick(hours=0.2)
        assert b.running == "acme check"
    asyncio.run(go())


def test_after_days_of_sleep_an_overdue_pipeline_runs_once(world, bench):
    world.target(pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        await b.finish()
        await b.tick(hours=100)
        assert b.running == "acme check"
        await b.finish()
        await b.tick()
        assert b.running is None
    asyncio.run(go())


def test_a_failure_is_tried_once_more_and_others_go_on(world, bench):
    world.target(pipelines=CHECK)
    world.target("beta", pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        await b.finish("failed")
        await b.tick()
        assert b.running == "beta check"
        await b.finish()
        await b.tick(hours=1.01)
        assert b.running == "acme check" and b.service.current.retry
        await b.finish("failed")
        await b.tick(hours=2)
        assert b.running is None
        assert any("acme check: failed: huginn crashed: because; one more try" in line for line in b.said)
    asyncio.run(go())


def test_a_changed_or_broken_pipeline_file_counts_without_a_restart(world, bench):
    plan = world.target(pipelines=CHECK)
    world.target("beta", pipelines=CHECK)

    async def go():
        b = bench()
        (plan.folder / "pipeline.toml").write_text("[pipelines.check]\nevery = 5\n")
        await b.tick()
        await b.tick()
        assert b.running == "beta check" and b.waiting == [] and "acme" in b.service.status()["problems"]
        assert len([line for line in b.said if "isn't scanned until" in line]) == 1
        (plan.folder / "pipeline.toml").write_text(CHECK)
        await b.tick()
        assert b.waiting == ["acme check"] and b.service.status()["problems"] == {}
    asyncio.run(go())


def test_a_queued_pipeline_that_is_gone_from_the_file_is_dropped(world, bench):
    plan = world.target(pipelines=BOTH)

    async def go():
        b = bench()
        await b.tick()
        (plan.folder / "pipeline.toml").write_text(BOTH.replace("check", "other"))
        await b.finish()
        await b.tick()
        assert b.running is None and b.queue.last("acme", "check").state == "cancelled" and b.service.wake.is_set()
        await b.tick()
        assert b.running == "acme other"
    asyncio.run(go())


# --- the network ---

def test_the_queue_waits_for_the_network_and_looks_again_every_few_minutes(world, bench):
    world.target(pipelines=CHECK)

    async def go():
        b = bench()
        b.problems = [Problem(TAMPERED, "this hotel answers everything")]
        await b.tick()
        await b.tick(hours=0.05)        # 3 minutes
        assert (b.running, b.looks, b.waiting) == (None, 1, ["acme check"]) and "hotel" in b.service.status()["network_problem"]
        await b.tick(hours=0.05)
        assert b.looks == 2 and len([line for line in b.said if "nothing starts" in line]) == 1
        b.problems = []
        await b.tick(hours=0.1)
        assert b.running == "acme check" and b.service.status()["network_problem"] is None and "the network can be used again" in b.said
    asyncio.run(go())


def test_without_the_check_only_no_internet_counts_and_the_modules_dont_check_either(world, bench):
    world.target(pipelines=CHECK + "[pipelines.check.huginn]\nresolver_rate = 5\n")

    async def go():
        b = bench(network_check=False)
        b.problems = [Problem(OFFLINE, "no internet")]
        await b.tick()
        assert b.running is None
        b.problems = [Problem(TAMPERED, "this hotel answers everything")]
        await b.tick(hours=1)
        assert b.running == "acme check" and b.runs[0].pipeline.settings == {
            "huginn": {"network_check": False, "resolver_rate": 5, "resolvers_path": str(b.service.lists.resolvers.path)}}
    asyncio.run(go())


def test_with_nothing_to_start_the_network_is_left_alone(world, bench):
    async def go():
        b = bench()
        await b.tick()
        assert b.looks == 0
    asyncio.run(go())


def test_a_network_that_goes_bad_during_a_run_puts_the_job_back(world, bench):
    world.target(pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        await b.finish("network")
        await b.tick()
        assert b.running is None and b.waiting == ["acme check"] and b.queue.history() == [] and b.looks == 1
        await b.tick(hours=0.1)
        assert b.running == "acme check"
    asyncio.run(go())


def test_the_network_is_judged_by_the_resolvers_in_the_settings(world, bench):
    # the separation review's decision SC4
    world.target(pipelines=CHECK)

    async def go(**settings):
        b, asked = bench(**settings), []

        async def look(kinds, resolvers):
            asked.append(resolvers)
            return Findings(problems=[])
        b.service.check = look
        await b.service.network_is_fine()
        return asked
    assert asyncio.run(go()) == [["1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4"]] and asyncio.run(go(network_resolvers=["192.0.2.53"])) == [["192.0.2.53"]]


# --- the lists of signatures (Kuebiko's decision TC7) ---

def test_the_signatures_are_updated_before_a_run_that_uses_them_and_nothing_waits_for_it(world, bench):
    world.target(pipelines='[pipelines.web]\nevery = "1h"\nsteps = ["huginn", "muninn", "kuebiko"]\n')
    world.target("beta", pipelines=CHECK)

    async def go():
        b = bench(signatures_update=True)
        answers, asked = [(3, "recog: not updated: no answer", ""), (3, "recog: not updated: no answer", ""), (0, "recog: version of 2026-12-20", "")], []

        async def command(module, *arguments, patience):
            asked.append(module)
            return answers.pop(0)
        b.service.lists.signatures.command = command
        for round in range(3):
            await b.tick(hours=1.1)
            assert b.running == "acme web" and len(asked) == round + 1
            await b.finish()
            await b.tick()
            if b.running is not None:       # beta's, which has nothing to do with them
                assert len(asked) == round + 1
                await b.finish()
        await b.told(1)
        assert [message for message in b.messages if "signatures" in message[0]] == [("The lists of signatures couldn't be updated", "recog: not updated: no answer; the old ones are still used", False)]     # once
        assert "signatures: recog: version of 2026-12-20" in b.said
    asyncio.run(go())


def test_a_job_that_was_taken_out_during_the_update_isnt_started(world, bench):
    world.target(pipelines='[pipelines.web]\nevery = "1h"\nsteps = ["huginn", "muninn", "kuebiko"]\n')

    async def go():
        b = bench(signatures_update=True)

        async def command(module, *arguments, patience):
            b.service.cancel(b.queue.queued()[0].id)
            return 0, "", ""
        b.service.lists.signatures.command = command
        await b.tick()
        assert b.running is None and b.runs == []
    asyncio.run(go())


# --- the resolver list ---

def test_the_list_is_fetched_before_the_first_run_and_again_after_a_week(world, bench):
    world.target(pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        assert b.fetched == 1 and b.running == "acme check" and b.runs[0].pipeline.settings["huginn"] == {"resolvers_path": str(b.service.lists.resolvers.path)}
        await b.finish()
        await b.tick(hours=6)
        assert b.fetched == 1
        await b.finish()
        await b.tick(hours=7 * 24)
        assert b.fetched == 2 and b.running == "acme check"
        await b.finish()
        await until(lambda: len(b.messages) == 2)       # they are sent by another thread
        assert [title for title, *_ in b.messages] == ["Resolver list", "Resolver list"]
    asyncio.run(go())


def test_the_old_list_does_when_there_is_no_new_one_and_that_is_said_once(world, bench):
    world.target(pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        await b.finish()
        b.list = OSError("404")
        for _ in range(2):
            await b.tick(hours=7 * 24)
            assert b.running == "acme check"
            await b.finish()
        await asyncio.sleep(0.05)
        assert [title for title, *_ in b.messages] == ["Resolver list", "The resolver list couldn't be refreshed"]
        assert "404" in b.service.status()["list_problem"]
    asyncio.run(go())


def test_without_any_list_nothing_starts_on_this_networks_own_dns(world, bench):
    world.target(pipelines=CHECK)

    async def go():
        b = bench()
        b.list = "<html>please log in</html>"
        await b.tick()
        assert b.running is None and b.waiting == ["acme check"] and "there is no resolver list" in b.service.status()["network_problem"]
        b.list = resolver_list(600)
        await b.tick(hours=0.1)
        assert b.running == "acme check"
    asyncio.run(go())


def test_a_pipeline_that_needs_no_list_or_has_its_own_doesnt_wait_for_one(world, bench):
    world.target(pipelines='[pipelines.judge]\nevery = "6h"\nsteps = ["charon"]\n')
    world.target("beta", pipelines=CHECK + '[pipelines.check.huginn]\nresolvers_path = "mine.txt"\n')

    async def go():
        b = bench()
        b.list = OSError("404")
        for expected in ("acme judge", "beta check"):
            await b.tick()
            assert b.running == expected
            await b.finish()
        assert b.fetched == 0 and b.runs[1].pipeline.settings == {"huginn": {"resolvers_path": "mine.txt"}}
    asyncio.run(go())


# --- messages ---

def test_a_failure_a_broken_file_and_tampering_are_messages_being_offline_isnt(world, bench):
    world.target(pipelines=CHECK)
    world.target("beta")
    (world.targets / "beta" / "pipeline.toml").write_text("known = 5")

    async def go():
        b = bench()
        b.problems = [Problem(OFFLINE, "no internet")]
        await b.tick()
        await b.told(1)
        assert [title for title, *_ in b.messages] == ["beta isn't scanned until this is fixed"]
        b.problems = []
        await b.tick(hours=0.1)
        await b.finish("failed")
        b.problems = [Problem(TAMPERED, "this hotel answers everything")]
        await b.tick(hours=2)
        await b.told(4)
        # each is sent by itself, so on a busy machine they can come in another order
        said = {title: text for title, text, *_ in b.messages}
        assert len(b.messages) == 4 and {"acme check: failed", "nothing starts until the network can be used"} <= set(said)
        assert "one more try in 60 minutes" in said["acme check: failed"]
    asyncio.run(go())


def test_what_argus_finds_worth_telling_is_a_message(world, tmp_path):
    # a new finding, the same again, and a more serious one with a new name; the real Argus compares them
    world.target(pipelines='[pipelines.check]\nevery = "1m"\nsteps = ["huginn", "charon", "argus"]\n')

    async def fine(kinds, resolvers):
        return Findings()

    async def go():
        messages, clock = [], [START]
        queue = SkuldQueue(tmp_path / "skuld.db")
        config = SkuldConfig(db_path=tmp_path / "skuld.db", resolvers_path=world.resolvers, resolvers_days=10_000)
        service = SkuldService(config, queue, say=lambda line: None, now=lambda: clock[0], check=fine, notify=lambda *message: messages.append(message))
        for minute, verdict in ((0, "needs_review"), (2, "needs_review"), (4, "claimable")):
            clock[0] = START + timedelta(minutes=minute)
            world.modules(Huginn={"writes": found("www.example.com", *(["new.example.com"] if minute == 4 else []), at=f"2026-12-24T10:{minute:02}:00Z")},
                          Charon={"writes": checked(at=f"2026-12-24T10:{minute:02}:30Z", findings=[finding(verdict=verdict)])})
            await service.tick()
            await service.task
        await asyncio.sleep(0.05)
        return messages
    assert asyncio.run(go()) == [
        ("acme: 1 to review", "takeover: old.example.com to review → gone.provider.net", False),
        ("acme: 1 claimable, 1 first seen", "takeover: old.example.com claimable (was to review) → gone.provider.net\nfirst seen: new.example.com 192.0.2.1 (guessed)", True)]


# --- by hand ---

def test_by_hand_goes_first_and_doesnt_wait_for_the_next_look_at_the_network(world, bench):
    world.target(pipelines=BOTH)
    world.target("beta", pipelines=CHECK)

    async def go():
        b = bench()
        b.problems = [Problem(OFFLINE, "no internet")]
        await b.tick()
        reply = b.service.start_by_hand("beta", "check", False)            # it was waiting already: it moves up
        assert reply["place"] == 1 and b.waiting == ["beta check", "acme full", "acme check"] and b.service.wake.is_set()
        b.problems = []
        await b.tick()
        assert b.running == "beta check"
        with pytest.raises(ValueError, match="running already"):
            b.service.start_by_hand("beta", "check", False)
        with pytest.raises(ValueError, match="acme has check, full"):
            b.service.start_by_hand("acme", "nightly", False)
        with pytest.raises(ValueError, match="no pipeline.toml for gamma"):
            b.service.start_by_hand("gamma", "check", False)
    asyncio.run(go())


def test_a_test_run_is_apart_from_the_real_one_and_its_schedule(world, bench):
    world.target(pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        await b.finish()
        assert b.service.start_by_hand("acme", "check", True)["job"]["test"]
        with pytest.raises(ValueError, match="nightly"):
            b.service.start_by_hand("acme", "nightly", True)
        await b.tick()
        assert b.running == "acme check" and b.runs[1].test and not b.runs[0].test
        assert not b.service.start_by_hand("acme", "check", False)["job"]["test"]       # the real one can wait behind it
        b.service.cancel(b.queue.queued()[0].id)
        await b.finish("failed", hours=5)
        await asyncio.sleep(0.05)
        assert "nothing went into the store" in b.messages[-1][1] and "more try" not in b.messages[-1][1]
        assert b.service.schedule()[0][2:] == (START + timedelta(hours=6), False)       # as if it never ran
        await b.tick(hours=1.01)
        assert b.running == "acme check" and not b.runs[-1].test
    asyncio.run(go())


def test_a_test_that_is_cut_off_doesnt_start_again(world, bench):
    plan = world.target(pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        await b.finish()
        b.service.start_by_hand("acme", "check", True)
        await b.tick()
        again = bench()             # Skuld was killed, and this is the next one
        again.queue.cut_off(again.time)
        await again.tick(hours=1)
        assert again.running is None and again.waiting == []
        assert not (plan.folder / "runs").exists()
        b.runs[-1].stop()
        await b.service.task
    asyncio.run(go())


def test_pause_lets_the_running_one_finish_and_starts_nothing_new(world, bench):
    world.target(pipelines=BOTH)

    async def go():
        b = bench()
        await b.tick()
        assert b.service.pause()["running"]["pipeline"] == "full"
        await b.finish()
        await b.tick()
        assert b.running is None and b.waiting == ["acme check"]
        b.service.resume()
        await b.tick()
        assert b.running == "acme check"
    asyncio.run(go())


def test_cancel_stops_what_runs_and_drops_what_waits(world, bench):
    world.target(pipelines=BOTH)

    async def go():
        b = bench()
        await b.tick()
        task, waiting = b.service.task, b.queue.queued()[0]
        b.service.cancel(b.service.current.id)
        await task
        b.service.cancel(waiting.id)
        assert sorted(job.state for job in b.queue.history()) == ["cancelled", "stopped"]
        await b.tick()
        assert b.running is None            # both had their turn
        with pytest.raises(ValueError, match="over already"):
            b.service.cancel(waiting.id)
    asyncio.run(go())


def test_status_says_how_far_the_running_step_is_and_what_comes(world, bench):
    world.target(pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        running = b.service.status()["running"]
        assert (running["pipeline"], running["step"], running["phase"], running["done"], running["total"]) == ("check", "huginn", "resolving", 5, 10)
        await b.finish()
        status = b.service.status()
        assert status["running"] is None and status["coming"] == [{"target": "acme", "pipeline": "check", "due": "2026-12-24T18:00:00Z", "retry": False, "every": 6 * 3600, "steps": ["huginn"]}]
    asyncio.run(go())


# --- the service itself ---

def test_a_mistake_in_skuld_only_costs_that_one_job(world, bench):
    world.target(pipelines=BOTH)

    async def go():
        b = bench()
        await b.tick()
        await b.finish(OSError("No space left on device"))
        assert b.queue.history()[0].message == "Skuld itself: OSError: No space left on device"
        await b.tick()
        assert b.running == "acme check"
    asyncio.run(go())


def test_ending_the_service_stops_the_run_which_starts_again_next_time(world, bench):
    world.target(pipelines=CHECK)

    async def go():
        b = bench()
        loop = asyncio.create_task(b.service.run())
        await until(lambda: b.running is not None)
        b.service.close()
        await asyncio.wait_for(loop, 5)
        assert b.queue.last("acme", "check").state == "interrupted"
        again = bench()
        await again.tick()
        assert again.running == "acme check"
    asyncio.run(go())


def test_the_loop_goes_on_by_itself_when_a_run_ends(world, bench, monkeypatch):
    world.target(pipelines=BOTH)

    async def go():
        b = bench()
        loop = asyncio.create_task(b.service.run())
        for wanted in ("acme full", "acme check"):
            await until(lambda: b.running == wanted)
            b.runs[-1].ending.set_result("done")
        await until(lambda: len(b.queue.history()) == 2)
        b.service.close()
        await loop
    asyncio.run(asyncio.wait_for(go(), 10))         # LOOK_EVERY is a minute: it was woken up, it didn't wait


def test_what_a_killed_skuld_left_is_brought_in_or_kept_apart(world, bench):
    plan = world.target(pipelines=CHECK)
    for name, content in ((".1-check-huginn", json.dumps(found("www.example.com"))), (".2-check-huginn", None), (".3-check-charon", "{half")):
        folder = plan.folder / "runs" / name
        folder.mkdir(parents=True)
        if content is not None:
            (folder / ("takeover.json" if "charon" in name else "resolved.json")).write_text(content)

    async def go():
        b = bench()
        loop = asyncio.create_task(b.service.run())
        await until(lambda: b.running is not None)
        b.service.close()
        await loop
        return b
    b = asyncio.run(go())
    assert [p.name for p in (plan.folder / "runs").iterdir()] == ["20261224-100000-resolved"]
    assert sorted(p.name for p in (plan.folder / "failed").iterdir()) == ["2-check-huginn", "3-check-charon"]
    assert any("brought in 20261224-100000-resolved" in line for line in b.said)


def test_with_real_processes_a_scheduled_pipeline_goes_from_start_to_store(world, tmp_path):
    world.target(pipelines='[pipelines.check]\nevery = "6h"\nsteps = ["huginn", "charon"]\n')
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked()})

    async def fine(kinds, resolvers):
        return Findings()

    async def go():
        queue = SkuldQueue(tmp_path / "skuld.db")
        service = SkuldService(SkuldConfig(db_path=tmp_path / "skuld.db", resolvers_path=world.resolvers), queue, say=lambda line: None, check=fine)
        loop = asyncio.create_task(service.run())
        await until(lambda: queue.history())
        service.close()
        await loop
        return queue.history()[0]
    job = asyncio.run(asyncio.wait_for(go(), 30))
    assert job.state == "done" and [step["outcome"] for step in job.steps] == ["done", "done"] and job.steps[0]["folder"].endswith("-resolved")


def test_an_unexpected_error_in_the_loop_is_said_and_the_loop_goes_on(world, bench, monkeypatch):
    world.target(pipelines=CHECK)
    monkeypatch.setattr(service_module, "LOOK_EVERY", 0.01)

    async def go():
        b = bench()
        fine, b.service.check = b.service.check, None
        loop = asyncio.create_task(b.service.run())
        await until(lambda: any("something went wrong in Skuld itself: TypeError" in line for line in b.said))
        b.service.check = fine
        await until(lambda: b.running is not None)
        b.service.close()
        await loop
    asyncio.run(go())


def test_the_wait_is_short_enough_to_notice_waking_up():
    assert service_module.LOOK_EVERY <= 60


# --- the logic review of 2026-12-25 ---

STEPS3 = '[pipelines.check]\nevery = "6h"\nsteps = ["huginn", "charon"]\n'


def test_a_step_that_calls_the_network_unusable_while_skuld_doesnt(world, bench):
    # it asks other resolvers than Skuld. The whole pipeline started over every 5 minutes, for ever, in front of every other target
    world.target(pipelines=STEPS3)
    world.target("beta", pipelines=CHECK)

    async def go():
        b = bench()
        folder = world.targets / "acme" / "runs" / "one"
        folder.mkdir(parents=True)
        done, bad = StepResult("huginn", "done", folder=folder), StepResult("charon", "network", "its resolvers give other answers")
        await b.tick()
        await b.finish(PipelineResult("acme", "check", [done, bad]))
        assert b.running is None and b.waiting[0] == "acme check"
        await b.tick(hours=0.1)
        assert b.running == "acme check" and [step.step for step in b.runs[-1].done] == ["huginn"] and b.runs[-1].done[0].folder == folder
        assert [step["outcome"] for step in b.service.watch()["how_far"]["steps"]] == ["done", "running"]
        assert "acme check: started, after huginn" in b.said
        await b.finish(PipelineResult("acme", "check", [done, bad]))
        assert b.queue.history()[0].state == "failed" and "its resolvers give other answers" in b.queue.history()[0].message
        await b.tick()
        assert b.running == "beta check"
        await b.finish()
        await b.tick(hours=1.01)
        assert b.running == "acme check" and b.runs[-1].done == []       # the extra try is a new job, from the start
    asyncio.run(go())


@pytest.mark.parametrize("change", ["steps", "folder"])
def test_a_job_starts_over_when_what_it_finished_is_no_longer_that(world, bench, change):
    plan = world.target(pipelines=STEPS3)

    async def go():
        b = bench()
        folder = world.targets / "acme" / "runs" / "one"
        folder.mkdir(parents=True)
        await b.tick()
        await b.finish(PipelineResult("acme", "check", [StepResult("huginn", "done", folder=folder), StepResult("charon", "network")]))
        if change == "steps":
            (plan.folder / "pipeline.toml").write_text(STEPS3.replace('"huginn", "charon"', '"proteus", "charon"'))
        else:
            folder.rmdir()
        await b.tick(hours=0.1)
        assert b.running == "acme check" and b.runs[-1].done == []
    asyncio.run(go())


def test_a_job_whose_end_couldnt_be_written_down_doesnt_block_its_pipeline(world, bench, monkeypatch):
    world.target(pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        real = b.queue.end
        monkeypatch.setattr(b.queue, "end", lambda *args: (_ for _ in ()).throw(OSError("no space left on device")))
        with pytest.raises(OSError):
            await b.finish()
        monkeypatch.setattr(b.queue, "end", real)
        await b.tick()
        assert b.queue.history()[0].state == "failed" and b.running is None
        await b.tick(hours=1.01)
        assert b.running == "acme check"
    asyncio.run(go())


def test_a_mistake_in_a_pipeline_file_keeps_its_jobs_place(world, bench):
    # its turn was cancelled, so a typo cost a week
    plan = world.target(pipelines=BOTH)
    world.target("beta", pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        (plan.folder / "pipeline.toml").write_text("[pipelines.check]\nevery = 5\n")
        await b.finish()
        await b.tick()
        assert b.running == "beta check" and b.waiting == ["acme check"]
        await b.finish()
        await b.tick()
        assert b.running is None and b.waiting == ["acme check"]
        (plan.folder / "pipeline.toml").write_text(BOTH)
        await b.tick()
        assert b.running == "acme check"
    asyncio.run(go())


def test_nothing_starts_while_the_store_cant_be_used(world, bench):
    world.target(pipelines=CHECK)

    async def go():
        b = bench()
        conn = open_db(world.db)
        conn.execute("PRAGMA user_version = 1")
        for _ in range(2):
            await b.tick()
        assert b.running is None and b.waiting == ["acme check"] and "mimir rebuild" in b.service.status()["store_problem"]
        assert len([line for line in b.said if "until the store can be used" in line]) == 1
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        await b.tick()
        assert b.running == "acme check" and b.service.status()["store_problem"] is None
    asyncio.run(go())


def test_a_broken_config_file_of_a_module_costs_only_the_jobs_that_need_it(world, bench, monkeypatch):
    world.target(pipelines=CHECK)
    world.target("beta", pipelines='[pipelines.check]\nevery = "6h"\nsteps = ["charon"]\n')
    real = resolvers_module.own_settings
    monkeypatch.setattr(resolvers_module, "own_settings", lambda step: real(step) if step.module != "Huginn" else (_ for _ in ()).throw(ValueError("huginn_config.json isn't valid JSON")))

    async def go():
        b = bench()
        await b.tick()
        assert b.running is None and b.queue.history()[0].state == "failed" and b.service.wake.is_set()
        await b.tick()
        assert b.running == "beta check"
    asyncio.run(go())


def test_without_the_check_a_step_that_has_none_gets_no_such_setting(world, bench):
    world.target(pipelines='[pipelines.check]\nevery = "6h"\nsteps = ["huginn", "argus"]\n')

    async def go():
        b = bench(network_check=False, stall_minutes=7)
        await b.tick()
        assert b.runs[0].pipeline.settings["huginn"]["network_check"] is False and "argus" not in b.runs[0].pipeline.settings and b.runs[0].stall_minutes == 7
    asyncio.run(go())


def test_what_a_step_warns_about_is_said(world, bench):
    # like rules that weren't looked at for a year: that was only in the step's own log
    world.target(pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        b.runs[0].on_event("huginn", {"event": "warning", "text": "the rules of acme are a year old"})
        assert "acme check: huginn: the rules of acme are a year old" in b.said
    asyncio.run(go())


def test_what_a_failure_in_skuld_left_half_done_is_cleaned_up_right_away(world, bench):
    plan = world.target(pipelines=CHECK)

    async def go():
        b = bench()
        await b.tick()
        (plan.folder / "runs" / ".half").mkdir(parents=True)
        await b.finish(OSError("no space left on device"))
        assert not (plan.folder / "runs" / ".half").exists() and (plan.folder / "failed" / "half").is_dir()
    asyncio.run(go())


def test_a_report_nobody_saw_is_a_message_after_all(world, bench):
    plan = world.target(pipelines=CHECK)

    async def go():
        b = bench()
        folder = plan.folder / "runs" / ".20261224-100000-check-argus"
        folder.mkdir(parents=True)
        (folder / "changes.json").write_text(json.dumps(changes_json(changes=[change()]) | {"message": {"title": "acme: 1 gone", "text": "gone: www.example.com", "urgent": True}}))
        await b.service._clean_up(plan)
        await until(lambda: b.messages)
        assert b.messages == [("acme: 1 gone", "gone: www.example.com", True)]
    asyncio.run(go())


def test_settings_that_are_wrong_arent_tried_again_in_an_hour(world, bench):
    # a program that doesn't allow passive traffic: two failures and two messages every day
    world.target(pipelines=STEPS3)

    async def go():
        b = bench()
        await b.tick()
        await b.finish(PipelineResult("acme", "check", [StepResult("huginn", "wrong settings", "dns isn't allowed"), StepResult("charon", "done")]))
        await b.tick(hours=1.01)
        assert b.running is None and any("wrong settings: dns isn't allowed; the normal schedule goes on" in line for line in b.said)
        await b.tick(hours=5)
        assert b.running == "acme check"
        await b.finish(PipelineResult("acme", "check", [StepResult("huginn", "wrong settings"), StepResult("charon", "crashed")]))      # and something else
        await b.tick(hours=1.01)
        assert b.running == "acme check"
    asyncio.run(go())


def test_watching_says_more_than_the_status(world, bench):
    world.target(pipelines=BOTH)

    async def go():
        b = bench()
        b.time += timedelta(minutes=1)
        await b.tick()
        state = b.service.watch()
        assert state["since"] == "2026-12-24T12:00:00Z" and state["running"]["pipeline"] == "full" and state["last"] == [] and [message["title"] for message in state["told"]] == ["Resolver list"]
        assert [(step["step"], step["outcome"]) for step in state["how_far"]["steps"]] == [("proteus", "running")] and state["how_far"]["phases"][0]["note"] == "found 2"
        assert [(job["pipeline"], job["steps"]) for job in state["queue"]] == [("check", ["huginn"])]
        await b.finish("failed")
        state = b.service.watch()
        assert state["how_far"] is None and [(job["pipeline"], job["state"], job["message"]) for job in state["last"]] == [("full", "failed", "huginn crashed: because")]
        assert (state["told"][-1]["title"], state["told"][-1]["at"], state["told"][-1]["urgent"]) == ("acme full: failed", "2026-12-24T12:01:00Z", False) and state["network_again"] is None
        assert json.loads(json.dumps(state)) == state           # it goes over the socket
        for number in range(9):
            b.service.tell(f"message {number}")
        assert [message["title"] for message in b.service.watch()["told"]] == [f"message {number}" for number in range(4, 9)]
        b.problems = [Problem(OFFLINE, "no internet")]
        await b.tick()
        assert b.service.watch()["network_again"] == "2026-12-24T12:06:00Z"
    asyncio.run(go())


def test_a_job_whose_pipeline_is_gone_has_no_steps_to_show(world, bench):
    plan = world.target(pipelines=BOTH)

    async def go():
        b = bench()
        await b.tick()
        (plan.folder / "pipeline.toml").write_text('[pipelines.full]\nevery = "7d"\nsteps = ["proteus"]\n')
        b.service.read_plans()
        assert [job["steps"] for job in b.service.watch()["queue"]] == [[]]
        await b.finish()
    asyncio.run(go())
