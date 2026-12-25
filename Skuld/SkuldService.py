# The part that is always running (decision OR8): it looks at what is due, fills the queue, and runs one pipeline at a time.
# Nothing here ends the service: a target whose pipeline.toml has a mistake, a failing pipeline, or no network only
# affects itself, and says so in the status.
from Heimdall.HeimdallConfig import HeimdallConfig
from Skuld import SkuldQueue as states
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldNotify import message_about, message_in
from Skuld.SkuldPipeline import PIPELINE_FILE, STEPS, Pipeline, TargetPlan, load_plan
from Skuld.SkuldQueue import Job, SkuldQueue, next_due, to_text, utc_now
from Skuld.SkuldResolvers import ResolverList
from Skuld.SkuldSignatures import SignatureLists
from Skuld.SkuldRunner import PipelineResult, PipelineRun, StepResult, rescue, store_problem
from Bifrost.BifrostNetworkCheck import OFFLINE, TAMPERED, check_network
from Heimdall.HeimdallTarget import DNS, HTTP
from datetime import datetime, timedelta
import asyncio
import dataclasses
import pathlib

# what the network is judged by: Cloudflare's and Google's resolvers. A module with others checks those itself
RESOLVERS = ["1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4"]
# the longest wait before looking again. Short, because a computer that sleeps stops these timers too: after waking up,
# what became due in the meantime is noticed within this time
LOOK_EVERY = 60.0


