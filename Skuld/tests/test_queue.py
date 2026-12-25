from datetime import datetime, timedelta, timezone
import sqlite3
import pytest
from Skuld.SkuldQueue import Job, OnlyOne, SkuldQueue, next_due

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


@pytest.fixture
def queue(tmp_path):
    return SkuldQueue(tmp_path / "targets" / "skuld.db")        # makes the folder too


def order(queue):
    return [job.target for job in queue.queued()]


# --- order ---

def test_by_hand_first_then_priority_then_the_most_overdue(queue):
    queue.add("late", "check", NOW, due=NOW - HOUR)
    queue.add("later", "check", NOW, due=NOW - 2 * HOUR)
    queue.add("important", "check", NOW, priority=5, due=NOW)
    queue.add("mine", "check", NOW, by_hand=True)
    queue.add("mine too", "check", NOW + HOUR, by_hand=True)
    assert order(queue) == ["mine", "mine too", "important", "later", "late"]


def test_a_move_by_hand_stays_when_others_come_in(queue):
    a, b, c = (queue.add(name, "check", NOW, due=NOW + n * HOUR) for n, name in enumerate("abc"))
    queue.move(c.id, 1)
    assert order(queue) == ["c", "a", "b"]
    queue.add("d", "check", NOW, due=NOW + 3 * HOUR)
    assert order(queue) == ["c", "a", "b", "d"]
    queue.move(c.id, 99)
    assert order(queue) == ["a", "b", "d", "c"]


def test_a_queued_job_started_by_hand_goes_to_the_front(queue):
    queue.add("a", "check", NOW, priority=9, due=NOW)
    b = queue.add("b", "check", NOW, due=NOW)
    queue.by_hand_now(b.id)
    assert order(queue) == ["b", "a"]


def test_a_pipeline_is_never_in_there_twice(queue):
    job = queue.add("a", "check", NOW)
    with pytest.raises(ValueError, match="already in the queue"):
        queue.add("a", "check", NOW, by_hand=True)
    queue.start(job.id, NOW)
    with pytest.raises(ValueError, match="already in the queue"):
        queue.add("a", "check", NOW)
    queue.add("a", "full", NOW)         # another pipeline of the same target can wait


def test_a_test_is_neither_the_same_job_nor_a_turn(queue):
    real = queue.add("a", "check", NOW, due=NOW)
    test = queue.add("a", "check", NOW, by_hand=True, test=True)
    assert (queue.waiting("a", "check").id, queue.waiting("a", "check", test=True).id) == (real.id, test.id)
    with pytest.raises(ValueError, match="already in the queue"):
        queue.add("a", "check", NOW, by_hand=True, test=True)
    queue.end(real.id, "done", NOW)
    queue.start(test.id, NOW)
    queue.end(test.id, "failed", NOW)
    assert queue.last("a", "check").id == real.id and [job.name for job in queue.history()] == ["a check (test)", "a check"]


def test_only_waiting_jobs_can_be_moved(queue):
    job = queue.add("a", "check", NOW)
    queue.start(job.id, NOW)
    for change in (lambda: queue.move(job.id, 1), lambda: queue.by_hand_now(job.id)):
        with pytest.raises(ValueError, match="isn't waiting"):
            change()
    with pytest.raises(ValueError, match="no job 99"):
        queue.move(99, 1)


# --- a job's life ---

def test_what_ended_is_history_with_its_steps(queue):
    job = queue.add("a", "check", NOW, due=NOW)
    queue.start(job.id, NOW)
    assert queue.running().id == job.id and queue.queued() == []
    queue.end(job.id, "failed", NOW + HOUR, "huginn crashed", [{"step": "huginn"}])
    (old,) = queue.history()
    assert (old.state, old.started_at, old.ended_at, old.message, old.steps) == ("failed", NOW, NOW + HOUR, "huginn crashed", [{"step": "huginn"}])
    assert queue.running() is None and queue.history("b") == []


def test_a_job_put_back_is_next_as_if_it_never_started(queue):
    a, b = queue.add("a", "check", NOW), queue.add("b", "check", NOW, by_hand=True)
    queue.start(a.id, NOW)
    queue.put_back(a.id)
    assert order(queue) == ["a", "b"] and queue.queued()[0].started_at is None


