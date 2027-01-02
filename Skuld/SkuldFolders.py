# Where a run's files go: the folder a step works in, and what becomes of it. Its name starts with a dot while the step is going on.
# Brought into the store it gets its real name, among the target's runs; without results it goes to failed/, to look into.
from Heimdall.HeimdallIO import TARGET_FILE
from Skuld.SkuldModules import command, mimir
from Skuld.SkuldPipeline import STEPS, TargetPlan
from common.exit_codes import DONE
import pathlib


def free_path(path: pathlib.Path) -> pathlib.Path:
    # path, or with -2, -3, ... behind it when there is one already
    free, n = path, 1
    while free.exists():
        n += 1
        free = path.with_name(f"{path.name}-{n}")
    return free


def new_folder(path: pathlib.Path) -> pathlib.Path:
    folder = free_path(path)
    folder.mkdir(parents=True)
    return folder


async def bring_in(plan: TargetPlan, folder: pathlib.Path, output: pathlib.Path) -> tuple[str | None, pathlib.Path]:
    # into the store where it stands: the folder gets its real name there. It is found back by what a new name doesn't
    # change: its inode. Returns the problem (None: it's in), and where the folder is now
    inode = folder.stat().st_ino
    code, said = await mimir("import", "--in-place", "--target", str(plan.folder / TARGET_FILE), str(output))
    if code != DONE:
        return said or f"mimir ended with code {code}", folder
    now_at = next(run for run in folder.parent.iterdir() if run.stat().st_ino == inode)
    await mark(plan, now_at / output.name)
    return None, now_at


async def mark(plan: TargetPlan, output: pathlib.Path) -> None:
    # only now: marked before, a result that never reached the store would count as read. When it goes wrong, or Skuld is killed in between, the same
    # texts are read once more, which costs time and nothing else. So it is no failure of the step
    step = next((step for step in STEPS.values() if step.marks and f"{step.makes}.json" == output.name), None)
    if step is not None:
        await command(step.module, "mark", "--target", str(plan.folder / TARGET_FILE), str(output))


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
