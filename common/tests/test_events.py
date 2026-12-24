import io
import json
from types import SimpleNamespace
import pytest
from common.display import EventDisplay, PanelData, Section, make_display, messages
from common.events import EventStream, event_stream


class Progress:
    def __init__(self, total=10):
        self.done, self.total, self.time = 0, total, 0.0

    def elapsed(self):
        return self.time


def sent(out):
    return [json.loads(line) for line in out.getvalue().splitlines()]


@pytest.fixture
def display():
    clock = SimpleNamespace(now=0.0)
    out = io.StringIO()
    made = EventDisplay(EventStream(out), clock=lambda: clock.now)
    made.out, made.now = out, clock
    return made


def test_the_first_line_says_what_this_is():
    out = io.StringIO()
    EventStream(out)
    first, = sent(out)
    assert (first["event"], first["format"], first["format_version"]) == ("start", "events", 1) and first["time"].endswith("Z")


def test_a_whole_run_as_events(display):
    progress = Progress(4)
    display.set_title("Huginn · example.com")
    display.set_panels(lambda: [PanelData("now", [("rate", "50/s"), ("unanswered", "3%", "red")])])
    display.info("Skipped 2 names")
    display.error("warning: the list is old")
    display.start_phase("resolving", progress, lambda: "a line for people", note=lambda: "resolved 1")
    progress.done, progress.time = 1, 2.34
    display.tick()
    display.event("found", "resolved: www.example.com → 192.0.2.1")
    progress.done = 4
    display.end_phase()
    display.report("done in 3s", ["a line"], [Section("Results", [("resolved", 1)]), Section("Findings", [("x", 2)], header=("name", "score"))])
    display.close()
    lines = [{k: v for k, v in line.items() if k != "time"} for line in sent(display.out)[1:]]
    now = {"now": {"rate": "50/s", "unanswered": "3%"}}
    assert lines == [
        {"event": "title", "text": "Huginn · example.com"},
        {"event": "info", "text": "Skipped 2 names"},
        {"event": "warning", "text": "warning: the list is old"},
        {"event": "phase", "name": "resolving", "total": 4},
        {"event": "progress", "phase": "resolving", "done": 1, "total": 4, "seconds": 2.3, "note": "resolved 1", "panels": now},
        {"event": "happened", "kind": "found", "level": 1, "text": "resolved: www.example.com → 192.0.2.1"},
        {"event": "phase_end", "phase": "resolving", "done": 4, "total": 4, "seconds": 2.3, "note": "resolved 1", "panels": now},
        {"event": "report", "headline": "done in 3s", "lines": ["a line"], "sections": [
            {"title": "Results", "header": None, "rows": [["resolved", 1]]}, {"title": "Findings", "header": ["name", "score"], "rows": [["x", 2]]}]},
    ]


def test_events_of_a_higher_level_only_with_verbose(display):
    display.event("pool", "dropped 192.0.2.53", level=2)
    assert len(sent(display.out)) == 1
    detailed = EventDisplay(EventStream(out := io.StringIO()), verbose=2)
    detailed.event("pool", "dropped 192.0.2.53", level=2)
    assert sent(out)[-1]["level"] == 2


def test_a_heartbeat_sends_progress_at_most_once_a_second_and_only_during_a_phase(display):
    display.heartbeat()
    display.start_phase("DNS checks", Progress(), lambda: "")
    for now in (0.1, 0.9, 1.0, 1.1, 1.9, 2.1):
        display.now.now = now
        display.heartbeat()
    display.end_phase()
    display.now.now = 9.0
    display.heartbeat()
    display.tick()
    assert [line["event"] for line in sent(display.out)] == ["start", "phase", "progress", "progress", "phase_end"]


def test_when_nobody_reads_any_more_the_run_goes_on_in_silence():
    class Gone(io.StringIO):
        def write(self, text):
            raise BrokenPipeError
    stream = EventStream(Gone())
    stream.info("nobody hears this")       # and nothing is raised
    assert stream.closed
    closed = io.StringIO()
    stream = EventStream(closed)
    closed.close()
    stream.info("nor this")
    assert stream.closed


def test_every_part_of_a_process_shares_one_stream(capsys):
    # what a module says before its display exists, and the display: one start line, in order, on stdout
    config = SimpleNamespace(output="events", silent=True, verbose=0)
    messages(config).info("Target acme")
    make_display(config.output, config.verbose, config.silent).info("Skipped 1")
    captured = capsys.readouterr()
    assert [line["event"] for line in map(json.loads, captured.out.splitlines())] == ["start", "info", "info"]
    assert captured.err == "" and event_stream() is event_stream()


def test_messages_outside_events_are_lines_on_stderr_unless_silent(capsys):
    messages(SimpleNamespace(output="rich", silent=False)).info("seen")
    messages(SimpleNamespace(output="plain", silent=True)).info("not seen")
    messages(SimpleNamespace()).error("always seen")
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "seen\nalways seen\n")
