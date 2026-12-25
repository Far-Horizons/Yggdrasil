# One job from start to end: the lists its modules need, running it, and writing down how it ended. The service does this for every
# job in the queue, and `skuld run` for one, in a terminal. What is theirs is when a job starts and who hears about it.
from Skuld import SkuldQueue as states
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldNotify import message_about
from Skuld.SkuldPipeline import STEPS, Pipeline
from Skuld.SkuldQueue import Job, SkuldQueue, utc_now
from Skuld.SkuldResolvers import ResolverList
from Skuld.SkuldRunner import PipelineResult, PipelineRun, StepResult
from Skuld.SkuldSignatures import SignatureLists
from collections.abc import Callable
from dataclasses import dataclass
import dataclasses
import pathlib


@dataclass
class Ended:
    """How a job ended."""
    state: str | None                               # one of SkuldQueue's; None: it isn't over, it was put back
    why: str = ""
    result: PipelineResult | None = None            # None: it broke down in Skuld itself, and why says how
    message: tuple[str, str, bool] | None = None    # what Argus found worth telling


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


def describe(step: StepResult) -> dict:
    return {"step": step.step, "outcome": step.outcome, "message": step.message, "seconds": round(step.seconds, 1),
            "folder": str(step.folder) if step.folder is not None else None, "from_store": step.from_store}
