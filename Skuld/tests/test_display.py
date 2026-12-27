# The dashboard of `skuld run`, drawn on a screen that is a string. What the modules send is as they really send it (common.events).
import io
import json
import pathlib
import sys
from datetime import datetime, timedelta, timezone
import pytest
from rich.console import Console as RichConsole
from common.console import Console
from Skuld import SkuldDisplay
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldDisplay import Dashboard, PlainRun, run_display, run_view
from Skuld.SkuldJob import HAPPENED_KEPT, HowFar
from Skuld.SkuldQueue import Job
from Skuld.SkuldRunner import PipelineResult, StepResult

STEPS = ["huginn", "charon", "argus"]


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def far(clock):
    return HowFar(STEPS, clock=clock)


def screen(width=120):
    return RichConsole(file=io.StringIO(), width=width, color_system=None, force_terminal=False)


def seen(console):
    return console.file.getvalue()


def drawn(far, verbose=0, width=120):
    console = screen(width)
    console.print(run_view("acme check", far.now(), verbose, SkuldDisplay.Spinner("dots")))
    return seen(console)


def dashboard(far, verbose=0):
    # without the live view: that redraws from a thread of its own, and what it draws is run_view
    display = Dashboard("acme check", far, verbose, console=screen())
    display.live = type("NoLive", (), {"stop": lambda self: None})()
    return display


def progress(done=5, total=10, phase="resolving", seconds=2.0, **more):
    return {"event": "progress", "phase": phase, "done": done, "total": total, "seconds": seconds} | more


# --- how far a run is ---

def test_a_step_waits_runs_and_ends(far, clock):
    far("huginn", {"event": "step"})
    clock.now += 7
    assert [(step["outcome"], step["seconds"]) for step in far.now()["steps"]] == [("running", 7.0), (None, 0.0), (None, 0.0)]
    far("huginn", {"event": "report", "headline": "done in 1h02m03s: 5 of 9 names resolved"})
    far("huginn", {"event": "step_end", "outcome": "stalled", "text": "stuck", "from_store": True})
    clock.now += 50         # an ended step's time stands still
    assert far.now()["steps"][0] == {"step": "huginn", "outcome": "stalled", "message": "stuck", "from_store": True, "said": "5 of 9 names resolved", "seconds": 7.0}
    assert far.now()["seconds"] == 57.0


def test_the_phases_and_panels_are_those_of_the_step_that_is_going_on(far, clock):
    far("huginn", {"event": "phase", "name": "probing", "total": 4})
    far("huginn", progress(4, 4, "probing") | {"event": "phase_end"})
    far("huginn", progress(3, 10, note="found 1", panels={"now": {"rate": "5/s"}}))
    clock.now += 4          # the module says something every few seconds; its clock goes on
    now = far.now()
    assert [(phase["name"], phase["done"], phase["seconds"], phase["over"]) for phase in now["phases"]] == [("probing", 4, 2.0, True), ("resolving", 3, 6.0, False)]
    assert now["panels"] == {"now": {"rate": "5/s"}} and far.brief() == {"step": "huginn", "phase": "resolving", "done": 3, "total": 10, "note": "found 1"}
    far("huginn", progress(4, 10))
    assert far.now()["panels"] == {"now": {"rate": "5/s"}}      # a message without panels doesn't take them away
    far("charon", {"event": "step"})
    assert (far.now()["phases"], far.now()["panels"], far.brief()) == ([], {}, {"step": "charon"})


def test_the_step_that_ended_leaves_no_phases(far):
    far("huginn", progress(panels={"now": {}}))
    far("huginn", {"event": "step_end", "outcome": "done"})
    assert (far.now()["phases"], far.now()["panels"]) == ([], {})


