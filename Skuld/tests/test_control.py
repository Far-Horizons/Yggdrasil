import asyncio
import io
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
import pytest
from Mimir.MimirQuery import MimirQuery
from Mimir.MimirSchema import open_db
from Skuld import Skuld
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldControl import NotRunning, answer, ask, listen, socket_path
from Skuld.SkuldQueue import OnlyOne, SkuldQueue, utc_now
from Skuld.SkuldRunner import PipelineResult, StepResult
from Skuld.SkuldService import SkuldService
from Skuld.tests.conftest import checked, found, resolver_list
from Skuld.tests.test_skuld import main
from Bifrost.BifrostNetworkCheck import Findings
from tests.separate_process import REPO_ROOT, environment

BOTH = '[pipelines.check]\nevery = "6h"\nsteps = ["huginn"]\n[pipelines.full]\nevery = "7d"\nsteps = ["proteus"]\npriority = 1\n'


class SlowRun:
    """Goes on until it's told to stop."""

    def __init__(self, plan, pipeline, on_event, test, stall_minutes, done):
        self.plan, self.pipeline, self.on_event, self.told = plan, pipeline, on_event, asyncio.Event()

    async def run(self):
        self.on_event(self.pipeline.steps[0], {"event": "progress", "phase": "resolving", "done": 1500, "total": 3000, "note": "found 2"})
        await self.told.wait()
        return PipelineResult(self.plan.target, self.pipeline.name, [StepResult("huginn", "stopped")], cut_short=True)

    def stop(self):
        self.told.set()


@pytest.fixture
def service(world, tmp_path):
    # a service that really listens, in a thread of its own, so the commands can be used as they are
    ready, handles = threading.Event(), {}

    async def fine(kinds, resolvers):
        return Findings()

    async def serve():
        config = SkuldConfig.from_json()
        queue = SkuldQueue(config.db_path)
        handles["service"] = SkuldService(config, queue, say=lambda line: None, make_run=SlowRun, check=fine)
        handles["loop"] = asyncio.get_running_loop()
        server = await listen(handles["service"], socket_path(config.db_path))
        ready.set()
        await handles["service"].run()
        server.close()
        queue.close()
    world.target(pipelines=BOTH)
    thread = threading.Thread(target=lambda: asyncio.run(serve()))
    thread.start()
    assert ready.wait(10)
    until(lambda: ask(path(), "status")["running"])
    yield handles["service"]
    handles["loop"].call_soon_threadsafe(handles["service"].close)
    thread.join(10)
    assert not thread.is_alive()


def path():
    return socket_path(SkuldConfig.from_json().db_path)


def until(condition, seconds=10):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.01)


# --- the commands, against a running service ---

def test_status_shows_what_runs_waits_and_is_wrong(world, service, monkeypatch, capsys):
    (world.targets / "beta").mkdir()
    (world.targets / "beta" / "pipeline.toml").write_text("known = 5")
    assert main(monkeypatch, "resume") == 0         # makes it look again, now
    until(lambda: ask(path(), "status")["problems"])
    assert main(monkeypatch, "status") == 0
    said = capsys.readouterr().out
    assert "running: acme full (job 2)" in said and "proteus: resolving 1,500/3,000, found 2" in said
    assert "1. acme check  (job 1, due " in said and "problem: " in said and "known (5) needs to be a file name" in said


def test_run_queues_in_the_service_and_says_where(service, monkeypatch, capsys):
    assert main(monkeypatch, "run", "acme", "check") == 0
    assert "job 1 is number 1 in the service's queue" in capsys.readouterr().out
    assert main(monkeypatch, "queue") == 0 and "(job 1, by hand)" in capsys.readouterr().out
    assert main(monkeypatch, "run", "acme", "full") == 2 and "running already" in capsys.readouterr().err


def test_a_test_run_waits_next_to_the_real_one(service, monkeypatch, capsys):
    assert main(monkeypatch, "run", "acme", "check", "--test") == 0
    assert "a test, its files go to " in capsys.readouterr().out
    assert main(monkeypatch, "queue") == 0
    said = capsys.readouterr().out
    assert "1. acme check (test)  (job 3, by hand)" in said and "2. acme check  (job 1, due" in said
    assert ask(path(), "run", target="acme", pipeline="check")["job"]["test"] is False       # left out: a real one


