# How Skuld shows itself (decisions SD1 to SD5): the dashboard of `skuld run`, and tables for the commands that ask something. The look is
# that of the modules' own dashboard, and its bars and panels are the same (common.display). What is new here are the steps: a module knows
# only its own work, Skuld knows what came before it and what follows.
#
# What there is to show comes from SkuldJob's HowFar, as plain data. Everywhere but in a terminal, and with --output plain, it is
# lines of text. Everything a module said is cleaned before it is shown: it can hold what a target sent.
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldJob import RUNNING, HowFar
from Skuld.SkuldRunner import PipelineResult
from common.console import Console, format_duration
from common.display import RICH, PanelData, Phase, draw_panel, phase_table, run_clock
from common.text import plain, safe
from datetime import datetime, timezone
from rich import box
from rich.columns import Columns
from rich.console import Console as RichConsole, Group
from rich.live import Live
from rich.panel import Panel
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text
import pathlib
import sys

PHASES_SHOWN = 4            # of the running step, the latest: a module with ten phases would push the rest off the screen
REDRAWN = 4                 # times a second, as the modules' dashboard
# how a step or a job ended: its mark, and the colour of what it says
MARKS = {"done": ("✔", "green"), "stopped": ("■", "yellow"), "stalled": ("■", "yellow"), "skipped": ("–", "yellow"), "network": ("✖", "yellow"),
         "cancelled": ("–", "yellow"), "interrupted": ("■", "yellow")}
WHAT_IS_LEFT = {"no_wrap": True, "overflow": "ellipsis", "ratio": 1}      # a column with something long: the others keep their width, and it is cut off
FAILED = ("✖", "red")       # everything else it can end with
FOR_EVERY_NAME = {"found", "site"}      # said about every name or website, so hundreds of times in a run: only with -vv
WITH_FOLDER = "done"        # a step that ended in another way has a log worth looking into


def in_rich(config: SkuldConfig, stream) -> bool:
    return config.output == RICH and stream.isatty()


def far_in_words(doing: dict) -> str:
    done, total = doing.get("done", 0), doing.get("total")
    return f"{doing.get('phase')} {done:,}" + (f"/{total:,}" if total else "") + (f", {doing['note']}" if doing.get("note") else "")


def moment(text: str | datetime | None) -> str:
    # in this machine's own time: it is for me
    if text is None:
        return "-"
    when = datetime.fromisoformat(text) if isinstance(text, str) else text
    return when.astimezone().strftime("%a %d %b %H:%M")


def named(job: dict) -> str:
    return f"{job['target']} {job['pipeline']}" + (" (test)" if job.get("test") else "")


def why_queued(job: dict) -> str:
    return "by hand" if job["by_hand"] else "second try" if job["retry"] else f"due {moment(job['due'])}"


# --- `skuld run` ---

class PlainRun:
    """A run as lines of text: one per step, warnings, and where it is now."""

    def __init__(self, console: Console | None = None):
        self.console = console if console is not None else Console()
        self.info, self.error = self.console.info, self.console.error

    def __call__(self, step: str, event: dict) -> None:
        kind = event.get("event")
        if kind == "step":
            self.info(f"{step}: started")
        elif kind == "warning":
            self.info(f"{step}: {event.get('text', '')}")
        elif kind in ("progress", "phase_end"):
            self.console.status(f"{step}: {far_in_words(event)}")
            if kind == "phase_end":
                self.console.end_status()       # it stays on the screen as it ended
        elif kind == "report":
            self.info(f"{step}: {event.get('headline', '')}")
        elif kind == "step_end":
            self.console.end_status()
            text = f" ({event['text']})" if event.get("text") else ""
            basis = ", on what the store last knew" if event.get("from_store") else ""
            self.info(f"{step}: {event['outcome']}{basis}{text}")

    def tell(self, message: tuple[str, str, bool]) -> None:
        self.info("\n  ".join([message[0], *message[1].splitlines()]))

    def finish(self, result: PipelineResult, seconds: float, message: tuple[str, str, bool] | None) -> None:
        self.close()
        if message is not None:
            self.tell(message)

    def close(self) -> None:
        self.console.end_status()


