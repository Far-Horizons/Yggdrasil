# Running one pipeline of one target: each step as a process of its own (decision OR2), its events read as they come, its
# results brought into the store right after it (OR6, OR7). What a failure means for the rest is decided here too.
#
# A step works in a folder of its own among the target's runs, whose name starts with a dot: known names, settings, the
# module's output, and every event it sent (events.jsonl). When the results are in the store that folder has become the
# run's folder; a step without results leaves it under failed/, to look into.
# A test run (decision TR1) keeps everything in the target's tests/ instead, and nothing of it goes into the store.
from Heimdall.HeimdallIO import TARGET_FILE
from Mimir.MimirConfig import MimirConfig
from Mimir.MimirQuery import MimirQuery, NeedsRebuild, unusable
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldPipeline import COLLECTED, RESOLVED, STEPS, Pipeline, Step, TargetPlan
from collections.abc import Callable, Sequence
from common.exit_codes import DONE, NETWORK, STALLED, STOPPED, USAGE
from dataclasses import dataclass, field
from datetime import datetime
import asyncio
import json
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).parent.parent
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


def module_command(module: str) -> list[str]:
    # the same command as by hand, with the Python that runs Skuld. Tests put stand-ins here
    return [sys.executable, "-m", module]


def free_path(path: pathlib.Path) -> pathlib.Path:
    # path, or with -2, -3, ... behind it when there is one already
    free, n = path, 1
    while free.exists():
        n += 1
        free = path.with_name(f"{path.name}-{n}")
    return free


def own_settings(step: Step) -> dict:
    # what the module's own config file sets
    path = REPO_ROOT / step.module / f"{step.module.lower()}_config.json"
    try:
        return json.loads(path.read_text()) if path.is_file() else {}
    except ValueError as error:
        raise ValueError(f"{path} isn't valid JSON: {error}") from None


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
        if test:
            self.test_folder = next((step.folder.parent for step in done if step.folder is not None), None)      # a skipped step has none
        self.stall_after, self.moved_at, self.stuck = stall_minutes * 60, 0.0, False       # when the step last got further, and whether it was stopped for not doing so
        self.stopping = False
        self.process: asyncio.subprocess.Process | None = None

    async def run(self) -> PipelineResult:
        # nothing of a test goes into the store, so a step that works with the store has nothing to say about it
        steps = [name for name in self.pipeline.steps if not (self.test and STEPS[name].reads_store)]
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
            source, from_store = await self._input(step, folder)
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
            folder = free_path(self.test_folder / name)      # there is one already when the network stopped this step the first time
            folder.mkdir(parents=True)
            return folder
        folder = free_path(self.plan.folder / "runs" / f".{self.now():%Y%m%d-%H%M%S}-{self.pipeline.name}-{name}")
        folder.mkdir(parents=True)
        return folder

    async def _input(self, step: Step, folder: pathlib.Path) -> tuple[pathlib.Path | None, bool]:
        # the file a step reads, and whether it is the store's knowledge instead of a fresh run (decision OR6).
        # A complete run is read as it is; one that stopped halfway is in the store by now, so the store's knowledge has
        # what it found and, for the names it didn't reach, what was known before
        if step.reads_store and not self._store_knows_the_target():
            raise LookupError("there is nothing in the store yet for it to look at")
        if step.needs is None:
            return None, False
        makers = [result for result in self.result.steps if STEPS[result.step].makes == step.needs]
        if self.test and makers and makers[-1].has_results and (makers[-1].folder / f"{step.needs}.json").is_file():
            return makers[-1].folder / f"{step.needs}.json", False      # also half a run: it isn't in the store
        if makers and makers[-1].has_results and makers[-1].outcome == "done":
            return makers[-1].folder / f"{step.needs}.json", False
        if step.needs != RESOLVED:
            # the store can't hand this one over as a file. What a run that stopped halfway did find is worth going on with
            if makers and makers[-1].has_results:
                return makers[-1].folder / f"{step.needs}.json", False
            raise LookupError(f"there is nothing for it to read: {' and '.join(maker.step for maker in makers) or 'no step'} made no {step.needs} file")
        known = folder / "input.json"
        code, said = await mimir("export", self.plan.target, "--output", str(known))
        if code != DONE:
            raise LookupError(f"there is nothing for it to read: no fresh {step.needs} file, and {said or 'nothing in the store'}")
        return known, True

    async def _run_module(self, name: str, step: Step, folder: pathlib.Path, source: pathlib.Path | None, output: pathlib.Path) -> tuple[int, str]:
        # runs the module to its end. Returns its exit code, and the last thing it said when that wasn't 0
        settings = folder / "settings.json"
        settings.write_text(json.dumps(self._settings(name, step), indent=2) + "\n")
        arguments = [str(source)] if source is not None else []
        if step.takes_known is not None:
            known = folder / "known.txt"
            write_names(known, self.known_names())
            arguments += [step.takes_known, str(known)] if step.takes_known else [str(known)]
        for flag, name_of in ((step.takes_collected, "collected.txt"), (step.words_flag, "words.txt")):
            names = self.collected_names() if flag is not None else set()
            if names:
                write_names(folder / name_of, names)
                arguments += [flag, str(folder / name_of)]
        if step.previous_flag is not None:
            previous = self._last_file(step.makes)
            if previous is not None:
                arguments += [step.previous_flag, str(previous)]
        command = [*module_command(step.module), *arguments, "--target", str(self.plan.folder / TARGET_FILE), "-c", str(settings),
                   step.output_flag, str(output), "--output", "events"]
        last_warning, far = "", None
        self.stuck, self.moved_at = False, asyncio.get_running_loop().time()
        with open(folder / "events.jsonl", "wb") as log, open(folder / "stderr.txt", "wb") as errors:
            # a session of its own: Ctrl-C in the terminal reaches Skuld only, which then stops the step itself
            self.process = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                                stderr=errors, cwd=REPO_ROOT, start_new_session=True, limit=LONGEST_LINE)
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

    def _store_knows_the_target(self) -> bool:
        try:
            with MimirQuery(MimirConfig.from_json().db_path) as store:
                return bool(store.runs(self.plan.target))
        except NeedsRebuild:
            raise
        except ValueError:
            return False

    def _last_file(self, made: str) -> pathlib.Path | None:
        # the newest file of this format among the target's runs, for a step that goes on from its own last time (Vor's CO8)
        try:
            with MimirQuery(MimirConfig.from_json().db_path) as store:
                folders = [run.folder for run in store.runs(self.plan.target) if run.format == made]
        except NeedsRebuild:
            raise
        except ValueError:
            return None
        path = self.plan.folder / "runs" / folders[-1] / f"{made}.json" if folders else None
        return path if path is not None and path.is_file() else None

    def collected_names(self) -> set[str]:
        # every name an outside source ever gave (Vor). They may not exist: Huginn finds that out, and Proteus only takes
        # their words (its decision CO10). In a test Vor's names aren't in the store, so they come from its own file
        names = set()
        if self.test:
            for result in self.result.steps:
                path = result.folder / f"{COLLECTED}.json" if STEPS[result.step].makes == COLLECTED and result.has_results else None
                if path is not None and path.is_file():
                    names |= {one["name"] for one in json.loads(path.read_text())["names"]}
        try:
            with MimirQuery(MimirConfig.from_json().db_path) as store:
                names |= set(store.collected(self.plan.target))
        except NeedsRebuild:
            raise
        except ValueError:
            pass
        return names

    def known_names(self) -> set[str]:
        # decision OR5: the target's file of known names, and every name the store has seen existing
        names = set(self.plan.known.read_text().split()) if self.plan.known is not None else set()
        try:
            with MimirQuery(MimirConfig.from_json().db_path) as store:
                names |= set(store.ever_existed(self.plan.target))
        except NeedsRebuild:
            raise
        except ValueError:
            pass        # no store yet, or nothing of this target in it: its first run
        return names