class SkuldService:
    def __init__(self, config: SkuldConfig, queue: SkuldQueue, say=print, now=utc_now, make_run=PipelineRun, check=check_network,
                 notify=lambda title, text="", urgent=False: None, resolvers: ResolverList | None = None, signatures: SignatureLists | None = None):
        self.config, self.queue, self.say, self.now, self.make_run, self.check, self.notify = config, queue, say, now, make_run, check, notify
        self.resolvers = resolvers if resolvers is not None else ResolverList(config, now=now)
        self.signatures = signatures if signatures is not None else SignatureLists(config)
        self.list_problem: str | None = None        # why the resolver list couldn't be refreshed
        self.plans: dict[str, TargetPlan] = {}
        self.problems: dict[str, str] = {}          # target -> what is wrong with its pipeline.toml
        self.network_problem: str | None = None     # why nothing can start right now
        self.network_again: datetime | None = None  # when to look at the network again
        self.store_problem: str | None = None       # why the store can't be used, so why nothing can start
        self.cut_by_network: dict[int, int] = {}    # job -> how often a step of it called the network unusable, while Skuld didn't
        self.current: Job | None = None
        self.going: PipelineRun | None = None
        self.task: asyncio.Task | None = None
        self.doing: dict = {}                       # what the running step last said about how far it is
        self.closing = False
        self.wake = asyncio.Event()

    # --- the loop ---

    async def run(self) -> None:
        for job in self.queue.cut_off(self.now()):
            self.say(f"{job.name} was cut off" + ("" if job.test else "; it starts again"))
        self.read_plans()
        for plan in self.plans.values():
            try:
                await self._clean_up(plan)
            except OSError as error:
                self.say(f"{plan.target}: what an earlier run left couldn't be cleaned up: {error}")
        while not self.closing:
            self.wake.clear()
            try:
                await self.tick()
            except Exception as error:      # said every time, but the next look can go well: a full disk, a database that's locked
                self.say(f"something went wrong in Skuld itself: {type(error).__name__}: {error}")
            try:
                await asyncio.wait_for(self.wake.wait(), LOOK_EVERY)
            except TimeoutError:
                pass
        if self.task is not None:
            await self.task

    async def _clean_up(self, plan: TargetPlan) -> None:
        # what a run left half done. A report among it counts as told once it is in the store, so what it says is told now
        for line, folder in await rescue(plan):
            self.say(f"{plan.target}: {line}")
            message = message_in(folder) if folder is not None else None
            if message is not None:
                self.tell(*message)

    def close(self) -> None:
        # end the service: the pipeline that is going on saves what it has, and starts again next time
        self.closing = True
        if self.going is not None:
            self.going.stop()
        self.wake.set()

    async def tick(self) -> None:
        # one look at everything: queue what is due, and start the next one when nothing runs
        if self.task is None:
            for job in self.queue.cut_off(self.now(), states.FAILED, "how it ended couldn't be written down"):
                self.say(f"{job.name}: how it ended couldn't be written down (a full disk?)")
        self.read_plans()
        self.queue_what_is_due()
        if not self._can_start() or not self.store_is_fine() or not await self.network_is_fine():
            return
        job = self._next()
        if job is None:
            return
        try:
            if await self.resolver_list_is_fine(job):
                await self.update_signatures(job)
                if self._can_start() and (following := self._next()) is not None:       # asked again: things can have changed in the meantime
                    self._begin(following)
        except ValueError as error:         # a config file of a module that isn't JSON any more: this job's problem, the others go on
            self.queue.end(job.id, states.FAILED, self.now(), str(error))
            self.tell(f"{job.name}: can't start", str(error))
            self.wake.set()

    def _can_start(self) -> bool:
        return self.task is None and not self.closing and not self.queue.paused and self._next() is not None

    def _next(self) -> Job | None:
        # the first in the queue that can run. A target whose pipeline.toml has a mistake keeps its place until that is fixed
        return next((job for job in self.queue.queued() if job.target not in self.problems), None)

    def store_is_fine(self) -> bool:
        # with a store that can't be read every name would be new and nothing could be kept: a day of scanning for nothing
        problem = store_problem()
        if problem is not None and self.store_problem is None:
            self.tell("nothing starts until the store can be used", problem)
        self.store_problem = problem
        return problem is None

    # --- what is due ---

    def read_plans(self) -> None:
        # every time again, so a changed pipeline.toml works without a restart. A target takes part when it has one (SK3)
        plans, problems = {}, {}
        for path in sorted(pathlib.Path(HeimdallConfig.from_json().targets_path).glob(f"*/{PIPELINE_FILE}")):
            name = path.parent.name
            try:
                plans[name] = load_plan(path.parent)
            except (ValueError, OSError) as error:
                problems[name] = str(error)
                if self.problems.get(name) != str(error):
                    self.tell(f"{name} isn't scanned until this is fixed", str(error))
        self.plans, self.problems = plans, problems

    def schedule(self) -> list[tuple[str, Pipeline, datetime, bool]]:
        # (target, pipeline, when it's due, whether that is the extra try) of everything that isn't queued or running
        coming = []
        for plan in self.plans.values():
            for pipeline in plan.pipelines.values():
                if self.queue.waiting(plan.target, pipeline.name) is None:
                    due, retry = next_due(self.queue.last(plan.target, pipeline.name), pipeline.every, timedelta(minutes=self.config.retry_minutes), self.now())
                    coming.append((plan.target, pipeline, due or self.now(), retry))
        return sorted(coming, key=lambda one: one[2])

    def queue_what_is_due(self) -> None:
        for target, pipeline, due, retry in self.schedule():
            if due <= self.now():
                self.queue.add(target, pipeline.name, self.now(), retry=retry, priority=pipeline.priority, due=due)

    # --- the network ---

    async def network_is_fine(self) -> bool:
        # the whole queue waits while it isn't (decision OR6), instead of failing one target after another
        if self.network_again is not None and self.now() < self.network_again:
            return False
        findings = await self.check({DNS, HTTP}, RESOLVERS)
        blocking = [problem.text for problem in findings.problems if self.config.network_check or problem.kind == OFFLINE]
        if blocking:
            self.wait_for_network("; ".join(blocking), message=findings.kind == TAMPERED)
            return False
        if self.network_problem is not None:
            self.say("the network can be used again")
        self.network_problem = self.network_again = None
        return True

    def wait_for_network(self, why: str, message: bool = False) -> None:
        # message: worth one on the desktop. Being offline isn't, a network that tampers with DNS is
        if self.network_problem is None:
            (self.tell if message else self.say_both)("nothing starts until the network can be used", why)
        self.network_problem = why
        self.network_again = self.now() + timedelta(minutes=self.config.network_minutes)

    async def resolver_list_is_fine(self, job: Job) -> bool:
        # the list is fetched right before it's needed (decision OR9). Without a new one the old one does; without any,
        # the lookups would all go to this network's own DNS server, so then the queue waits
        pipeline = self._pipeline(job)
        if pipeline is None or not self.resolvers.takers(pipeline):
            return True
        if self.resolvers.due():
            worked, said = await self.resolvers.refresh()
            if worked:
                self.tell("Resolver list", said)
            elif self.list_problem is None:
                self.tell("The resolver list couldn't be refreshed", said + ("; the old one is still used" if self.resolvers.there else ""))
            self.list_problem = None if worked else said
        if not self.resolvers.there:
            self.wait_for_network(f"there is no resolver list: {self.list_problem}")
            return False
        return True

    async def update_signatures(self, job: Job) -> None:
        # nothing waits for this: when it fails, Kuebiko recognises software by the lists it has
        pipeline = self._pipeline(job)
        if pipeline is None or not self.signatures.takers(pipeline):
            return
        failing = self.signatures.problem is not None
        worked, said = await self.signatures.refresh(pipeline)
        if worked and said:
            self.say(f"signatures: {said}")
        elif not worked and not failing:        # once, not before every run
            self.tell("The lists of signatures couldn't be updated", f"{said}; the old ones are still used")

    # --- telling ---

    def say_both(self, title: str, text: str) -> None:
        self.say(f"{title}: {text}" if text else title)

    def tell(self, title: str, text: str = "", urgent: bool = False) -> None:
        # in Skuld's own output, and as a message on the desktop; sending that can take a moment, so not in this loop
        self.say_both(title, text)
        asyncio.get_running_loop().run_in_executor(None, self.notify, title, text, urgent)

    # --- one job ---

    def _pipeline(self, job: Job) -> Pipeline | None:
        plan = self.plans.get(job.target)
        return plan.pipelines.get(job.pipeline) if plan is not None else None

    def _begin(self, job: Job) -> None:
        plan, pipeline = self.plans.get(job.target), self._pipeline(job)
        if pipeline is None:
            self.queue.end(job.id, states.CANCELLED, self.now(), f"{job.target} has no pipeline {job.pipeline} any more")
            self.wake.set()
            return
        settings = for_a_run(self.resolvers.given_to(pipeline), self.config)
        done = finished(job, pipeline)
        self.queue.start(job.id, self.now())
        self.current, self.doing = self.queue.job(job.id), {}
        self.going = self.make_run(plan, settings, self._heard, test=job.test, stall_minutes=self.config.stall_minutes, done=done)
        self.say(f"{job.name}: started" + (f", after {done[-1].step}" if done else ""))
        self.task = asyncio.create_task(self._carry_out(self.current, self.going))

    async def _carry_out(self, job: Job, going: PipelineRun) -> None:
        try:
            result = await going.run()
            self._ended(job, result)
            message = message_about(result)
            if message is not None:
                self.tell(*message)
        except Exception as error:      # a mistake in Skuld, a full disk: this job's problem, not the service's
            self.queue.end(job.id, states.FAILED, self.now(), f"Skuld itself: {type(error).__name__}: {error}")
            self.tell(f"{job.name}: failed in Skuld itself", f"{type(error).__name__}: {error}")
            await self._clean_up(going.plan)
        finally:
            self.current = self.going = self.task = None
            self.wake.set()

    def _ended(self, job: Job, result: PipelineResult) -> None:
        why = "; ".join(f"{step.step} {step.outcome}" + (f": {step.message}" if step.message else "") for step in result.steps if step.outcome != "done")
        if result.outcome == "network":
            # one more time, from this step on. After that it isn't the network: Skuld looked at it right before both times and
            # found nothing wrong, so it is what this step asks that differs (its own resolvers), and waiting longer won't help
            self.cut_by_network[job.id] = self.cut_by_network.get(job.id, 0) + 1
            if self.cut_by_network[job.id] == 1:
                self.queue.put_back(job.id, [describe(step) for step in result.steps[:-1]])
                self.wait_for_network(why)
                return
        self.cut_by_network.pop(job.id, None)
        # stopped because the service is ending isn't my choice about this pipeline: it starts again next time
        state = states.INTERRUPTED if result.outcome == "stopped" and self.closing else states.FAILED if result.outcome == "network" else result.outcome
        self.queue.end(job.id, state, self.now(), why, [describe(step) for step in result.steps], no_retry=result.only_wrong_settings)
        if state == states.FAILED:
            again = "nothing went into the store" if job.test else "the normal schedule goes on" if job.retry or result.only_wrong_settings else f"one more try in {self.config.retry_minutes} minutes, unless it's due sooner"
            self.tell(f"{job.name}: failed", f"{why}; {again}")
        else:
            self.say_both(f"{job.name}: {state}", why)

    def _heard(self, step: str, event: dict) -> None:
        kind = event.get("event")
        if kind == "step":
            self.doing = {"step": step}
        elif kind == "warning" and self.current is not None:
            self.say(f"{self.current.name}: {step}: {event.get('text', '')}")
        elif kind in ("phase", "progress", "phase_end"):
            self.doing = {"step": step, "phase": event.get("phase", event.get("name")), "done": event.get("done", 0),
                          "total": event.get("total"), "note": event.get("note", "")}

    # --- what the control socket can ask (SkuldControl) ---

    def status(self) -> dict:
        return {"running": describe_job(self.current) | self.doing if self.current is not None else None,
                "paused": self.queue.paused, "network_problem": self.network_problem, "store_problem": self.store_problem, "problems": self.problems,
                "list_problem": self.list_problem,
                "queue": [describe_job(job) for job in self.queue.queued()],
                "coming": [{"target": target, "pipeline": pipeline.name, "due": to_text(due), "retry": retry} for target, pipeline, due, retry in self.schedule()]}

    def start_by_hand(self, target: str, pipeline: str, test: bool) -> dict:
        self.read_plans()
        if target in self.problems:
            raise ValueError(self.problems[target])
        if target not in self.plans or pipeline not in self.plans[target].pipelines:
            has = f"{target} has {', '.join(self.plans[target].pipelines)}" if target in self.plans else f"no {PIPELINE_FILE} for {target}"
            raise ValueError(f"there is no pipeline {target} {pipeline}: {has}")
        waiting = self.queue.waiting(target, pipeline, test)
        if waiting is not None and waiting.state == states.RUNNING:
            raise ValueError(f"{target} {pipeline} is running already (job {waiting.id})")
        if waiting is not None:
            job = self.queue.by_hand_now(waiting.id)
        else:
            job = self.queue.add(target, pipeline, self.now(), by_hand=True, test=test, priority=self.plans[target].pipelines[pipeline].priority)
        self._look_now()
        return {"job": describe_job(job), "place": [one.id for one in self.queue.queued()].index(job.id) + 1, "paused": self.queue.paused}

    def cancel(self, job_id: int) -> dict:
        # a waiting job leaves the queue; the one that runs is stopped, and keeps what it found
        job = self.queue.job(job_id)
        if job.state == states.RUNNING and self.going is not None:
            self.going.stop()
        elif job.state == states.QUEUED:
            self.queue.end(job_id, states.CANCELLED, self.now(), "cancelled")
        else:
            raise ValueError(f"job {job_id} is over already ({job.state})")
        return {"job": describe_job(job)}

    def move(self, job_id: int, place: int) -> dict:
        self.queue.move(job_id, place)
        return {"queue": [describe_job(job) for job in self.queue.queued()]}

    def pause(self) -> dict:
        # nothing new starts; what runs goes on (cancel stops that)
        self.queue.paused = True
        return {"running": describe_job(self.current) if self.current is not None else None}

    def resume(self) -> dict:
        self.queue.paused = False
        self._look_now()
        return {}

    def _look_now(self) -> None:
        # someone is waiting for it: look at the network now, not in a few minutes
        self.network_again = None
        self.wake.set()