class Dashboard:
    """The live view of a run: its steps, how far the one that is going on is, that module's own panels, and the last thing that happened."""

    def __init__(self, name: str, how_far: HowFar, verbose: int = 0, console: RichConsole | None = None):
        self.name, self.how_far, self.verbose = name, how_far, verbose
        self.console = console if console is not None else RichConsole(stderr=True)
        self.spinner = Spinner("dots", style="cyan")
        self.shown = 0          # the number of the last event that was printed
        self.live: Live | None = None

    def __call__(self, step: str, event: dict) -> None:
        self.how_far(step, event)
        if self.live is None:
            self.live = Live(console=self.console, get_renderable=lambda: run_view(self.name, self.how_far.now(), self.verbose, self.spinner), refresh_per_second=REDRAWN, transient=True)
            self.live.start(refresh=True)
        self.shown = print_events(self.console, self.how_far.now()["happened"], self.shown, self.verbose)

    def info(self, text: str) -> None:
        self.console.print(Text(safe(text)))

    def error(self, text: str) -> None:
        self.console.print(Text(safe(text), style="yellow"))

    def tell(self, message: tuple[str, str, bool]) -> None:
        self.console.print(message_panel(message))

    def finish(self, result: PipelineResult, seconds: float, message: tuple[str, str, bool] | None) -> None:
        # the live view makes place for what stays: the steps with what they found, and what is worth knowing
        self.close()
        colour = {"done": "green", "stopped": "yellow", "network": "yellow"}.get(result.outcome, "red")
        self.console.print(Panel(steps_table(self.how_far.now()["steps"], self.spinner, whole=True), title=Text(plain(f"{self.name}: {result.outcome} in {format_duration(seconds)}")), border_style=colour, box=box.ROUNDED))
        if message is not None:
            self.tell(message)
        for step in result.steps:
            if step.outcome != WITH_FOLDER and step.folder is not None:
                self.console.print(Text(f"  {step.step}'s files, its log too: {shown_path(step.folder)}", style="yellow"))
        folder = next((step.folder.parent for step in result.steps if step.outcome == WITH_FOLDER and step.folder is not None), None)
        if folder is not None:
            self.console.print(Text(f"  files: {shown_path(folder)}   ·   skuld log {result.target}", style="dim"))

    def close(self) -> None:
        if self.live is not None:
            self.live.stop()
            self.live = None


def run_display(config: SkuldConfig, name: str, steps: list[str]) -> PlainRun | Dashboard:
    return Dashboard(name, HowFar(steps), config.verbose) if in_rich(config, sys.stderr) else PlainRun()


# --- the parts ---

class _Bar:
    # what a phase's bar is drawn from
    def __init__(self, phase: dict):
        self.done, self.total, self.seconds = phase["done"], phase["total"], phase["seconds"]

    def elapsed(self) -> float:
        return self.seconds


def run_view(name: str, how_far: dict, verbose: int, spinner: Spinner) -> Group:
    steps, phases = how_far["steps"], how_far["phases"]
    at = next((place for place, entry in enumerate(steps, 1) if entry["outcome"] == RUNNING), None)
    title = f"{plain(name)}  ·  {format_duration(how_far['seconds'])}" + (f"  ·  step {at} of {len(steps)}" if at is not None else "")
    parts = [Panel(Group(Text(title, style="bold"), Text(""), steps_table(steps, spinner)), border_style="blue", box=box.ROUNDED)]
    if phases and at is not None:       # drawn by a thread of its own: the step can have ended just now
        earlier = len(phases) - PHASES_SHOWN
        bars = [Phase(plain(phase["name"]), _Bar(phase), lambda phase=phase: plain(phase["note"]), done=phase["over"], spinner=spinner) for phase in phases[-PHASES_SHOWN:]]
        parts.append(Panel(Group(*([Text(f"{earlier} earlier phases", style="dim")] if earlier > 0 else []), phase_table(bars)), title=steps[at - 1]["step"], border_style="cyan", box=box.ROUNDED))
    if how_far["panels"]:
        parts.append(Columns([draw_panel(PanelData(title, list(rows.items()))) for title, rows in how_far["panels"].items()]))
    last = next((event for event in reversed(how_far["happened"]) if 1 <= event["level"] <= max(1, verbose)), None)
    parts.append(Text(f"  {run_clock(last['seconds'])}  {plain(last['text'])}" if last is not None else "", style="dim", no_wrap=True, overflow="ellipsis"))
    return Group(*parts)


