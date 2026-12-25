# The modules as programs: how one is started, what its own config file sets, and commands that aren't a step of a pipeline. Every
# process of Skuld's starts here (its decision OR2: a crash in a module can't take Skuld down).
from Skuld.SkuldPipeline import Step
from common.settings import read_settings
import asyncio
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).parent.parent


def module_command(module: str) -> list[str]:
    # the same command as by hand, with the Python that runs Skuld. Tests put stand-ins here
    return [sys.executable, "-m", module]


def own_settings(step: Step) -> dict:
    # what the module's own config file sets
    return read_settings(None, REPO_ROOT / step.module / f"{step.module.lower()}_config.json")


async def start(module: str, *arguments: str, **pipes) -> asyncio.subprocess.Process:
    # a session of its own: Ctrl-C in the terminal reaches Skuld only, which then stops the module itself
    return await asyncio.create_subprocess_exec(*module_command(module), *arguments, cwd=REPO_ROOT, start_new_session=True, **pipes)


async def command(module: str, *arguments: str, patience: float | None = None) -> tuple[int, str, str]:
    # a module's command that isn't a step of a pipeline: its exit code, and what it said on stdout and stderr. patience: how many
    # seconds it gets; after that it is ended, which is a TimeoutError
    process = await start(module, *arguments, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        async with asyncio.timeout(patience):
            out, errors = await process.communicate()
    except (TimeoutError, asyncio.CancelledError):
        process.kill()
        await process.wait()
        raise
    return process.returncode, out.decode(errors="replace"), errors.decode(errors="replace")


async def mimir(*arguments: str) -> tuple[int, str]:
    # only Mimir writes the store (the project plan's S1), so this is its command too. Returns its exit code and the last line it said
    code, _, said = await command("Mimir", *arguments)
    lines = said.strip().splitlines()
    return code, lines[-1].removeprefix("mimir: error: ") if lines else ""
