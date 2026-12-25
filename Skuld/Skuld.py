# Running Skuld. `skuld service` is the part that keeps running; the other commands talk to it over its socket, read its
# database, or (add, and run when there is no service) do their work themselves.
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallIO import NAME_RE, load_target, target_file
from Skuld import SkuldCLI
from Skuld import SkuldQueue as states
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldControl import NotRunning, ask, listen, socket_path
from Skuld.SkuldInstall import install
from Skuld.SkuldNotify import Notifier, message_about, message_in
from Skuld.SkuldPipeline import STEPS, load_plan, write_template
from Skuld.SkuldQueue import OnlyOne, SkuldQueue, utc_now
from Skuld.SkuldResolvers import ResolverList
from Skuld.SkuldSignatures import SignatureLists
from Skuld.SkuldRunner import PipelineResult, PipelineRun, rescue, store_problem
from Skuld.SkuldService import SkuldService, describe, for_a_run
from common.console import Console, format_duration
from common.exit_codes import CRASH, DONE, NETWORK, STOPPED, settings_or_exit, usage_error
from datetime import datetime
import asyncio
import pathlib
import shlex
import signal
import sys

SIGNALS = (signal.SIGINT, signal.SIGTERM)


def target_folder(name: str) -> pathlib.Path:
    # a target by its name, with a target.toml that loads: everything Skuld starts goes through its rules
    if not NAME_RE.fullmatch(name):
        raise ValueError(f"{name!r} isn't a target's name")
    heimdall = HeimdallConfig.from_json()
    load_target(name, heimdall)
    return target_file(name, heimdall).parent


# --- a run here, without the service ---

class Follower:
    """Shows a run in the terminal: a line per step, warnings, and where it is now."""

    def __init__(self, console: Console):
        self.console = console

    def __call__(self, step: str, event: dict) -> None:
        kind = event.get("event")
        if kind == "step":
            self.console.info(f"{step}: started")
        elif kind == "warning":
            self.console.info(f"{step}: {event.get('text', '')}")
        elif kind == "progress":
            self.console.status(f"{step}: {how_far(event)}")
        elif kind == "report":
            self.console.info(f"{step}: {event.get('headline', '')}")
        elif kind == "step_end":
            text = f" ({event['text']})" if event.get("text") else ""
            basis = ", on what the store last knew" if event.get("from_store") else ""
            self.console.info(f"{step}: {event['outcome']}{basis}{text}")


def how_far(doing: dict) -> str:
    done, total = doing.get("done", 0), doing.get("total")
    return f"{doing.get('phase')} {done:,}" + (f"/{total:,}" if total else "") + (f", {doing['note']}" if doing.get("note") else "")


def summary(result: PipelineResult) -> list[str]:
    lines = [f"{result.target} {result.pipeline}: {result.outcome}"]
    for step in result.steps:
        lines.append(f"  {step.step}: {step.outcome} in {format_duration(step.seconds)}" + (f"  {step.folder}" if step.folder else ""))
    return lines


def tell(console: Console, message: tuple[str, str, bool] | None) -> None:
    # what the service would show on the desktop. In the terminal: a report that is in the store counts as told
    if message is not None:
        console.info("\n  ".join([message[0], *message[1].splitlines()]))


async def follow(run: PipelineRun, console: Console) -> PipelineResult:
    loop = asyncio.get_running_loop()
    for sig in SIGNALS:
        loop.add_signal_handler(sig, run.stop)
    try:
        for line, folder in await rescue(run.plan):
            console.info(line)
            tell(console, message_in(folder) if folder is not None else None)
        return await run.run()
    finally:
        for sig in SIGNALS:
            loop.remove_signal_handler(sig)


def run_run(args, config: SkuldConfig) -> int:
    def find():
        plan = load_plan(target_folder(args.target))
        if args.pipeline not in plan.pipelines:
            raise ValueError(f"{args.target} has no pipeline called {args.pipeline!r}; it has {', '.join(plan.pipelines)}")
        return plan, plan.pipelines[args.pipeline]
    plan, pipeline = settings_or_exit("skuld", find)
    try:
        reply = ask(socket_path(config.db_path), "run", target=args.target, pipeline=args.pipeline, test=args.test)
    except NotRunning:
        return run_here(plan, pipeline, config, args.test)
    paused = "; the queue is paused, `skuld resume` starts it" if reply["paused"] else ""
    print(f"job {reply['job']['id']} is number {reply['place']} in the service's queue{paused} (`skuld status` follows it)" + (f"; a test, its files go to {plan.folder / 'tests'}" if args.test else ""))
    return DONE


