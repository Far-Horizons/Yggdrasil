# Running one pipeline of one target: each step as a process of its own (decision OR2), its events read as they come, its
# results brought into the store right after it (OR6, OR7). What a failure means for the rest is decided here too.
#
# A step works in a folder of its own among the target's runs, whose name starts with a dot: known names, settings, the
# module's output, and every event it sent (events.jsonl). When the results are in the store that folder has become the
# run's folder; a step without results leaves it under failed/, to look into.
# A test run (decision TR1) keeps everything in the target's tests/ instead, and nothing of it goes into the store.
from Heimdall.HeimdallIO import TARGET_FILE
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldFolders import bring_in, free_path, keep_failure, new_folder
from Skuld.SkuldInputs import Inputs
from Skuld.SkuldModules import own_settings, start
from Skuld.SkuldPipeline import STEPS, Pipeline, Step, TargetPlan
from collections.abc import Callable, Sequence
from common.exit_codes import DONE, NETWORK, STALLED, STOPPED, USAGE
from dataclasses import dataclass, field
from datetime import datetime
import asyncio
import json
import pathlib

STOP_PATIENCE = 60.0            # seconds a step gets to stop and save, before it's ended by force
LONGEST_LINE = 64 * 1024 * 1024     # a report is one line, however many findings it has

WRONG_SETTINGS = "wrong settings"
# how a step can end. The first three have results (what they have of them)
OUTCOMES = {DONE: "done", STALLED: "stalled", STOPPED: "stopped", NETWORK: "network", USAGE: WRONG_SETTINGS}
WITH_RESULTS = ("done", "stalled", "stopped")
CRASHED, NOT_IMPORTED, SKIPPED = "crashed", "not imported", "skipped"


@dataclass
class StepResult:
    step: str
    outcome: str
    message: str = ""                       # why, when it isn't "done"
    folder: pathlib.Path | None = None      # the run's folder, or where a failed step's log is
    from_store: bool = False                # it worked with what the store last knew
    seconds: float = 0.0

    @property
    def has_results(self) -> bool:
        return self.outcome in WITH_RESULTS and self.folder is not None


@dataclass
class PipelineResult:
    target: str
    pipeline: str
    steps: list[StepResult] = field(default_factory=list)
    cut_short: bool = False         # told to stop before everything was done, however the step that was going on ended

    @property
    def outcome(self) -> str:
        # stopped and network end the whole pipeline; otherwise it is done, or something in it failed
        if self.cut_short:
            return "stopped"
        for whole in ("stopped", "network"):
            if any(step.outcome == whole for step in self.steps):
                return whole
        return "done" if all(step.outcome == "done" for step in self.steps) else "failed"

    @property
    def only_wrong_settings(self) -> bool:
        # settings that are wrong (or that the program doesn't allow) are still wrong in an hour: no extra try
        return self.outcome == "failed" and all(step.outcome in ("done", WRONG_SETTINGS) for step in self.steps)


def steps_of(pipeline: Pipeline, test: bool) -> list[str]:
    # nothing of a test goes into the store, so a step that works with the store has nothing to say about it
    return [name for name in pipeline.steps if not (test and STEPS[name].reads_store)]


