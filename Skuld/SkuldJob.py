# One job from start to end: the lists its modules need, running it, and writing down how it ended. The service does this for every
# job in the queue, and `skuld run` for one, in a terminal. What is theirs is when a job starts and who hears about it.
# How far it is (HowFar) is kept here too, since both show that: `skuld run` itself, and the service through its socket.
from Skuld import SkuldQueue as states
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldNotify import message_about
from Skuld.SkuldPipeline import STEPS, Pipeline
from Skuld.SkuldQueue import Job, SkuldQueue, utc_now
from Skuld.SkuldResolvers import ResolverList
from Skuld.SkuldRunner import PipelineResult, PipelineRun, StepResult
from Skuld.SkuldSignatures import SignatureLists
from collections.abc import Callable
from collections import deque
from dataclasses import dataclass
import dataclasses
import pathlib
import re
import time

HAPPENED_KEPT = 200         # the latest events, for whoever looks once a second
RUNNING = "running"         # a step's outcome while it has none
HEADLINE_TIME = re.compile(r"done in [\dhms]+(: )?")      # how a module's headline starts; the time is shown by itself


@dataclass
class Ended:
    """How a job ended."""
    state: str | None                               # one of SkuldQueue's; None: it isn't over, it was put back
    why: str = ""
    result: PipelineResult | None = None            # None: it broke down in Skuld itself, and why says how
    message: tuple[str, str, bool] | None = None    # what Argus found worth telling


class HowFar:
    """How far a run is, put together from what its steps send. now() gives it as things JSON can hold: it goes over the socket too."""

    def __init__(self, steps: list[str], done: list[StepResult] = (), clock=time.monotonic):
        self.clock = clock
        self.started = self.step_started = self.heard = clock()
        self.steps = [{"step": name, "outcome": None, "message": "", "from_store": False, "said": "", "seconds": 0.0} for name in steps]
        for entry, result in zip(self.steps, done):         # what an earlier start of this job finished
            entry.update(outcome=result.outcome, message=result.message, from_store=result.from_store, seconds=result.seconds)
        self.step: dict | None = None               # the one that is going on, or was the last to
        self.phases: list[dict] = []                # of that step
        self.panels: dict[str, dict[str, str]] = {}
        self.happened: deque[dict] = deque(maxlen=HAPPENED_KEPT)
        self.count = 0

    def __call__(self, name: str, event: dict) -> None:
        kind = event.get("event")
        if kind == "step" or self.step is None or self.step["step"] != name:
            self._begin(name)
        if kind in ("phase", "progress", "phase_end"):
            self._phase(kind, event)
        elif kind in ("happened", "warning"):
            self.count += 1
            self.happened.append({"number": self.count, "seconds": self.clock() - self.started, "step": name, "kind": event.get("kind", ""), "text": event.get("text", ""),
                                  "level": 0 if kind == "warning" else event.get("level", 1)})
        elif kind == "report":
            self.step["said"] = HEADLINE_TIME.sub("", event.get("headline", ""), count=1)
        elif kind == "step_end":
            self.step.update(outcome=event["outcome"], message=event.get("text", ""), from_store=event.get("from_store", False), seconds=self.clock() - self.step_started)
            self.phases, self.panels = [], {}

    def _begin(self, name: str) -> None:
        self.step = next((entry for entry in self.steps if entry["step"] == name), None)
        if self.step is None:
            raise ValueError(f"this run has no step {name}")
        self.step["outcome"], self.step_started = RUNNING, self.clock()
        self.phases, self.panels = [], {}

    def _phase(self, kind: str, event: dict) -> None:
        name = event.get("phase", event.get("name"))
        if not self.phases or self.phases[-1]["name"] != name:
            self.phases.append({"name": name})
        self.heard = self.clock()
        self.phases[-1] = {"name": name, "done": event.get("done", 0), "total": event.get("total") or 0, "seconds": event.get("seconds", 0.0), "note": event.get("note", ""), "over": kind == "phase_end"}
        self.panels = event.get("panels", self.panels)

    def now(self) -> dict:
        # a module says every few seconds how far it is; the clocks go on in between
        steps = [dict(entry) for entry in self.steps]
        for entry in steps:
            if entry["outcome"] == RUNNING:
                entry["seconds"] = self.clock() - self.step_started
        phases = [phase if phase["over"] else phase | {"seconds": phase["seconds"] + self.clock() - self.heard} for phase in list(self.phases)]
        return {"seconds": self.clock() - self.started, "steps": steps, "phases": phases, "panels": self.panels, "happened": list(self.happened)}

    def brief(self) -> dict:
        # the step and its phase, for one line
        if self.step is None:
            return {}
        phase = self.phases[-1] if self.phases else None
        return {"step": self.step["step"]} | ({"phase": phase["name"]} | {key: phase[key] for key in ("done", "total", "note")} if phase is not None else {})


