# Running Skuld. `skuld service` is the part that keeps running; the other commands talk to it over its socket, read its
# database, or (add, and run when there is no service) do their work themselves.
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallIO import NAME_RE, load_target, target_file
from Skuld import SkuldCLI
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldControl import NotRunning, ask, listen, socket_path
from Skuld.SkuldInstall import install
from Skuld.SkuldJob import Ended, Lists, carry_out, for_a_run
from Skuld.SkuldNotify import Notifier, message_in
from Skuld.SkuldPipeline import STEPS, load_plan, write_template
from Skuld.SkuldQueue import Job, OnlyOne, SkuldQueue, utc_now
from Skuld.SkuldDisplay import Spinner, far_in_words, in_rich, log_view, moment, named, queue_table, run_display, service_view, show, watch_display, why_queued
from Skuld.SkuldFolders import rescue
from Skuld.SkuldInputs import store_problem
from Skuld.SkuldRunner import PipelineResult, PipelineRun, steps_of
from Skuld.SkuldService import SkuldService
from common.console import Console, format_duration
from common.exit_codes import CRASH, DONE, NETWORK, STOPPED, settings_or_exit, usage_error
from common.text import safe
import asyncio
import pathlib
import shlex
import signal
import sys
import time

SIGNALS = (signal.SIGINT, signal.SIGTERM)
LOOK_AGAIN = 1.0        # seconds between two looks of `skuld watch`


def say(text: str) -> None:
    # at once, also into a log. What a module said can hold what a target sent
    print(safe(text), flush=True)


def target_folder(name: str) -> pathlib.Path:
    # a target by its name, with a target.toml that loads: everything Skuld starts goes through its rules
    if not NAME_RE.fullmatch(name):
        raise ValueError(f"{name!r} isn't a target's name")
    heimdall = HeimdallConfig.from_json()
    load_target(name, heimdall)
    return target_file(name, heimdall).parent


# --- a run here, without the service ---

def summary(result: PipelineResult) -> list[str]:
    lines = [f"{result.target} {result.pipeline}: {result.outcome}"]
    for step in result.steps:
        lines.append(f"  {step.step}: {step.outcome} in {format_duration(step.seconds)}" + (f"  {step.folder}" if step.folder else ""))
    return lines


async def follow(job: Job, run: PipelineRun, queue: SkuldQueue, display) -> Ended:
    async def clean_up() -> None:
        for line, folder in await rescue(run.plan):
            display.info(line)
            message = message_in(folder) if folder is not None else None
            if message is not None:         # what the service would show on the desktop: a report in the store counts as told
                display.tell(message)
    loop = asyncio.get_running_loop()
    for sig in SIGNALS:
        loop.add_signal_handler(sig, run.stop)
    try:
        await clean_up()
        ended = await carry_out(job, run, queue)
        if ended.result is None:
            await clean_up()
        return ended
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
    say(f"job {reply['job']['id']} is number {reply['place']} in the service's queue{paused} (`skuld status` follows it)" + (f"; a test, its files go to {plan.folder / 'tests'}" if args.test else ""))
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
        lists = Lists(config, lambda title, text: console.info(f"{title}: {text}"), console.info)
        why_not = asyncio.run(lists.ready(pipeline))
        if why_not is not None:
            raise ValueError(f"{why_not} ({config.resolvers_path})")
        name = f"{plan.target} {pipeline.name}" + (" (test)" if test else "")
        display = run_display(config, name, steps_of(pipeline, test))
        going = PipelineRun(plan, for_a_run(lists.given_to(pipeline), config), on_event=display, test=test, stall_minutes=config.stall_minutes)
        queue = SkuldQueue(config.db_path)
        queue.cut_off(utc_now())
        waiting = queue.waiting(plan.target, pipeline.name, test)
        job = waiting or queue.add(plan.target, pipeline.name, utc_now(), by_hand=True, test=test, priority=pipeline.priority)
        queue.start(job.id, utc_now())
        started = time.monotonic()
        try:
            ended = asyncio.run(follow(job, going, queue, display))
        finally:
            display.close()
            queue.close()
    if ended.result is None:
        display.error(f"{plan.target} {pipeline.name}: failed in Skuld itself: {ended.why}")
        return CRASH
    display.finish(ended.result, time.monotonic() - started, ended.message)
    # the dashboard says it all already, unless the output goes somewhere else
    said = summary(ended.result) if not (in_rich(config, sys.stderr) and sys.stdout.isatty()) else []
    if test:
        said += keep_after_all(plan, ended.result)
    if said:
        say("\n".join(said))
    return {"done": DONE, "stopped": STOPPED, "network": NETWORK}.get(ended.result.outcome, CRASH)


# --- the service ---

def run_service(args, config: SkuldConfig) -> int:
    async def serve(queue: SkuldQueue) -> None:
        service = SkuldService(config, queue, say=say, notify=Notifier(config.notifications))
        loop = asyncio.get_running_loop()
        for sig in SIGNALS:
            loop.add_signal_handler(sig, service.close)
        path = socket_path(config.db_path)
        server = await listen(service, path)
        say(f"Skuld is running; `skuld status` shows what it does (socket {path})")
        try:
            await service.run()
        finally:
            server.close()
            path.unlink(missing_ok=True)
    # a `skuld run` in a terminal is waited for. Ending because of it would leave the service off for good: systemd doesn't start
    # it again after a mistake, which is what this would look like. Another service is one
    by_hand = OnlyOne(config.db_path).taken_by() == "run"
    if by_hand:
        say("a run by hand is going on; the service starts when that is done")
    with OnlyOne(config.db_path, who="service", wait=by_hand):
        queue = SkuldQueue(config.db_path)
        try:
            asyncio.run(serve(queue))
        finally:
            queue.close()
    return DONE