def steps_table(steps: list[dict], spinner: Spinner, whole: bool = False) -> Table:
    # whole: a long reason in full. In a live view it would push the rest off the screen
    table = Table.grid(padding=(0, 1), expand=True)
    for column in ("mark", "step", "time"):
        table.add_column(justify="right" if column == "time" else "left", no_wrap=True)
    table.add_column(**WHAT_IS_LEFT | {"no_wrap": not whole})
    for entry in steps:
        outcome = entry["outcome"]
        if outcome is None:
            table.add_row(Text("·", style="dim"), Text(entry["step"], style="dim"), "", Text("waiting", style="dim"))
        elif outcome == RUNNING:
            table.add_row(spinner, Text(entry["step"], style="bold cyan"), format_duration(entry["seconds"]), "")
        else:
            mark, colour = MARKS.get(outcome, FAILED)
            table.add_row(Text(mark, style=colour), Text(entry["step"], style="bold"), format_duration(entry["seconds"]), said(entry, colour))
    return table


def said(entry: dict, colour: str) -> Text:
    # what a step that is over found; when it didn't end well, how it did end goes first
    parts = Text(plain(entry["said"]), style="dim")
    if entry["outcome"] != "done":
        why = f"{entry['outcome']}: {entry['message']}" if entry["message"] else entry["outcome"]
        parts = Text.assemble((plain(why), colour), "  " if entry["said"] else "", parts)
    if entry["from_store"]:
        parts.append(Text("  (on what the store last knew)", style="yellow"))
    return parts


def print_events(console: RichConsole, happened: list[dict], shown: int, verbose: int) -> int:
    # above the live view: warnings always, with -v what is out of the ordinary, with -vv everything. Returns the number of the last one
    for event in happened:
        if event["number"] > shown and event["level"] <= verbose and (verbose > 1 or event["kind"] not in FOR_EVERY_NAME):
            text = f"{event['step']}: {safe(event['text'])}"
            console.print(Text(text, style="yellow") if event["level"] == 0 else Text.assemble((run_clock(event["seconds"]), "dim"), "  ", text))
    return max(shown, happened[-1]["number"]) if happened else shown


def message_panel(message: tuple[str, str, bool]) -> Panel:
    title, text, urgent = message
    return Panel(Text(safe(text)), title=Text(plain(title), style="bold"), border_style="red" if urgent else "yellow", box=box.ROUNDED)


def shown_path(path: pathlib.Path) -> str:
    # as short as it can be and still work from where I am
    path, here = pathlib.Path(path), pathlib.Path.cwd()
    return str(path.relative_to(here)) if path.is_relative_to(here) else str(path)


# --- the service: what it does, and what it will do (`skuld status`, `skuld watch`) ---