def test_only_the_latest_events_are_kept_and_each_has_a_number(far, clock):
    clock.now += 3
    for number in range(HAPPENED_KEPT + 5):
        far("huginn", {"event": "happened", "kind": "found", "level": 2, "text": f"name {number}"})
    far("huginn", {"event": "warning", "text": "slow"})
    happened = far.now()["happened"]
    assert len(happened) == HAPPENED_KEPT and happened[-1] == {"number": HAPPENED_KEPT + 6, "seconds": 3.0, "step": "huginn", "kind": "", "text": "slow", "level": 0}
    assert happened[-2]["level"] == 2 and json.loads(json.dumps(far.now())) == far.now()      # it goes over a socket


def test_what_an_earlier_start_finished_is_there_from_the_beginning(clock):
    far = HowFar(STEPS, [StepResult("huginn", "done", from_store=True, seconds=9.0)], clock)
    assert [(step["outcome"], step["seconds"]) for step in far.now()["steps"]] == [("done", 9.0), (None, 0.0), (None, 0.0)] and far.now()["steps"][0]["from_store"]
    assert far.brief() == {}


def test_a_step_the_run_doesnt_have(far):
    with pytest.raises(ValueError, match="no step nmap"):
        far("nmap", {"event": "step"})


# --- the live view ---

def test_the_view_has_the_steps_the_bar_the_panels_and_the_last_event(far, clock):
    far("huginn", {"event": "step"})
    far("huginn", {"event": "report", "headline": "done in 0m05s: 3 of 4 names resolved"})
    clock.now += 5
    far("huginn", {"event": "step_end", "outcome": "done"})
    far("charon", {"event": "step"})
    far("charon", progress(1500, 3000, "HTTP checks", note="2 to review", panels={"sent": {"requests": "419"}, "seen so far": {"pages": "3"}}))
    far("charon", {"event": "happened", "level": 1, "text": "old.example.com: 404"})
    far("charon", {"event": "happened", "level": 2, "text": "too much detail"})
    clock.now += 60
    lines = drawn(far).splitlines()
    text = "\n".join(lines)
    assert "acme check  ·  1m05s  ·  step 2 of 3" in text
    assert next(line for line in lines if "huginn" in line).split("│")[1].split() == ["✔", "huginn", "0m05s", "3", "of", "4", "names", "resolved"]
    assert "charon 1m00s" in text and "argus" in text and "waiting" in text and text.count("waiting") == 1
    assert "HTTP checks" in text and "1,500/3,000" in text and "50%" in text and "1m02s 2 to review" in text
    assert "sent" in text and "requests  419" in text and "seen so far" in text
    assert "0:05  old.example.com: 404" in lines[-1] and "too much detail" not in text and "too much detail" in drawn(far, verbose=2)


def test_every_phase_has_its_own_note(far):
    far("huginn", progress(4, 4, "probing", note="wildcards 3") | {"event": "phase_end"})
    far("huginn", progress(note="resolved 2"))
    lines = drawn(far).splitlines()
    assert "wildcards 3" in next(line for line in lines if "probing" in line) and "resolved 2" in next(line for line in lines if "resolving" in line)


def test_the_last_event_can_be_one_about_every_name(far):
    # -v doesn't print those, but here they show that it is going on
    far("huginn", {"event": "happened", "kind": "found", "level": 1, "text": "resolved: a"})
    assert "resolved: a" in drawn(far)


def test_the_last_event_stays_on_one_line(far):
    far("huginn", {"event": "happened", "level": 1, "text": "resolved: " + "long " * 60})
    lines = drawn(far, width=60).splitlines()
    assert "resolved" in lines[-1] and lines[-1].rstrip().endswith("…")


def test_a_warning_isnt_the_last_event_too(far):
    # it is printed above the view already
    far("huginn", {"event": "warning", "text": "slow resolver"})
    assert "slow resolver" not in drawn(far)