# --- asking the service, or its database ---

def queue_lines(jobs: list[dict]) -> list[str]:
    lines = []
    for place, job in enumerate(jobs, 1):
        lines.append(f"  {place}. {named(job)}  (job {job['id']}, {why_queued(job)})")
    return lines


def say_queue(jobs: list[dict], config: SkuldConfig) -> None:
    if jobs and in_rich(config, sys.stdout):
        show(queue_table(jobs))
    else:
        say("\n".join(queue_lines(jobs)) or "nothing is waiting")


def run_status(args, config: SkuldConfig) -> int:
    if in_rich(config, sys.stdout):
        show(service_view(ask(socket_path(config.db_path), "watch"), utc_now(), config.verbose, Spinner("dots", style="cyan")))
        return DONE
    status = ask(socket_path(config.db_path), "status")
    running = status["running"]
    if running is None:
        say("nothing runs now")
    else:
        far = f": {far_in_words(running)}" if running.get("phase") else ""
        say(f"running: {named(running)} (job {running['id']}) since {moment(running['started_at'])}, {running.get('step', 'starting')}{far}")
    if status["paused"]:
        say("paused: nothing new starts until `skuld resume`")
    if status["store_problem"]:
        say(f"waiting for the store: {status['store_problem']}")
    if status["network_problem"]:
        say(f"waiting for the network: {status['network_problem']}")
    if status["list_problem"]:
        say(f"the resolver list is old: {status['list_problem']}")
    for problem in status["problems"].values():
        say(f"problem: {problem}")
    if status["queue"]:
        say("\n".join(["waiting:", *queue_lines(status["queue"])]))
    if status["coming"]:
        say("coming:")
        for one in status["coming"]:
            say(f"  {moment(one['due'])}  {one['target']} {one['pipeline']}" + ("  (second try)" if one["retry"] else ""))
    return DONE


def run_watch(args, config: SkuldConfig) -> int:
    # only looks: ending this changes nothing for the service
    path = socket_path(config.db_path)
    state = ask(path, "watch")
    display = watch_display(config)
    try:
        while True:
            display.show(state)
            time.sleep(LOOK_AGAIN)
            try:
                state = ask(path, "watch")
            except (NotRunning, OSError):       # it ended, or it is too busy to answer: it can be back in a moment
                state = None
    except KeyboardInterrupt:
        return DONE
    finally:
        display.close()


def run_queue(args, config: SkuldConfig) -> int:
    say_queue(ask(socket_path(config.db_path), "status")["queue"], config)
    return DONE


def run_move(args, config: SkuldConfig) -> int:
    say_queue(ask(socket_path(config.db_path), "move", job=args.job, place=args.place)["queue"], config)
    return DONE


def run_cancel(args, config: SkuldConfig) -> int:
    job = ask(socket_path(config.db_path), "cancel", job=args.job)["job"]
    say(f"{named(job)}: " + ("stopping, it keeps what it found" if job["started_at"] else "taken out of the queue"))
    return DONE


def run_pause(args, config: SkuldConfig) -> int:
    running = ask(socket_path(config.db_path), "pause")["running"]
    say("paused: nothing new starts" + (f"; {named(running)} goes on (`skuld cancel {running['id']}` stops it)" if running else ""))
    return DONE


def run_resume(args, config: SkuldConfig) -> int:
    ask(socket_path(config.db_path), "resume")
    say("going on")
    return DONE


def run_log(args, config: SkuldConfig) -> int:
    if not pathlib.Path(config.db_path).is_file():
        raise ValueError("nothing ran yet")
    queue = SkuldQueue(config.db_path)
    jobs = queue.history(args.target, args.limit)
    if in_rich(config, sys.stdout):
        show(log_view(jobs))
        jobs = []
    for job in jobs:
        took = f" in {format_duration((job.ended_at - job.started_at).total_seconds())}" if job.started_at else ""
        say(f"{moment(job.started_at or job.ended_at)}  {job.name}: {job.state}{took}  (job {job.id})" + (f"  {job.message}" if job.message and not job.steps else ""))
        for step in job.steps:
            say(f"    {step['step']}: {step['outcome']}" + (f": {step['message']}" if step["message"] else "") + (f"  {step['folder']}" if step["folder"] else ""))
    queue.close()
    return DONE


def run_add(args, config: SkuldConfig) -> int:
    path = write_template(target_folder(args.target))
    say(f"created {path}\nput what you know in known.txt next to it, and look at how often each pipeline runs. "
          f"A running service starts with it within a minute; `skuld pause` first if that's too soon")
    return DONE


def run_install(args, config: SkuldConfig) -> int:
    say("\n".join(install()))
    return DONE


COMMANDS = {"add": run_add, "install": run_install, "run": run_run, "status": run_status, "watch": run_watch, "queue": run_queue, "move": run_move, "cancel": run_cancel,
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
