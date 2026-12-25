# What waits, what runs and what ran: Skuld's own database (decision SK2), and the two rules about time and order.
#   When: a pipeline is due `every` after its last start; after a failure once sooner (decision OR6b).
#   Order: started by hand first, then priority, then the most overdue; moving one by hand overrules that.
# Everything here is about jobs. A job is one time that a pipeline runs, from the moment it's queued; it stays as history.
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import fcntl
import json
import pathlib
import sqlite3

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE jobs (
    id          INTEGER PRIMARY KEY,
    target      TEXT NOT NULL,
    pipeline    TEXT NOT NULL,
    by_hand     INTEGER NOT NULL,       -- started with a command, not by its schedule
    test        INTEGER NOT NULL,       -- a test run (decision TR1): not in the store, and not its turn in the schedule
    retry       INTEGER NOT NULL,       -- the one extra try after a failure
    priority    INTEGER NOT NULL,
    due         TEXT,                   -- since when it had to run; NULL when only started by hand
    place       INTEGER,                -- where in the queue, 1 is next; NULL once it left the queue
    state       TEXT NOT NULL,
    queued_at   TEXT NOT NULL,
    started_at  TEXT,
    ended_at    TEXT,
    message     TEXT NOT NULL DEFAULT '',
    steps       TEXT NOT NULL DEFAULT '[]'      -- JSON: how each step went, and where its files are
);
CREATE INDEX jobs_of_a_pipeline ON jobs (target, pipeline, id);
CREATE TABLE switches (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

QUEUED, RUNNING = "queued", "running"
DONE, FAILED, STOPPED, CANCELLED = "done", "failed", "stopped", "cancelled"
CLOCK_TOLERANCE = timedelta(hours=1)        # a clock is corrected by seconds all the time; that means nothing
INTERRUPTED = "interrupted"         # Skuld itself ended while it ran: it starts again


@dataclass(frozen=True)
class Job:
    id: int
    target: str
    pipeline: str
    by_hand: bool
    test: bool
    retry: bool
    priority: int
    due: datetime | None
    state: str
    queued_at: datetime
    started_at: datetime | None
    ended_at: datetime | None
    message: str
    steps: list[dict]

    @property
    def name(self) -> str:
        return f"{self.target} {self.pipeline}" + (" (test)" if self.test else "")

    @property
    def rank(self) -> tuple:
        # smaller goes first
        return (not self.by_hand, -self.priority, self.due or self.queued_at)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_text(moment: datetime | None) -> str | None:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if moment is not None else None


def from_text(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text is not None else None


def next_due(last: Job | None, every: timedelta, retry_after: timedelta, now: datetime | None = None) -> tuple[datetime | None, bool]:
    # when a pipeline is due after its last job, and whether that is the extra try. None: right now
    if last is None or last.state == INTERRUPTED:
        return None, False
    if now is not None and (last.started_at or last.ended_at) > now + CLOCK_TOLERANCE:
        return None, False          # it ran in the future: the clock was wrong then, or was set back since
    usual = (last.started_at or last.ended_at) + every
    if last.state == FAILED and not last.retry and last.ended_at + retry_after < usual:
        return last.ended_at + retry_after, True
    return usual, False


class SkuldQueue:
    def __init__(self, db_path: str | pathlib.Path):
        path = pathlib.Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        try:
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                with self.conn:
                    self.conn.executescript(f"BEGIN; {SCHEMA} PRAGMA user_version = {SCHEMA_VERSION};")
        except sqlite3.DatabaseError as error:
            self.conn.close()
            raise ValueError(f"{path} can't be used as Skuld's database: {error}") from None
        if version > SCHEMA_VERSION:
            self.conn.close()
            raise ValueError(f"{path} was made by a newer Skuld (schema {version}, this one knows {SCHEMA_VERSION})")

    def close(self) -> None:
        self.conn.close()

    # --- looking ---

    def queued(self) -> list[Job]:
        return self._jobs("WHERE state = 'queued' ORDER BY place")

    def running(self) -> Job | None:
        return next(iter(self._jobs("WHERE state = 'running'")), None)

    def job(self, job_id: int) -> Job:
        found = self._jobs("WHERE id = ?", job_id)
        if not found:
            raise ValueError(f"there is no job {job_id}")
        return found[0]

    def waiting(self, target: str, pipeline: str, test: bool = False) -> Job | None:
        # its job that is queued or running, if there is one: a pipeline is never in there twice. A test and a real run of
        # it are two things: one doesn't stand in for the other
        return next(iter(self._jobs("WHERE target = ? AND pipeline = ? AND test = ? AND state IN ('queued', 'running')", target, pipeline, test)), None)

    def last(self, target: str, pipeline: str) -> Job | None:
        # its latest job that counts for the schedule. A test doesn't, nor one that was only started by hand and cancelled
        # before it began
        return next(iter(self._jobs("""WHERE target = ? AND pipeline = ? AND NOT test AND state NOT IN ('queued', 'running')
                                       AND NOT (state = 'cancelled' AND due IS NULL) ORDER BY id DESC LIMIT 1""", target, pipeline)), None)

    def history(self, target: str | None = None, limit: int = 20) -> list[Job]:
        # what ended, newest first
        return self._jobs("WHERE state NOT IN ('queued', 'running') AND (? IS NULL OR target = ?) ORDER BY ended_at DESC, id DESC LIMIT ?", target, target, limit)

    # --- changing ---

    def add(self, target: str, pipeline: str, now: datetime, by_hand: bool = False, retry: bool = False, priority: int = 0, due: datetime | None = None,
            test: bool = False) -> Job:
        if self.waiting(target, pipeline, test) is not None:
            raise ValueError(f"{target} {pipeline} is already in the queue")
        with self.conn:
            job_id = self.conn.execute("INSERT INTO jobs (target, pipeline, by_hand, test, retry, priority, due, state, queued_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?)",
                                       (target, pipeline, by_hand, test, retry, priority, to_text(due), to_text(now))).lastrowid
            self._put_in_place(job_id)
        return self.job(job_id)

    def by_hand_now(self, job_id: int) -> Job:
        # a queued job that is started by hand after all: it goes where those go
        with self.conn:
            self._only_queued(job_id)
            self.conn.execute("UPDATE jobs SET by_hand = 1 WHERE id = ?", (job_id,))
            self._put_in_place(job_id)
        return self.job(job_id)

    def move(self, job_id: int, place: int) -> None:
        with self.conn:
            self._only_queued(job_id)
            order = [job.id for job in self.queued() if job.id != job_id]
            order.insert(max(place, 1) - 1, job_id)
            self._set_order(order)

    def start(self, job_id: int, now: datetime) -> None:
        with self.conn:
            self.conn.execute("UPDATE jobs SET state = 'running', place = NULL, started_at = ? WHERE id = ?", (to_text(now), job_id))
            self._set_order([job.id for job in self.queued()])

    def put_back(self, job_id: int, steps: list[dict] = ()) -> None:
        # it started, but couldn't go on (no usable network): next in line again. steps: what it finished, which it doesn't do again
        with self.conn:
            self.conn.execute("UPDATE jobs SET state = 'queued', started_at = NULL, steps = ? WHERE id = ?", (json.dumps(list(steps)), job_id))
            self._set_order([job_id] + [job.id for job in self.queued() if job.id != job_id])

    def end(self, job_id: int, state: str, now: datetime, message: str = "", steps: list[dict] = (), no_retry: bool = False) -> None:
        # no_retry: a failure that would only happen again, so the job counts as its own extra try
        with self.conn:
            self.conn.execute("UPDATE jobs SET state = ?, place = NULL, ended_at = ?, message = ?, steps = ?, retry = retry OR ? WHERE id = ?",
                              (state, to_text(now), message, json.dumps(list(steps)), no_retry, job_id))
            self._set_order([job.id for job in self.queued()])

    def cut_off(self, now: datetime, state: str = INTERRUPTED, why: str = "Skuld ended while it ran") -> list[Job]:
        # when nothing runs: what the database still calls running. At the start that is what was going on when Skuld last ended
        # without a goodbye (a crash, the power), and it starts again. Later on it is a job whose end couldn't be written down
        lost = self._jobs("WHERE state = 'running'")
        for job in lost:
            self.end(job.id, state, now, why)
        return lost

    @property
    def paused(self) -> bool:
        # kept in the database: a pause outlives a restart
        row = self.conn.execute("SELECT value FROM switches WHERE name = 'paused'").fetchone()
        return row is not None and row["value"] == "yes"

    @paused.setter
    def paused(self, value: bool) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO switches VALUES ('paused', ?)", ("yes" if value else "no",))

    # --- helpers ---

    def _jobs(self, where: str, *values) -> list[Job]:
        return [Job(id=row["id"], target=row["target"], pipeline=row["pipeline"], by_hand=bool(row["by_hand"]), test=bool(row["test"]), retry=bool(row["retry"]),
                    priority=row["priority"], due=from_text(row["due"]), state=row["state"], queued_at=from_text(row["queued_at"]),
                    started_at=from_text(row["started_at"]), ended_at=from_text(row["ended_at"]), message=row["message"], steps=json.loads(row["steps"]))
                for row in self.conn.execute(f"SELECT * FROM jobs {where}", values)]

    def _only_queued(self, job_id: int) -> None:
        if self.job(job_id).state != QUEUED:
            raise ValueError(f"job {job_id} isn't waiting in the queue (it is {self.job(job_id).state})")

    def _put_in_place(self, job_id: int) -> None:
        # before the first job that ranks behind it. The others keep their order, also when it was changed by hand
        new = self.job(job_id)
        others = [job for job in self.queued() if job.id != job_id]
        spot = next((i for i, job in enumerate(others) if new.rank < job.rank), len(others))
        self._set_order([job.id for job in others[:spot]] + [job_id] + [job.id for job in others[spot:]])

    def _set_order(self, order: list[int]) -> None:
        self.conn.executemany("UPDATE jobs SET place = ? WHERE id = ?", [(place, job_id) for place, job_id in enumerate(order, 1)])


class OnlyOne:
    """Held by whatever runs pipelines (the service, or `skuld run` without it), so two never run side by side. The system
    lets go of it when the process ends, however it ends."""

    def __init__(self, db_path: str | pathlib.Path, who: str = "run", wait: bool = False):
        # who: said to whoever finds it taken. wait: until the other one is done, instead of a ValueError
        self.path, self.who, self.wait = pathlib.Path(f"{db_path}.lock"), who, wait

    def __enter__(self) -> "OnlyOne":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = open(self.path, "a+")       # not "w": that would empty it before it is ours
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | (0 if self.wait else fcntl.LOCK_NB))
        except OSError:
            self.file.close()
            raise ValueError("another Skuld is running pipelines already; one at a time") from None
        self.file.truncate(0)
        self.file.write(self.who)
        self.file.flush()
        return self

    def taken_by(self) -> str | None:
        """Who has it now; None: nobody."""
        try:
            with OnlyOne(self.path.with_suffix("")):
                return None
        except ValueError:
            return self.path.read_text()

    def __exit__(self, *_) -> None:
        self.file.close()