class PipelineRun:
    """One run of a pipeline. on_event(step, event) gets everything the steps send, as it comes; stop() ends the run
    cleanly: the step that is going on saves what it has, and that still goes into the store.
    test: read the store as always (known names), but bring nothing into it. stall_minutes: how long a step may get no further.
    done: the steps an earlier start of the same job finished, before the network stopped it: it goes on after those."""

    def __init__(self, plan: TargetPlan, pipeline: Pipeline, on_event: Callable[[str, dict], None] = lambda step, event: None, now=datetime.now, test: bool = False,
                 stall_minutes: float = SkuldConfig.stall_minutes, done: Sequence[StepResult] = ()):
        self.plan, self.pipeline, self.on_event, self.now, self.test = plan, pipeline, on_event, now, test
        self.test_folder: pathlib.Path | None = None        # one for the whole test, with a folder per step in it
        self.result = PipelineResult(plan.target, pipeline.name, list(done))
        self.inputs = Inputs(plan, self.result.steps, test)
        if test:
            self.test_folder = next((step.folder.parent for step in done if step.folder is not None), None)      # a skipped step has none
        self.stall_after, self.moved_at, self.stuck = stall_minutes * 60, 0.0, False       # when the step last got further, and whether it was stopped for not doing so
        self.stopping = False
        self.process: asyncio.subprocess.Process | None = None

    async def run(self) -> PipelineResult:
        steps = steps_of(self.pipeline, self.test)
        for name in steps[len(self.result.steps):]:
            if self.stopping or self.result.outcome in ("stopped", "network"):
                break
            started = asyncio.get_running_loop().time()
            result = await self._step(name, STEPS[name])
            result.seconds = asyncio.get_running_loop().time() - started
            self.result.steps.append(result)
            self.on_event(name, {"event": "step_end", "outcome": result.outcome, "text": result.message, "from_store": result.from_store})
        done = [step.outcome for step in self.result.steps] == ["done"] * len(steps)
        self.result.cut_short = self.stopping and not done
        return self.result

    def stop(self) -> None:
        self.stopping = True
        self.instruct({"do": "stop"})

    def instruct(self, instruction: dict) -> None:
        # to the step that is going on (common.instructions)
        if self.process is not None and self.process.stdin is not None and not self.process.stdin.is_closing():
            self.process.stdin.write((json.dumps(instruction) + "\n").encode())

    # --- one step ---

    async def _step(self, name: str, step: Step) -> StepResult:
        folder = self._working_folder(name)
        self.on_event(name, {"event": "step", "folder": str(folder)})
        try:
            source, from_store = await self.inputs.source(step, folder)
        except LookupError as error:
            folder.rmdir()
            return StepResult(name, SKIPPED, str(error))
        output = folder / f"{step.makes}.json"
        code, crash = await self._run_module(name, step, folder, source, output)
        outcome = OUTCOMES.get(code, CRASHED)
        message = "" if outcome == "done" else crash
        if self.stuck and outcome != "done":
            # stopped by us, not by me: the other steps go on with what it has
            outcome = "stalled" if outcome == "stopped" else outcome
            message = f"it got no further for {self.stall_after / 60:g} minutes, so it was stopped"
        if self.test:
            if outcome == "done" and not output.is_file():
                outcome, message = CRASHED, f"it said it was done, but left no {output.name}"
            return StepResult(name, outcome, message, folder, from_store)
        if outcome in WITH_RESULTS and output.is_file():
            problem, folder = await bring_in(self.plan, folder, output)
            if problem is None:
                return StepResult(name, outcome, message, folder, from_store)
            outcome, message = NOT_IMPORTED, problem
        elif outcome == "done":
            outcome, message = CRASHED, f"it said it was done, but left no {output.name}"
        return StepResult(name, outcome, message, keep_failure(self.plan, folder), from_store)

    def _working_folder(self, name: str) -> pathlib.Path:
        if self.test:
            if self.test_folder is None:
                self.test_folder = free_path(self.plan.folder / "tests" / f"{self.now():%Y%m%d-%H%M%S}-{self.pipeline.name}")
            return new_folder(self.test_folder / name)      # there is one already when the network stopped this step the first time
        return new_folder(self.plan.folder / "runs" / f".{self.now():%Y%m%d-%H%M%S}-{self.pipeline.name}-{name}")

    async def _run_module(self, name: str, step: Step, folder: pathlib.Path, source: pathlib.Path | None, output: pathlib.Path) -> tuple[int, str]:
        # runs the module to its end. Returns its exit code, and the last thing it said when that wasn't 0
        settings = folder / "settings.json"
        settings.write_text(json.dumps(self._settings(name, step), indent=2) + "\n")
        arguments = [str(source)] if source is not None else []
        arguments += self.inputs.arguments(step, folder)
        arguments += ["--target", str(self.plan.folder / TARGET_FILE), "-c", str(settings), step.output_flag, str(output), "--output", "events"]
        last_warning, far = "", None
        self.stuck, self.moved_at = False, asyncio.get_running_loop().time()
        with open(folder / "events.jsonl", "wb") as log, open(folder / "stderr.txt", "wb") as errors:
            self.process = await start(step.module, *arguments, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=errors, limit=LONGEST_LINE)
            if self.stopping:
                self.instruct({"do": "stop"})       # asked for while it was starting
            watchdog = asyncio.create_task(self._end_by_force())
            try:
                async for line in self.process.stdout:
                    log.write(line)
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if event.get("event") == "warning":
                        last_warning = event.get("text", "")
                    # a sign of life every second isn't getting further: that is another number, or something that happened
                    now = [event.get(what) for what in ("event", "phase", "done", "note")] if event.get("event") == "progress" else None
                    if now is None or now != far:
                        self.moved_at, far = asyncio.get_running_loop().time(), now
                    self.on_event(name, event)
                code = await self.process.wait()
            finally:
                watchdog.cancel()
                await self._put_down(self.process)
                self.process = None
        said = (folder / "stderr.txt").read_text(errors="replace").strip()
        if not said:
            (folder / "stderr.txt").unlink()
        return code, said.splitlines()[-1] if said else last_warning

    async def _end_by_force(self) -> None:
        # a step that was told to stop and doesn't: kill, which modules also take as "stop", then kill -9
        while not self.stopping:
            await asyncio.sleep(0.2)
            if asyncio.get_running_loop().time() - self.moved_at > self.stall_after:
                self.stuck = True
                self.instruct({"do": "stop"})
                break
        for end in ("terminate", "kill"):
            await asyncio.sleep(STOP_PATIENCE)
            if self.process is not None and self.process.returncode is None:
                getattr(self.process, end)()

    @staticmethod
    async def _put_down(process: asyncio.subprocess.Process) -> None:
        # nobody listens to it any more (its log couldn't be written: a full disk). Left alone it would go on without us, next
        # to whatever starts then
        if process.returncode is not None:
            return
        process.terminate()
        try:
            await asyncio.wait_for(process.communicate(), STOP_PATIENCE)
        except TimeoutError:
            process.kill()
            await process.wait()

    def _settings(self, name: str, step: Step) -> dict:
        # the module's own config file, with the pipeline's settings over it, and Skuld's over those
        return own_settings(step) | self.pipeline.settings.get(name, {}) | step.settings