def test_pause_cancel_resume(service, monkeypatch, capsys):
    assert main(monkeypatch, "pause") == 0 and "acme full goes on (`skuld cancel 2` stops it)" in capsys.readouterr().out
    assert main(monkeypatch, "cancel", "2") == 0 and "stopping, it keeps what it found" in capsys.readouterr().out
    until(lambda: ask(path(), "status")["running"] is None)
    assert main(monkeypatch, "status") == 0
    said = capsys.readouterr().out
    assert "nothing runs now" in said and "paused: nothing new starts" in said and "coming:" in said
    assert main(monkeypatch, "run", "acme", "check") == 0 and "the queue is paused" in capsys.readouterr().out
    assert main(monkeypatch, "resume") == 0
    until(lambda: ask(path(), "status")["running"])
    assert main(monkeypatch, "log") == 0
    said = capsys.readouterr().out
    assert "acme full: stopped in 0m0" in said and "    huginn: stopped" in said


def test_move_and_cancel_in_the_queue(service, monkeypatch, capsys):
    assert main(monkeypatch, "move", "1", "1") == 0 and "1. acme check" in capsys.readouterr().out
    assert main(monkeypatch, "move", "99", "1") == 2 and "there is no job 99" in capsys.readouterr().err
    assert main(monkeypatch, "cancel", "1") == 0 and "taken out of the queue" in capsys.readouterr().out
    assert main(monkeypatch, "queue") == 0 and capsys.readouterr().out == "nothing is waiting\n"


# --- the socket ---

def test_only_this_user_can_open_it(service):
    assert stat.S_IMODE(path().stat().st_mode) == 0o600


def test_whatever_is_sent_gets_an_answer_and_the_service_goes_on(service):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(10)
        connection.connect(str(path()))
        reader = connection.makefile("rb")
        for line, error in ((b"hello", "not something Skuld can do"), (b"[]", "not something"), (b'{"do": "close"}', "not something"), (b'{"do": "move", "job": 1}', "move needs place (a whole number)"),
                            (b'{"do": "cancel", "job": true}', "cancel needs job"), (b'{"do": "run", "target": 5}', "run needs target (a name)"),
                            (b'{"do": "run", "target": "acme", "pipeline": "check", "test": 1}', "run needs test (true or false)")):
            connection.sendall(line + b"\n")
            reply = json.loads(reader.readline())
            assert reply["ok"] is False and error in reply["error"], line
        with pytest.raises((ConnectionError, AssertionError)):
            connection.sendall(b"x" * 100_000 + b"\n")          # too long: this connection ends, maybe before all of it was sent. Nothing else does
            assert reader.readline()
    assert ask(path(), "status")["running"]


def test_nothing_but_the_listed_requests_reaches_the_service():
    assert "error" in answer(None, b'{"do": "_begin"}') and "error" in answer(None, b'{"do": "__class__"}')


def test_a_socket_left_by_a_killed_service_is_no_obstacle(world, tmp_path):
    left = socket.socket(socket.AF_UNIX)
    left.bind(str(path()))
    left.close()
    with pytest.raises(NotRunning):
        ask(path(), "status")

    async def go():
        server = await listen(None, path())
        server.close()
    asyncio.run(go())