def write_names(path: pathlib.Path, names: set[str]) -> None:
    path.write_text("".join(f"{name}\n" for name in sorted(names)))


# --- the store and the folders ---

def store_problem() -> str | None:
    # why the store can't be used at all, if that is so
    return unusable(MimirConfig.from_json().db_path)


async def mimir(*arguments: str) -> tuple[int, str]:
    # only Mimir writes the store (the project plan's S1), so this is its command too. Returns its exit code and the last line it said
    code, _, said = await command("Mimir", *arguments)
    lines = said.strip().splitlines()
    return code, lines[-1].removeprefix("mimir: error: ") if lines else ""


async def command(module: str, *arguments: str, patience: float | None = None) -> tuple[int, str, str]:
    # a module's command that isn't a step of a pipeline: its exit code, and what it said on stdout and stderr. patience: how many
    # seconds it gets; after that it is ended, which is a TimeoutError
    process = await asyncio.create_subprocess_exec(*module_command(module), *arguments, stdin=asyncio.subprocess.DEVNULL,
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, cwd=REPO_ROOT, start_new_session=True)
    try:
        async with asyncio.timeout(patience):
            out, errors = await process.communicate()
    except (TimeoutError, asyncio.CancelledError):
        process.kill()
        await process.wait()
        raise
    return process.returncode, out.decode(errors="replace"), errors.decode(errors="replace")


async def bring_in(plan: TargetPlan, folder: pathlib.Path, output: pathlib.Path) -> tuple[str | None, pathlib.Path]:
    # into the store where it stands: the folder gets its real name there. It is found back by what a new name doesn't
    # change: its inode. Returns the problem (None: it's in), and where the folder is now
    inode = folder.stat().st_ino
    code, said = await mimir("import", "--in-place", "--target", str(plan.folder / TARGET_FILE), str(output))
    if code != DONE:
        return said or f"mimir ended with code {code}", folder
    return None, next(run for run in folder.parent.iterdir() if run.stat().st_ino == inode)


def keep_failure(plan: TargetPlan, folder: pathlib.Path) -> pathlib.Path:
    # out of the runs, to look into: its log says what went wrong
    kept = free_path(plan.folder / "failed" / folder.name.removeprefix("."))
    kept.parent.mkdir(exist_ok=True)
    folder.rename(kept)
    return kept


async def rescue(plan: TargetPlan) -> list[tuple[str, pathlib.Path | None]]:
    # what a Skuld that was killed left half done: a step's folder still starts with a dot. The module noticed that nobody
    # was there any more and saved what it had, so that is brought in after all; the rest goes to failed/.
    # Returns a line per folder, and where it is now when it was brought in: a report in it was never told. Only when nothing runs
    said, runs = [], plan.folder / "runs"
    for folder in sorted(runs.glob(".*")) if runs.is_dir() else []:
        output = next((path for path in (folder / f"{step.makes}.json" for step in STEPS.values()) if path.is_file()), None)
        problem, now_at = await bring_in(plan, folder, output) if output is not None else ("it has no results", folder)
        if problem is None:
            said.append((f"brought in {now_at.name}, from a run that was cut off", now_at))
        else:
            said.append((f"moved a run that was cut off to {keep_failure(plan, folder)}: {problem}", None))
    return said