def test_everything_outlives_a_restart_and_what_ran_is_cut_off(tmp_path):
    path = tmp_path / "skuld.db"
    queue = SkuldQueue(path)
    a, b = queue.add("a", "check", NOW), queue.add("b", "check", NOW)
    queue.start(a.id, NOW)
    queue.paused = True
    queue.close()
    queue = SkuldQueue(path)
    assert [job.target for job in queue.cut_off(NOW)] == ["a"] and queue.last("a", "check").state == "interrupted"
    assert queue.paused and order(queue) == ["b"] and queue.cut_off(NOW) == []


# --- when something is due ---

def ended(queue, state, started=NOW, took=HOUR, retry=False, due=NOW):
    job = queue.add("a", "check", started, retry=retry, due=due)
    if started is not None:
        queue.start(job.id, started)
    queue.end(job.id, state, started + took)
    return queue.last("a", "check")


SIX, RETRY = timedelta(hours=6), timedelta(hours=1)


def test_the_first_time_is_now(queue):
    assert next_due(None, SIX, RETRY) == (None, False)


def test_it_counts_from_the_start_not_the_end(queue):
    assert next_due(ended(queue, "done"), SIX, RETRY) == (NOW + SIX, False)


def test_a_failure_gets_one_extra_try_an_hour_later(queue):
    assert next_due(ended(queue, "failed"), SIX, RETRY) == (NOW + 2 * HOUR, True)
    again = ended(queue, "failed", started=NOW + 2 * HOUR, retry=True)
    assert next_due(again, SIX, RETRY) == (NOW + 8 * HOUR, False)       # that one failed too: back to the schedule


def test_no_extra_try_when_the_schedule_is_sooner(queue):
    assert next_due(ended(queue, "failed"), HOUR, RETRY) == (NOW + HOUR, False)


def test_what_skuld_itself_cut_off_is_due_right_away_what_i_stopped_isnt(queue):
    assert next_due(ended(queue, "interrupted"), SIX, RETRY) == (None, False)
    assert next_due(ended(queue, "stopped"), SIX, RETRY) == (NOW + SIX, False)


def test_cancelling_skips_this_turn_but_only_if_it_was_its_turn(queue):
    turn = queue.add("a", "check", NOW, due=NOW)
    queue.end(turn.id, "cancelled", NOW + HOUR)
    assert next_due(queue.last("a", "check"), SIX, RETRY) == (NOW + 7 * HOUR, False)
    extra = queue.add("a", "full", NOW, by_hand=True)
    queue.end(extra.id, "cancelled", NOW + HOUR)
    assert queue.last("a", "full") is None


# --- the file ---

def test_a_file_that_isnt_a_database_or_from_a_newer_skuld_is_refused(tmp_path):
    (tmp_path / "text.db").write_text("not a database, just some text that is long enough to look at" * 10)
    with pytest.raises(ValueError, match="can't be used"):
        SkuldQueue(tmp_path / "text.db")
    conn = sqlite3.connect(tmp_path / "new.db")
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    with pytest.raises(ValueError, match="newer Skuld"):
        SkuldQueue(tmp_path / "new.db")


def test_only_one_can_run_pipelines(tmp_path):
    with OnlyOne(tmp_path / "skuld.db"):
        with pytest.raises(ValueError, match="one at a time"):
            with OnlyOne(tmp_path / "skuld.db"):
                pass
    with OnlyOne(tmp_path / "skuld.db"):
        pass


def test_a_run_from_the_future_doesnt_keep_a_pipeline_waiting():
    # the clock was a year ahead when it ran; without this it would wait that year
    every, retry = timedelta(hours=6), timedelta(hours=1)

    def last(ahead):
        return Job(1, "acme", "check", False, False, False, 0, None, "done", NOW, NOW + ahead, NOW + ahead, "", [])
    assert next_due(last(timedelta(days=365)), every, retry, NOW) == (None, False)
    assert next_due(last(timedelta(seconds=30)), every, retry, NOW) == (NOW + timedelta(seconds=30) + every, False)       # a clock that is corrected a little


def test_who_holds_the_lock_can_be_asked(tmp_path):
    assert OnlyOne(tmp_path / "skuld.db").taken_by() is None
    for who in ("service", "run"):
        with OnlyOne(tmp_path / "skuld.db", who=who):
            assert OnlyOne(tmp_path / "skuld.db").taken_by() == who