def wait_text(seconds: float) -> str:
    # until something happens. A minute more or less doesn't matter then
    minutes = int(seconds // 60)
    days, hours = minutes // 1440, minutes % 1440 // 60
    return "now" if seconds <= 0 else f"{days}d {hours}h" if days else f"{hours}h{minutes % 60:02d}m" if hours else f"{minutes}m" if minutes else "less than a minute"


def until(text: str, now: datetime) -> str:
    return wait_text((datetime.fromisoformat(text) - now).total_seconds())


def why_nothing_starts(state: dict, now: datetime) -> list[str]:
    reasons = ["paused: nothing new starts until `skuld resume`"] if state["paused"] else []
    if state["store_problem"]:
        reasons.append(f"waiting for the store: {state['store_problem']}")
    if state["network_problem"]:
        again = f" (looks again: {until(state['network_again'], now)})" if state["network_again"] else ""
        reasons.append(f"waiting for the network: {state['network_problem']}{again}")
    return reasons


def next_up(state: dict, now: datetime) -> list[tuple[str, str, list[str]]]:
    """What Skuld does next, in order: (which pipeline, when, its steps). First the queue, then what comes by its schedule."""
    held = bool(why_nothing_starts(state, now))
    waiting = [(named(job), "in the queue" if place or held or state["running"] else "starts now", job["steps"]) for place, job in enumerate(state["queue"])]
    return waiting + [(named(one), f"in {wait}" if (wait := until(one["due"], now)) != "now" else wait, one["steps"]) for one in state["coming"]]


def service_view(state: dict, now: datetime, verbose: int, spinner: Spinner) -> Group:
    reasons, coming = why_nothing_starts(state, now), next_up(state, now)
    trouble = [f"{plain(problem)}" for problem in state["problems"].values()] + ([f"the resolver list is old: {plain(state['list_problem'])}"] if state["list_problem"] else [])
    warnings = [Text(plain(line), style="yellow") for line in reasons] + [Text(line, style="red") for line in trouble]
    if state["running"] is not None:
        after = "   ·   ".join(plain(f"{name} ({when})") for name, when, _ in coming[:3]) or "nothing"
        return Group(run_view(named(state["running"]), state["how_far"], verbose, spinner), *warnings, Text(f"  after this: {after}", style="dim", no_wrap=True, overflow="ellipsis"))
    lines = [Text(f"Skuld  ·  nothing runs now  ·  on since {moment(state['since'])}", style="bold"), Text("")]
    if coming:
        name, when, steps = coming[0]
        at = "" if state["queue"] else f" ({moment(state['coming'][0]['due'])})"
        lines += [Text.assemble("next: ", (plain(name), "bold cyan"), f", {when}{at}"), Text(f"      {' → '.join(steps)}", style="dim")]
    else:
        lines.append(Text("no target has a pipeline.toml that can be used: `skuld add NAME` makes one", style="yellow"))
    parts = [Panel(Group(*lines, *warnings), border_style="yellow" if warnings else "blue", box=box.ROUNDED)]
    if state["queue"]:
        parts.append(queue_table(state["queue"]))
    if state["coming"]:
        parts.append(coming_table(state["coming"], now))
    if state["last"]:
        parts.append(last_table(state["last"]))
    if state["told"]:
        told = Table.grid(padding=(0, 2), expand=True)
        told.add_column(no_wrap=True)
        told.add_column(**WHAT_IS_LEFT)
        for message in reversed(state["told"]):
            told.add_row(Text(moment(message["at"]), style="dim"), Text(safe("\n".join(filter(None, (message["title"], message["text"])))), style="red" if message["urgent"] else ""))
        parts.append(Panel(told, title="latest messages", border_style="cyan", box=box.ROUNDED))
    return Group(*parts)


def titled(title: str, *columns: str) -> Table:
    table = Table(title=title, title_style="bold", title_justify="left", box=box.SIMPLE_HEAD, expand="note" in columns)
    for column in columns:
        # a note can be long, and `skuld log` has it in full
        table.add_column(column, style="dim" if column in ("steps", "note", "job") else None, **(WHAT_IS_LEFT if column == "note" else {"no_wrap": column != "steps"}), justify="right" if column in ("in", "took", "place", "job") else "left")
    return table


def queue_table(jobs: list[dict]) -> Table:
    table = titled("waiting in the queue", "place", "pipeline", "why", "job")
    for place, job in enumerate(jobs, 1):
        table.add_row(str(place), Text(named(job), style="bold"), why_queued(job), str(job["id"]))
    return table


def coming_table(coming: list[dict], now: datetime) -> Table:
    table = titled("coming", "in", "when", "pipeline", "every", "steps")
    for one in coming:
        table.add_row(until(one["due"], now), moment(one["due"]), Text.assemble((named(one), "bold"), "  second try" if one["retry"] else ""), wait_text(one["every"]).removesuffix(" 0h").removesuffix("00m"), " → ".join(one["steps"]))
    return table


def last_table(jobs: list[dict]) -> Table:
    table = titled("ran last", "when", "pipeline", "how it went", "took", "note")
    for job in jobs:
        mark, colour = MARKS.get(job["state"], FAILED)
        took = (datetime.fromisoformat(job["ended_at"]) - datetime.fromisoformat(job["started_at"])).total_seconds() if job["started_at"] else None
        table.add_row(moment(job["started_at"] or job["ended_at"]), Text(named(job), style="bold"), Text(f"{mark} {job['state']}", style=colour), format_duration(took) if took is not None else "-", Text(plain(job["message"])))
    return table


def log_view(jobs: list) -> Group:
    # what ran, with what every step did and where its files are
    parts = []
    for job in jobs:
        mark, colour = MARKS.get(job.state, FAILED)
        took = f" in {format_duration((job.ended_at - job.started_at).total_seconds())}" if job.started_at else ""
        parts.append(Text.assemble((mark, colour), " ", (job.name, "bold"), (f"  {job.state}{took}", colour), (f"  {moment(job.started_at or job.ended_at)}  job {job.id}", "dim"), f"  {plain(job.message)}" if job.message and not job.steps else ""))
        steps = Table.grid(padding=(0, 1))
        for step in job.steps:
            mark, colour = MARKS.get(step["outcome"], FAILED)
            why = "" if step["outcome"] == "done" else f"{step['outcome']}: {step['message']}" if step["message"] else step["outcome"]
            steps.add_row("  ", Text(mark, style=colour), step["step"], Text(format_duration(step.get("seconds") or 0), style="dim"), Text.assemble((plain(why), colour), " " if why else "", (shown_path(step["folder"]) if step["folder"] else "", "dim")))
        parts += [steps, Text("")]
    return Group(*parts)


GONE = "the service isn't running any more; this goes on when it is back (Ctrl-C ends it)"


class Watching:
    """`skuld watch`: what the service is doing, looked at once a second (show). What happens is printed above it, as with `skuld run`."""

    def __init__(self, verbose: int = 0, console: RichConsole | None = None, now=lambda: datetime.now(timezone.utc)):
        self.verbose, self.now = verbose, now
        self.console = console if console is not None else RichConsole(stderr=True)
        self.spinner = Spinner("dots", style="cyan")
        self.state: dict | None = None
        self.known: dict | None = None              # the last answer there was: what isn't in it is new
        self.job, self.shown = None, 0              # which job the last printed event was of, and its number
        self.live = Live(console=self.console, get_renderable=self.view, refresh_per_second=REDRAWN, transient=True)

    def show(self, state: dict | None) -> None:
        """state: the service's answer to "watch"; None when it doesn't answer."""
        self.state = state
        if state is not None:
            self._print_what_is_new(self.known, state)
            self.known = state
        if not self.live.is_started:
            self.live.start(refresh=True)

    def _print_what_is_new(self, before: dict | None, state: dict) -> None:
        running = state["running"]
        if running is not None:
            happened = state["how_far"]["happened"]
            if running["id"] != self.job:
                # what happened before I looked isn't news. A job that starts while I watch is, from its first event on
                self.job, self.shown = running["id"], happened[-1]["number"] if before is None and happened else 0
            self.shown = print_events(self.console, happened, self.shown, self.verbose)
        if before is None:
            return
        for job in reversed([job for job in state["last"] if job["id"] not in [old["id"] for old in before["last"]]]):
            mark, colour = MARKS.get(job["state"], FAILED)
            self.console.print(Text.assemble((moment(job["ended_at"]), "dim"), "  ", (mark, colour), " ", (named(job), "bold"), f"  {job['state']}", f": {plain(job['message'])}" if job["message"] else "", no_wrap=True, overflow="ellipsis"))
        for message in state["told"]:
            if message not in before["told"]:
                self.console.print(message_panel((message["title"], message["text"], message["urgent"])))

    def view(self) -> Group | Text:
        return Text(GONE, style="yellow") if self.state is None else service_view(self.state, self.now(), self.verbose, self.spinner)

    def close(self) -> None:
        self.live.stop()


class PlainWatching:
    """The same as lines of text, for a log: a line for everything that is new."""

    def __init__(self, console: Console | None = None):
        self.console = console if console is not None else Console()
        self.said: list[str] = []

    def show(self, state: dict | None) -> None:
        now = [GONE] if state is None else self._facts(state)
        for line in now:
            if line not in self.said:
                self.console.info(line)
        self.said = now

    @staticmethod
    def _facts(state: dict) -> list[str]:
        # without how long something still takes: that is new every minute
        running, facts = state["running"], []
        for job in reversed(state["last"]):
            facts.append(f"{moment(job['ended_at'])}  {named(job)}: {job['state']}" + (f": {job['message']}" if job["message"] else ""))
        facts += [f"{moment(message['at'])}  {message['title']}" + (f": {message['text']}" if message["text"] else "") for message in state["told"]]
        facts += [f"problem: {problem}" for problem in state["problems"].values()]
        facts += [f"nothing starts: {why}" for why, on in (("paused", state["paused"]), (state["store_problem"], state["store_problem"]), (state["network_problem"], state["network_problem"])) if on]
        if running is not None:
            facts.append(f"running: {named(running)} (job {running['id']}) since {moment(running['started_at'])}")
            for step in state["how_far"]["steps"]:
                if step["outcome"] is not None:
                    facts.append(f"{named(running)}: {step['step']}: " + ("started" if step["outcome"] == RUNNING else ": ".join(filter(None, (step["outcome"], step["message"], step["said"])))))
        facts += [f"waiting: {named(job)} ({why_queued(job)})" for job in state["queue"]]
        return facts + [f"coming: {named(one)} at {moment(one['due'])}: {', '.join(one['steps'])}" for one in state["coming"]]

    def close(self) -> None:
        pass


def watch_display(config: SkuldConfig) -> Watching | PlainWatching:
    return Watching(config.verbose) if in_rich(config, sys.stderr) else PlainWatching()


def show(view) -> None:
    # an answer, so on stdout, like the lines it replaces
    RichConsole().print(view)