def test_of_many_phases_only_the_latest_are_shown(far):
    for number in range(6):
        far("huginn", progress(1, 1, f"phase {number}") | {"event": "phase_end"})
    text = drawn(far)
    assert "2 earlier phases" in text and "phase 1" not in text and all(f"phase {number}" in text for number in range(2, 6))
    assert "earlier" not in drawn_with(4) and "1 earlier" in drawn_with(5)


def drawn_with(phases):
    far = HowFar(STEPS)
    for number in range(phases):
        far("huginn", progress(1, 1, f"phase {number}"))
    return drawn(far)


def test_the_view_between_two_steps(far):
    far("huginn", progress())
    now = far.now()
    now["steps"][0]["outcome"] = "done"         # the drawing thread can look while a step ends
    console = screen()
    console.print(run_view("acme check", now, 0, SkuldDisplay.Spinner("dots")))
    assert "acme check  ·  0m00s " in seen(console) and "step" not in seen(console)


@pytest.mark.parametrize("outcome, mark", [("done", "✔"), ("stopped", "■"), ("stalled", "■"), ("skipped", "–"), ("network", "✖"), ("crashed", "✖"), ("wrong settings", "✖")])
def test_how_a_step_ended_is_seen(far, outcome, mark):
    far("huginn", {"event": "report", "headline": "done in 0m01s: 7 names"})
    far("huginn", {"event": "step_end", "outcome": outcome, "text": "" if outcome == "done" else "because", "from_store": outcome == "stalled"})
    line = next(line for line in drawn(far).splitlines() if "huginn" in line)
    assert mark in line and "7 names" in line and (f"{outcome}: because" in line) is (outcome != "done")
    assert ("what the store last knew" in line) is (outcome == "stalled")


def test_what_a_target_sent_does_nothing_to_the_terminal(far):
    odd = "\x1b[2J\u202ex [bold]y"
    far("huginn", progress(note=odd, panels={"now": {"title": odd}}))
    far("huginn", {"event": "happened", "level": 1, "text": odd})
    display = dashboard(far, verbose=1)
    display("huginn", {"event": "warning", "text": odd})
    display.tell((odd, odd, False))
    display.error(odd)
    display.info(odd)
    said = drawn(far, 1) + seen(display.console)
    assert "\x1b" not in said and "\u202e" not in said and "[bold]y" in said       # and it isn't read as a style either


# --- what is printed above it, and at the end ---

@pytest.mark.parametrize("verbose, expected", [(0, ["huginn: slow"]), (1, ["0:00  huginn: slowing down", "huginn: slow"]),
                                               (2, ["0:00  huginn: resolved: a", "0:00  huginn: b: 200", "0:00  huginn: slowing down", "0:00  huginn: dropped one", "huginn: slow"])])
def test_verbose_decides_what_is_printed_above_the_view(far, verbose, expected):
    display = dashboard(far, verbose)
    for event in ({"event": "happened", "kind": "found", "level": 1, "text": "resolved: a"}, {"event": "happened", "kind": "site", "level": 1, "text": "b: 200"},
                  {"event": "happened", "kind": "rate", "level": 1, "text": "slowing down"}, {"event": "happened", "kind": "pool", "level": 2, "text": "dropped one"}, {"event": "warning", "text": "slow"}, progress()):
        display("huginn", event)
    assert seen(display.console).splitlines() == expected


def result(*steps):
    return PipelineResult("acme", "check", list(steps))