def test_without_a_runtime_folder_its_next_to_the_database(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert socket_path(tmp_path / "skuld.db") == tmp_path / "skuld.sock"


# --- without a service ---

@pytest.mark.parametrize("command", [("status",), ("watch",), ("queue",), ("pause",), ("resume",), ("cancel", "1"), ("move", "1", "1")])
def test_commands_that_need_the_service_say_so(world, monkeypatch, capsys, command):
    assert main(monkeypatch, *command) == 2 and "the service isn't running (`skuld service` starts it)" in capsys.readouterr().err


def test_a_run_without_the_service_is_in_the_history_and_never_next_to_another(world, monkeypatch, capsys):
    world.target(pipelines=BOTH)
    world.modules(Huginn={"code": 1, "stderr": "KeyError"})
    assert main(monkeypatch, "log") == 2 and "nothing ran yet" in capsys.readouterr().err
    assert main(monkeypatch, "run", "acme", "check") == 1
    capsys.readouterr()
    assert main(monkeypatch, "log", "acme") == 0 and "acme check: failed" in (said := capsys.readouterr().out) and "huginn: crashed: KeyError" in said
    with OnlyOne(SkuldConfig.from_json().db_path):
        assert main(monkeypatch, "run", "acme", "check") == 2 and "one at a time" in capsys.readouterr().err


def test_a_test_without_the_service_says_how_to_keep_it_after_all(world, monkeypatch, capsys):
    plan = world.target(pipelines='[pipelines.check]\nevery = "6h"\nsteps = ["huginn", "charon"]\n')
    world.modules(Huginn={"writes": found("www.example.com")}, Charon={"writes": checked()})
    assert main(monkeypatch, "run", "acme", "check", "--test") == 0
    said = capsys.readouterr().out
    command = said.splitlines()[-1].split()
    assert "nothing went into the store" in said and command[:4] == ["mimir", "import", "--target", "acme"]
    assert not world.db.exists() and not (plan.folder / "runs").exists()
    assert main(monkeypatch, "log") == 0 and "acme check (test): done" in capsys.readouterr().out
    # and that command does what it says, links included
    done = subprocess.run([sys.executable, str(REPO_ROOT / "Skuld" / "tests" / "mimir_here.py"), *command[1:]], capture_output=True, text=True, timeout=30, env=environment())
    assert done.returncode == 0, done.stderr
    with MimirQuery(world.db) as store:
        assert [run.format for run in store.runs("acme")] == ["resolved", "takeover"]


def test_a_failed_test_has_nothing_to_keep(world, monkeypatch, capsys):
    world.target(pipelines=BOTH)
    world.modules(Huginn={"code": 1})
    assert main(monkeypatch, "run", "acme", "check", "--test") == 1 and "mimir import" not in capsys.readouterr().out


def test_a_run_without_the_service_fetches_a_list_first_and_wont_start_without_any(world, monkeypatch, capsys):
    world.target(pipelines=BOTH)
    world.resolvers.unlink()
    world.modules(**{"Huginn update": [3, "not updated: it couldn't be fetched: 404", None]})
    assert main(monkeypatch, "run", "acme", "check") == 2 and "there is no resolver list" in capsys.readouterr().err and world.calls() == []
    world.modules(Huginn={"writes": found("www.example.com")}, **{"Huginn update": [0, "new resolver list: 700 resolvers", resolver_list(700)]})
    assert main(monkeypatch, "run", "acme", "check") == 0 and "new resolver list: 700 resolvers" in capsys.readouterr().err
    assert world.calls()[0]["settings"] == {"resolvers_path": str(world.resolvers)}


def test_times_are_shown_in_this_machines_own_time():
    here = datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc).astimezone()
    assert Skuld.moment("2026-12-24T18:00:00Z") == here.strftime("%a %d %b %H:%M")


# --- the service as a process ---