def keep_after_all(plan, result: PipelineResult) -> list[str]:
    # after a test: how to bring its results into the store when they turn out right. In the order they were made, so the
    # store links a takeover run to the resolved run it read
    files = [step.folder / f"{STEPS[step.step].makes}.json" for step in result.steps if step.has_results]
    files = [str(path) for path in files if path.is_file()]
    if not files:
        return []
    return ["a test: nothing went into the store. To keep it after all:", "  " + shlex.join(["mimir", "import", "--target", plan.target, *files])]


def run_here(plan, pipeline, config: SkuldConfig, test: bool) -> int:
    # the same as the service does for one job, in this terminal; it's in the history, and counts for the schedule unless
    # it's a test
    console = Console()
    if (problem := store_problem()) is not None:
        raise ValueError(problem)
    with OnlyOne(config.db_path):
        resolvers = ResolverList(config)
        if resolvers.takers(pipeline) and resolvers.due():
            _, said = asyncio.run(resolvers.refresh())
            console.info(said)
            if not resolvers.there:
                raise ValueError(f"there is no resolver list to spread the lookups over ({config.resolvers_path})")
        signatures = SignatureLists(config)
        if signatures.takers(pipeline):
            worked, said = asyncio.run(signatures.refresh(pipeline))
            if said:
                console.info(f"signatures: {said}" if worked else f"the lists of signatures couldn't be updated: {said}; the old ones are still used")
        queue = SkuldQueue(config.db_path)
        queue.cut_off(utc_now())
        waiting = queue.waiting(plan.target, pipeline.name, test)
        job = waiting or queue.add(plan.target, pipeline.name, utc_now(), by_hand=True, test=test, priority=pipeline.priority)
        queue.start(job.id, utc_now())
        result = asyncio.run(follow(PipelineRun(plan, for_a_run(resolvers.given_to(pipeline), config), on_event=Follower(console), test=test, stall_minutes=config.stall_minutes), console))
        why = "; ".join(f"{step.step}: {step.message}" for step in result.steps if step.message)
        queue.end(job.id, states.FAILED if result.outcome == "network" else result.outcome, utc_now(), why, [describe(step) for step in result.steps], no_retry=result.only_wrong_settings)
        queue.close()
    console.end_status()
    tell(console, message_about(result))
    print("\n".join(summary(result) + (keep_after_all(plan, result) if test else [])))
    return {"done": DONE, "stopped": STOPPED, "network": NETWORK}.get(result.outcome, CRASH)


# --- the service ---

def run_service(args, config: SkuldConfig) -> int:
    async def serve(queue: SkuldQueue) -> None:
        service = SkuldService(config, queue, say=lambda line: print(line, flush=True), notify=Notifier(config.notifications))
        loop = asyncio.get_running_loop()
        for sig in SIGNALS:
            loop.add_signal_handler(sig, service.close)
        path = socket_path(config.db_path)
        server = await listen(service, path)
        print(f"Skuld is running; `skuld status` shows what it does (socket {path})", flush=True)
        try:
            await service.run()
        finally:
            server.close()
            path.unlink(missing_ok=True)
    # a `skuld run` in a terminal is waited for. Ending because of it would leave the service off for good: systemd doesn't start
    # it again after a mistake, which is what this would look like. Another service is one
    by_hand = OnlyOne(config.db_path).taken_by() == "run"
    if by_hand:
        print("a run by hand is going on; the service starts when that is done", flush=True)
    with OnlyOne(config.db_path, who="service", wait=by_hand):
        queue = SkuldQueue(config.db_path)
        try:
            asyncio.run(serve(queue))
        finally:
            queue.close()
    return DONE


# --- asking the service, or its database ---

def moment(text: str | datetime | None) -> str:
    # in this machine's own time: these lines are for me
    if text is None:
        return "-"
    when = datetime.fromisoformat(text) if isinstance(text, str) else text
    return when.astimezone().strftime("%a %d %b %H:%M")


def named(job: dict) -> str:
    return f"{job['target']} {job['pipeline']}" + (" (test)" if job["test"] else "")