def test_the_end_says_what_every_step_found_and_where_the_files_are(far, clock, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    display = dashboard(far)
    display("huginn", {"event": "report", "headline": "done in 0m01s: 3 names"})
    display("huginn", {"event": "step_end", "outcome": "done"})
    display("charon", {"event": "step_end", "outcome": "crashed", "text": "broken"})
    runs = tmp_path / "targets" / "acme" / "runs"
    display.finish(result(StepResult("huginn", "done", folder=runs / "1-resolved"), StepResult("charon", "crashed", "broken", folder=runs / "failed" / "2-charon")), 65.0, ("acme: 1 claimable", "takeover: old.example.com", True))
    text = seen(display.console)
    assert "acme check: failed in 1m05s" in text and "3 names" in text and "crashed: broken" in text and "acme: 1 claimable" in text and "takeover: old.example.com" in text
    assert "charon's files, its log too: targets/acme/runs/failed/2-charon" in text and "files: targets/acme/runs " in text and "skuld log acme" in text and display.live is None
    other = dashboard(far)
    other.finish(result(StepResult("huginn", "network")), 1.0, None)
    assert "network in 0m01s" in seen(other.console) and "files" not in seen(other.console)


def test_the_files_are_where_the_results_are_not_where_a_failure_is(far, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    display = dashboard(far)
    display.finish(result(StepResult("huginn", "crashed", folder=tmp_path / "runs" / "failed" / "1"), StepResult("charon", "done", folder=tmp_path / "runs" / "2")), 1.0, None)
    assert "files: runs " in seen(display.console)


def test_a_folder_elsewhere_is_shown_in_full(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert SkuldDisplay.shown_path(pathlib.Path("/srv/x")) == "/srv/x"


def test_the_live_view_starts_with_the_first_step_and_ends(far):
    display = Dashboard("acme check", far, 0, console=RichConsole(file=io.StringIO(), width=100, force_terminal=True))
    assert display.live is None
    display("huginn", progress())
    assert display.live.is_started and "acme check" in seen(display.console)
    live = display.live
    display.close()
    display.close()
    assert not live.is_started and display.live is None


# --- which of the two, and the lines of text ---

@pytest.mark.parametrize("output, terminal, rich", [("rich", True, True), ("rich", False, False), ("plain", True, False)])
def test_the_dashboard_is_for_a_terminal(monkeypatch, output, terminal, rich):
    stream = io.StringIO()
    stream.isatty = lambda: terminal
    monkeypatch.setattr(sys, "stderr", stream)
    display = run_display(SkuldConfig(output=output, verbose=2), "acme check", STEPS)
    assert isinstance(display, Dashboard if rich else PlainRun) and (not rich or display.verbose == 2)


def test_in_a_terminal_a_phase_stays_on_screen_as_it_ended():
    # the last "progress" is a moment before the end: "125/126" stayed there after everything was done
    stream = io.StringIO()
    stream.isatty = lambda: True
    display = PlainRun(Console(stream=stream))
    for event in ({"event": "step"}, progress(125, 126, "visiting"), progress(126, 126, "visiting") | {"event": "phase_end"}, {"event": "report", "headline": "all seen"}, {"event": "step_end", "outcome": "done"}):
        display("eidolon", event)
    display.tell(("acme: 1 new", "a\nb", False))
    shown = [line.split("\r\x1b[K")[-1] for line in stream.getvalue().split("\n")]
    assert shown == ["eidolon: started", "eidolon: visiting 126/126", "eidolon: all seen", "eidolon: done", "acme: 1 new", "  a", "  b", ""]


# --- the service: `skuld status` and `skuld watch` ---

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)


def at(**later):
    return (NOW + timedelta(**later)).strftime("%Y-%m-%dT%H:%M:%SZ")


def job(number, pipeline="check", **more):
    return {"id": number, "target": "acme", "pipeline": pipeline, "by_hand": False, "test": False, "retry": False, "priority": 0, "due": at(), "queued_at": at(), "started_at": None, "steps": ["huginn", "argus"]} | more


def ended(number, state="done", **more):
    return job(number, started_at=at(hours=-2), ended_at=at(hours=-1, minutes=-50), state=state, message="") | more


def coming(pipeline="full", retry=False, every=7 * 86400, steps=("proteus", "charon"), **later):
    return {"target": "acme", "pipeline": pipeline, "due": at(**later), "retry": retry, "every": every, "steps": list(steps)}


def state(**more):
    # nothing runs, and nothing is wrong
    return {"running": None, "paused": False, "network_problem": None, "store_problem": None, "problems": {}, "list_problem": None, "queue": [], "coming": [coming(hours=2, minutes=13)],
            "since": at(days=-1), "network_again": None, "told": [], "how_far": None, "last": []} | more


def service_screen(what, width=140):
    console = screen(width)
    console.print(SkuldDisplay.service_view(what, NOW, 0, SkuldDisplay.Spinner("dots")))
    return seen(console)


@pytest.mark.parametrize("seconds, text", [(-5, "now"), (0, "now"), (30, "less than a minute"), (60, "1m"), (3599, "59m"), (3600, "1h00m"), (7980, "2h13m"), (86399, "23h59m"), (86400, "1d 0h"), (6 * 86400 + 3 * 3600, "6d 3h")])
def test_how_long_until(seconds, text):
    assert SkuldDisplay.wait_text(seconds) == text


def test_while_it_waits_it_says_what_comes_next_and_when():
    text = service_screen(state(coming=[coming(hours=2, minutes=13), coming("check", retry=True, every=6 * 3600, steps=["huginn"], days=1)], last=[ended(7), ended(6, "failed", message="huginn crashed")],
                                told=[{"at": at(hours=-1), "title": "acme: 1 gone", "text": "gone: www", "urgent": True}, {"at": at(), "title": "Resolver list", "text": "", "urgent": False}]))
    lines = text.splitlines()
    assert "nothing runs now" in text and f"on since {SkuldDisplay.moment(at(days=-1))}" in text
    assert f"next: acme full, in 2h13m ({SkuldDisplay.moment(at(hours=2, minutes=13))})" in text and "proteus → charon" in lines[4]
    rows = {line.split()[0]: line for line in lines if line.strip()}
    assert "2h13m" in rows and rows["2h13m"].split()[-4:] == ["7d", "proteus", "→", "charon"] and "acme check  second try" in rows["1d"] and rows["1d"].split()[-2:] == ["6h", "huginn"]
    assert "✔ done" in text and "10m00s" in text and "✖ failed" in text and "huginn crashed" in text
    assert "latest messages" in text and text.index("Resolver list") < text.index("acme: 1 gone") and "gone: www" in text       # the newest first


@pytest.mark.parametrize("every, text", [(6 * 3600, "6h"), (5400, "1h30m"), (1800, "30m"), (86400, "1d"), (36 * 3600, "1d 12h"), (10 * 3600, "10h")])
def test_how_often(every, text):
    console = screen()
    console.print(SkuldDisplay.coming_table([coming(every=every, steps=["huginn"], hours=1)], NOW))
    assert f" {text} " in seen(console).splitlines()[-2] and seen(console).splitlines()[-2].split()[-2 - text.count(" "):-1] == text.split()


def test_a_job_in_the_queue_goes_before_what_comes():
    text = service_screen(state(queue=[job(4), job(5, "full", by_hand=True)]))
    assert next(line for line in text.splitlines() if "next: " in line).strip("│ ") == "next: acme check, starts now" and "huginn → argus" in text and "waiting in the queue" in text and "by hand" in text and f"due {SkuldDisplay.moment(at())}" in text
    assert SkuldDisplay.next_up(state(queue=[job(4), job(5)]), NOW)[1][1] == "in the queue"
    assert SkuldDisplay.next_up(state(coming=[coming()]), NOW) == [("acme full", "now", ["proteus", "charon"])]


@pytest.mark.parametrize("wrong, expected", [
    ({"paused": True}, "paused: nothing new starts until `skuld resume`"), ({"store_problem": "it needs a rebuild"}, "waiting for the store: it needs a rebuild"),
    ({"network_problem": "no internet", "network_again": at(minutes=4)}, "waiting for the network: no internet (looks again: 4m)"), ({"network_problem": "no list"}, "waiting for the network: no list"),
    ({"problems": {"beta": "beta/pipeline.toml: a typo"}}, "beta/pipeline.toml: a typo"), ({"list_problem": "404"}, "the resolver list is old: 404"),
])
def test_why_nothing_starts_is_said(wrong, expected):
    text = service_screen(state(queue=[job(4)], **wrong))
    assert expected in text and ("in the queue" in text.splitlines()[3]) is (not {"problems", "list_problem"} & set(wrong))      # those two hold up nothing that waits


def test_without_any_target_it_says_what_to_do():
    assert "`skuld add NAME` makes one" in service_screen(state(coming=[]))


def running(far, number=9, **more):
    return state(running=job(number, started_at=at(minutes=-1)), how_far=far.now(), **more)


def test_while_something_runs_the_view_is_that_of_the_run_with_what_follows(far):
    far("huginn", progress())
    text = service_screen(running(far, queue=[job(10, "full")], paused=True))
    assert "step 1 of 3" in text and "5/10" in text and "after this: acme full (in the queue)   ·   acme full (in 2h13m)" in text.splitlines()[-1] and "paused" in text and "coming" not in text
    assert "after this: nothing" in service_screen(running(far, coming=[]))


def test_watching_prints_only_what_is_new(far):
    console = screen()
    watching = SkuldDisplay.Watching(1, console, now=lambda: NOW)
    watching.live = type("NoLive", (), {"is_started": True, "stop": lambda self: None})()
    far("huginn", {"event": "warning", "text": "before I looked"})
    watching.show(running(far, last=[ended(7)], told=[{"at": at(), "title": "old news", "text": "", "urgent": False}]))
    far("huginn", {"event": "happened", "level": 1, "text": "found one"})
    far("huginn", {"event": "happened", "level": 2, "text": "dropped one"})
    for _ in range(2):
        watching.show(running(far, last=[ended(7)], told=[{"at": at(), "title": "old news", "text": "", "urgent": False}]))
    watching.show(None)
    assert "isn't running any more" in watching.view().plain
    another = HowFar(STEPS)
    another("huginn", {"event": "warning", "text": "from the first event on"})
    for _ in range(2):
        watching.show(running(another, 10, last=[ended(9, "failed", message="broken"), ended(8), ended(7)], told=[{"at": at(), "title": "acme: 1 new", "text": "new: www", "urgent": False}]))
    text = seen(console)
    assert text.count("huginn: found one") == text.count("from the first event on") == text.count("✖ acme check  failed: broken") == text.count("acme: 1 new") == 1
    assert "before I looked" not in text and "old news" not in text and "dropped one" not in text and text.index("✔ acme check  done") < text.index("✖ acme check  failed")
    assert "step 1 of 3" in _view_of(watching)


def _view_of(watching):
    console = screen()
    console.print(watching.view())
    return seen(console)


def test_the_watching_screen_opens_and_closes():
    watching = SkuldDisplay.Watching(0, RichConsole(file=io.StringIO(), width=100, force_terminal=True), now=lambda: NOW)
    watching.show(state())
    assert watching.live.is_started and "nothing runs now" in seen(watching.console)
    watching.close()
    assert not watching.live.is_started


def test_watching_in_a_log(far):
    stream = io.StringIO()
    watching = SkuldDisplay.PlainWatching(Console(stream=stream))
    far("huginn", {"event": "step"})
    watching.show(running(far, problems={"beta": "a typo"}, store_problem="it needs a rebuild"))
    far("huginn", {"event": "report", "headline": "done in 0m01s: 3 names"})
    far("huginn", {"event": "step_end", "outcome": "crashed", "text": "broken"})
    for _ in range(2):
        watching.show(running(far, last=[ended(7)], told=[{"at": at(), "title": "acme: 1 new", "text": "new: www", "urgent": False}]))
    watching.show(None)
    watching.show(None)
    watching.close()
    said, when = stream.getvalue().splitlines(), SkuldDisplay.moment
    assert said == ["problem: a typo", "nothing starts: it needs a rebuild", f"running: acme check (job 9) since {when(at(minutes=-1))}", "acme check: huginn: started", f"coming: acme full at {when(at(hours=2, minutes=13))}: proteus, charon",
                    f"{when(at(hours=-1, minutes=-50))}  acme check: done", f"{when(at())}  acme: 1 new: new: www", "acme check: huginn: crashed: broken: 3 names", SkuldDisplay.GONE]


@pytest.mark.parametrize("terminal, kind", [(True, SkuldDisplay.Watching), (False, SkuldDisplay.PlainWatching)])
def test_the_watching_screen_is_for_a_terminal(monkeypatch, terminal, kind):
    stream = io.StringIO()
    stream.isatty = lambda: terminal
    monkeypatch.setattr(sys, "stderr", stream)
    display = SkuldDisplay.watch_display(SkuldConfig(verbose=1))
    assert type(display) is kind and (not terminal or display.verbose == 1)


def test_what_a_target_sent_does_nothing_to_the_watching_screen():
    odd = "\x1b[2J\u202ex [bold]y"
    text = service_screen(state(network_problem=odd, problems={"b": odd}, list_problem=odd, last=[ended(7, "failed", message=odd)], told=[{"at": at(), "title": odd, "text": odd, "urgent": False}]))
    assert "\x1b" not in text and "\u202e" not in text and text.count("[bold]y") == 6


def test_the_log_shows_what_every_step_did(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    steps = [{"step": "huginn", "outcome": "done", "message": "", "seconds": 65, "folder": str(tmp_path / "runs" / "1"), "from_store": False}, {"step": "charon", "outcome": "crashed", "message": "broken \x1b[2J", "seconds": 1, "folder": None, "from_store": False}]
    one = Job(7, "acme", "check", False, False, False, 0, None, "failed", NOW, NOW, NOW + timedelta(minutes=2), "charon crashed", steps)
    never = Job(6, "acme", "full", True, False, False, 0, None, "cancelled", NOW, None, NOW, "cancelled by me", [])
    console = screen()
    console.print(SkuldDisplay.log_view([one, never]))
    lines = [line.rstrip() for line in seen(console).splitlines()]
    assert lines[0] == f"✖ acme check  failed in 2m00s  {SkuldDisplay.moment(NOW)}  job 7" and lines[1].split() == ["✔", "huginn", "1m05s", "runs/1"] and lines[2].split() == ["✖", "charon", "0m01s", "crashed:", "broken", "[2J"]
    assert lines[4] == f"– acme full  cancelled  {SkuldDisplay.moment(NOW)}  job 6  cancelled by me"


LONG = "because of " + "a very long story " * 20 + "indeed"


def test_a_long_reason_stays_on_one_line_until_the_end(far):
    far("huginn", {"event": "step_end", "outcome": "crashed", "text": LONG})
    lines = drawn(far, width=80).splitlines()
    assert len(lines) == 8 and "crashed: because of a very" in lines[3] and "…" in lines[3]     # the box, its title, three steps, and the line below
    display = dashboard(far)
    display.finish(result(StepResult("huginn", "crashed", LONG)), 1.0, None)
    assert "indeed" in seen(display.console)
    text = service_screen(state(last=[ended(7, "failed", message=LONG)], told=[{"at": at(), "title": "acme check: failed", "text": LONG, "urgent": False}]), width=100)
    assert text.count("because of") == 2 and "indeed" not in text and text.count("a very long story") < 12
    note, message = [line for line in text.splitlines() if "because of" in line]
    assert SkuldDisplay.moment(at(hours=-2)) in note and "acme check" in note and "✖ failed" in note and "10m00s" in note       # the other columns keep their width
    assert any(SkuldDisplay.moment(at()) in line and "acme check: failed" in line for line in text.splitlines()) and "crashed: because" in lines[3] and "huginn 0m00s" in lines[3]