def test_the_service_starts_answers_and_ends_cleanly_when_told(world, monkeypatch, capsys):
    process = subprocess.Popen([sys.executable, str(REPO_ROOT / "Skuld" / "tests" / "skuld_here.py"), "service"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, env=environment() | {"XDG_RUNTIME_DIR": os.environ["XDG_RUNTIME_DIR"]})
    try:
        assert "Skuld is running" in process.stdout.readline()
        assert main(monkeypatch, "status") == 0 and "nothing runs now" in capsys.readouterr().out
        second = subprocess.run([sys.executable, str(REPO_ROOT / "Skuld" / "tests" / "skuld_here.py"), "service"], capture_output=True, text=True, timeout=30, env=environment())
        assert second.returncode == 2 and "one at a time" in second.stderr
        process.send_signal(signal.SIGTERM)
        assert process.wait(20) == 0 and not path().exists()
    finally:
        process.kill()
        process.stdout.close()


# --- the logic review of 2026-12-25 ---

def test_the_service_waits_for_a_run_by_hand_and_starts_after_it(world):
    # it ended with "a mistake in the settings", and systemd doesn't start that again
    with OnlyOne(SkuldConfig.from_json().db_path):
        process = subprocess.Popen([sys.executable, str(REPO_ROOT / "Skuld" / "tests" / "skuld_here.py"), "service"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, env=environment() | {"XDG_RUNTIME_DIR": os.environ["XDG_RUNTIME_DIR"]})
        assert "the service starts when that is done" in process.stdout.readline()
    try:
        assert "Skuld is running" in process.stdout.readline()
        process.send_signal(signal.SIGTERM)
        assert process.wait(20) == 0
    finally:
        process.kill()
        process.stdout.close()


def test_nothing_runs_by_hand_with_a_store_that_needs_a_rebuild(world, monkeypatch, capsys):
    world.target(pipelines=BOTH)
    conn = open_db(world.db)
    conn.execute("PRAGMA user_version = 1")
    conn.close()
    assert main(monkeypatch, "run", "acme", "check") == 2 and "mimir rebuild" in capsys.readouterr().err and world.calls() == []


# --- `skuld watch`, and the tables (decision SD2) ---

class Terminal(io.StringIO):
    def isatty(self):
        return True


def watch(monkeypatch, looks, between=lambda look: None, stream=None):
    # looks so many times, and then Ctrl-C
    seen = []

    def sleep(seconds):
        seen.append(seconds)
        if len(seen) == looks:
            raise KeyboardInterrupt
        between(len(seen))
    monkeypatch.setattr(Skuld.time, "sleep", sleep)
    if stream is not None:
        monkeypatch.setattr(sys, "stderr", stream)
        monkeypatch.setenv("COLUMNS", "160")
    return main(monkeypatch, "watch")


def test_watching_shows_what_runs_and_ends_without_ending_the_service(service, monkeypatch):
    stream = Terminal()
    assert watch(monkeypatch, 2, stream=stream) == 0
    assert "acme full  ·  " in stream.getvalue() and "1,500/3,000" in stream.getvalue() and "after this: acme check (in the queue)" in stream.getvalue()
    assert ask(path(), "status")["running"]["pipeline"] == "full"


def test_watching_goes_on_when_the_service_is_gone_for_a_while(service, monkeypatch, capsys):
    real, answers = Skuld.ask, iter([True, False, TimeoutError(), True])

    def sometimes(*arguments, **values):
        answer = next(answers)
        if answer is True:
            return real(*arguments, **values)
        raise answer or NotRunning("gone")
    monkeypatch.setattr(Skuld, "ask", sometimes)
    assert watch(monkeypatch, 4) == 0
    said = capsys.readouterr().err.splitlines()
    assert said.count("the service isn't running any more; this goes on when it is back (Ctrl-C ends it)") == 1
    assert sum(line.startswith("running: acme full (job 2)") for line in said) == 2        # said again when it is back


def test_in_a_log_watching_says_every_new_thing_once(service, monkeypatch, capsys):
    def between(look):
        if look == 2:
            ask(path(), "pause")
            ask(path(), "cancel", job=2)
            until(lambda: ask(path(), "status")["running"] is None)
    assert watch(monkeypatch, 4, between) == 0
    said = capsys.readouterr().err.splitlines()
    assert len(said) == len(set(said)) and any(line.endswith("acme full: stopped: huginn stopped") for line in said)
    assert "acme full: proteus: started" in said and "nothing starts: paused" in said and any(line.startswith("waiting: acme check (due") for line in said)
    assert any(line.startswith("coming: acme full at ") and line.endswith(": proteus") for line in said)


def test_status_queue_and_log_are_tables_in_a_terminal(service, monkeypatch):
    out = Terminal()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setenv("COLUMNS", "160")

    def said(*command):
        out.truncate(0)
        assert main(monkeypatch, *command) == 0
        return out.getvalue()
    assert "1,500/3,000" in said("status") and "waiting in the queue" in said("queue") and "waiting in the queue" in said("move", "1", "1")
    assert main(monkeypatch, "pause") == main(monkeypatch, "cancel", "2") == 0
    until(lambda: ask(path(), "status")["running"] is None)
    text = said("status")
    assert "nothing runs now" in text and "paused: nothing new starts until `skuld resume`" in text and "ran last" in text and "coming" in text and "next: " in text
    assert "huginn" in (log := said("log")) and "acme full" in log and "stopped in 0m0" in log and "job 2" in log and log.count("acme full") == 1
    assert "running: " not in text and main(monkeypatch, "cancel", "1") == 0
    assert "nothing is waiting" in said("queue")
    assert "    huginn: stopped" in said("--output", "plain", "log")