def queue_lines(jobs: list[dict]) -> list[str]:
    lines = []
    for place, job in enumerate(jobs, 1):
        why = "by hand" if job["by_hand"] else "second try" if job["retry"] else f"due {moment(job['due'])}"
        lines.append(f"  {place}. {named(job)}  (job {job['id']}, {why})")
    return lines


def run_status(args, config: SkuldConfig) -> int:
    status = ask(socket_path(config.db_path), "status")
    running = status["running"]
    if running is None:
        print("nothing runs now")
    else:
        far = f": {how_far(running)}" if running.get("phase") else ""
        print(f"running: {named(running)} (job {running['id']}) since {moment(running['started_at'])}, {running.get('step', 'starting')}{far}")
    if status["paused"]:
        print("paused: nothing new starts until `skuld resume`")
    if status["store_problem"]:
        print(f"waiting for the store: {status['store_problem']}")
    if status["network_problem"]:
        print(f"waiting for the network: {status['network_problem']}")
    if status["list_problem"]:
        print(f"the resolver list is old: {status['list_problem']}")
    for problem in status["problems"].values():
        print(f"problem: {problem}")
    if status["queue"]:
        print("\n".join(["waiting:", *queue_lines(status["queue"])]))
    if status["coming"]:
        print("coming:")
        for one in status["coming"]:
            print(f"  {moment(one['due'])}  {one['target']} {one['pipeline']}" + ("  (second try)" if one["retry"] else ""))
    return DONE


def run_queue(args, config: SkuldConfig) -> int:
    print("\n".join(queue_lines(ask(socket_path(config.db_path), "status")["queue"])) or "nothing is waiting")
    return DONE


def run_move(args, config: SkuldConfig) -> int:
    print("\n".join(queue_lines(ask(socket_path(config.db_path), "move", job=args.job, place=args.place)["queue"])))
    return DONE


def run_cancel(args, config: SkuldConfig) -> int:
    job = ask(socket_path(config.db_path), "cancel", job=args.job)["job"]
    print(f"{named(job)}: " + ("stopping, it keeps what it found" if job["started_at"] else "taken out of the queue"))
    return DONE


def run_pause(args, config: SkuldConfig) -> int:
    running = ask(socket_path(config.db_path), "pause")["running"]
    print("paused: nothing new starts" + (f"; {named(running)} goes on (`skuld cancel {running['id']}` stops it)" if running else ""))
    return DONE


def run_resume(args, config: SkuldConfig) -> int:
    ask(socket_path(config.db_path), "resume")
    print("going on")
    return DONE


def run_log(args, config: SkuldConfig) -> int:
    if not pathlib.Path(config.db_path).is_file():
        raise ValueError("nothing ran yet")
    queue = SkuldQueue(config.db_path)
    for job in queue.history(args.target, args.limit):
        took = f" in {format_duration((job.ended_at - job.started_at).total_seconds())}" if job.started_at else ""
        print(f"{moment(job.started_at or job.ended_at)}  {job.name}: {job.state}{took}  (job {job.id})" + (f"  {job.message}" if job.message and not job.steps else ""))
        for step in job.steps:
            print(f"    {step['step']}: {step['outcome']}" + (f": {step['message']}" if step["message"] else "") + (f"  {step['folder']}" if step["folder"] else ""))
    queue.close()
    return DONE


def run_add(args, config: SkuldConfig) -> int:
    path = write_template(target_folder(args.target))
    print(f"created {path}\nput what you know in known.txt next to it, and look at how often each pipeline runs. "
          f"A running service starts with it within a minute; `skuld pause` first if that's too soon")
    return DONE


def run_install(args, config: SkuldConfig) -> int:
    print("\n".join(install()))
    return DONE


COMMANDS = {"add": run_add, "install": run_install, "run": run_run, "status": run_status, "queue": run_queue, "move": run_move, "cancel": run_cancel,
            "pause": run_pause, "resume": run_resume, "log": run_log, "service": run_service}


def main() -> None:
    args = SkuldCLI.parse_args()
    config = settings_or_exit("skuld", lambda: SkuldCLI.build_config(args))
    try:
        code = COMMANDS[args.command](args, config)
    except (ValueError, NotRunning) as error:
        usage_error("skuld", error)
    sys.exit(code)


if __name__ == "__main__":
    # `python -m Skuld.Skuld`; the usual ways in are `skuld` and `python -m Skuld` (__main__.py)
    main()