class Lists:
    """The lists of others that modules work with: the public resolvers, and what Kuebiko recognises software by. Both are refreshed
    right before they are needed. tell(title, text): worth a message; say(text): only worth a line."""

    def __init__(self, config: SkuldConfig, tell: Callable[[str, str], None], say: Callable[[str], None],
                 resolvers: ResolverList | None = None, signatures: SignatureLists | None = None):
        self.tell, self.say = tell, say
        self.resolvers = resolvers if resolvers is not None else ResolverList(config)
        self.signatures = signatures if signatures is not None else SignatureLists(config)
        self.problem: str | None = None             # why the resolver list couldn't be refreshed

    async def ready(self, pipeline: Pipeline) -> str | None:
        """Refreshes what this pipeline needs. Returns why it can't start, or None."""
        why_not = await self._resolvers_for(pipeline)
        if why_not is None:
            await self._signatures_for(pipeline)
        return why_not

    async def _resolvers_for(self, pipeline: Pipeline) -> str | None:
        # without a new list the old one does (decision OR9); without any, the lookups would all go to this network's own DNS server
        if not self.resolvers.takers(pipeline):
            return None
        worked, said = await self.resolvers.refresh()
        if worked and said:
            self.tell("Resolver list", said)
        elif not worked and self.problem is None:       # once, not before every run
            self.tell("The resolver list couldn't be refreshed", said + ("; the old one is still used" if self.resolvers.there else ""))
        self.problem = None if worked else said
        return None if self.resolvers.there else f"there is no resolver list: {self.problem}"

    async def _signatures_for(self, pipeline: Pipeline) -> None:
        # nothing waits for this: when it fails, Kuebiko recognises software by the lists it has
        if not self.signatures.takers(pipeline):
            return
        failing = self.signatures.problem is not None
        worked, said = await self.signatures.refresh(pipeline)
        if worked and said:
            self.say(f"signatures: {said}")
        elif not worked and not failing:
            self.tell("The lists of signatures couldn't be updated", f"{said}; the old ones are still used")

    def given_to(self, pipeline: Pipeline) -> Pipeline:
        return self.resolvers.given_to(pipeline)


async def carry_out(job: Job, going: PipelineRun, queue: SkuldQueue, now=utc_now, put_back: Callable[[PipelineResult, str], bool] = lambda result, why: False,
                    cut_short: Callable[[], bool] = lambda: False) -> Ended:
    """Runs a job that was started, and writes down in the queue how it ended: whatever goes wrong, it doesn't stay "running".
    put_back(result, why): whether the job goes on later instead of ending now. cut_short(): whether a stop was Skuld's own ending."""
    try:
        result = await going.run()
        why = "; ".join(f"{step.step} {step.outcome}" + (f": {step.message}" if step.message else "") for step in result.steps if step.outcome != "done")
        message = message_about(result)
        if put_back(result, why):
            return Ended(None, why, result, message)
        # stopped because Skuld is ending isn't my choice about this pipeline: it starts again next time
        state = states.INTERRUPTED if result.outcome == "stopped" and cut_short() else states.FAILED if result.outcome == "network" else result.outcome
        queue.end(job.id, state, now(), why, [describe(step) for step in result.steps], no_retry=result.only_wrong_settings)
        return Ended(state, why, result, message)
    except Exception as error:      # a mistake in Skuld, a full disk: this job's problem, not that of the others
        why = f"{type(error).__name__}: {error}"
        queue.end(job.id, states.FAILED, now(), f"Skuld itself: {why}")
        return Ended(states.FAILED, why)


def for_a_run(pipeline: Pipeline, config: SkuldConfig) -> Pipeline:
    # what Skuld's own settings mean for the modules. With the network check off here they don't check either: they would refuse, and the job would fail
    settings = {}
    if not config.network_check:
        settings = {step: {"network_check": False} for step in pipeline.steps if STEPS[step].checks_network}
    if config.verbose > 1:          # what only -vv shows, a module sends only when it is asked to
        settings = {step: {"verbose": config.verbose} | settings.get(step, {}) for step in pipeline.steps}
    settings = {step: extra | pipeline.settings.get(step, {}) for step, extra in settings.items()}
    return dataclasses.replace(pipeline, settings=pipeline.settings | settings)


def finished(job: Job, pipeline: Pipeline) -> list[StepResult]:
    # what an earlier start of this job finished (SkuldQueue.put_back), as far as it still is the same pipeline
    done = [StepResult(step=one["step"], outcome=one["outcome"], message=one["message"], folder=pathlib.Path(one["folder"]) if one["folder"] else None,
                       from_store=one["from_store"], seconds=one["seconds"]) for one in job.steps]
    return done if tuple(step.step for step in done) == pipeline.steps[:len(done)] and all(step.folder is None or step.folder.is_dir() for step in done) else []


def describe(step: StepResult) -> dict:
    return {"step": step.step, "outcome": step.outcome, "message": step.message, "seconds": round(step.seconds, 1),
            "folder": str(step.folder) if step.folder is not None else None, "from_store": step.from_store}