def for_a_run(pipeline: Pipeline, config: SkuldConfig) -> Pipeline:
    # with the network check off here, the modules don't check either: they would refuse, and the job would fail
    if config.network_check:
        return pipeline
    settings = {step: {"network_check": False} | pipeline.settings.get(step, {}) for step in pipeline.steps if STEPS[step].checks_network}
    return dataclasses.replace(pipeline, settings=pipeline.settings | settings)


def finished(job: Job, pipeline: Pipeline) -> list[StepResult]:
    # what an earlier start of this job finished (SkuldQueue.put_back), as far as it still is the same pipeline
    done = [StepResult(step=one["step"], outcome=one["outcome"], message=one["message"], folder=pathlib.Path(one["folder"]) if one["folder"] else None,
                       from_store=one["from_store"], seconds=one["seconds"]) for one in job.steps]
    return done if tuple(step.step for step in done) == pipeline.steps[:len(done)] and all(step.folder is None or step.folder.is_dir() for step in done) else []


def describe(step) -> dict:
    return {"step": step.step, "outcome": step.outcome, "message": step.message, "seconds": round(step.seconds, 1),
            "folder": str(step.folder) if step.folder is not None else None, "from_store": step.from_store}


def describe_job(job: Job) -> dict:
    return {"id": job.id, "target": job.target, "pipeline": job.pipeline, "by_hand": job.by_hand, "test": job.test, "retry": job.retry, "priority": job.priority,
            "due": to_text(job.due), "queued_at": to_text(job.queued_at), "started_at": to_text(job.started_at)}
