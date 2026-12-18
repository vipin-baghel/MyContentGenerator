"""The job index. PRD 5.5, 12.4.

Deliberately thin: what was run, where, as which process, and how it ended.
Everything else the UI shows is read from the bundle, because `script.json`
may be edited by hand between runs (PRD 4.5) and a second copy of story
state starts disagreeing with the first at that moment. So there are no
chapters, costs or gate results here — only the verdict the child's terminal
event announced, which is a fact about the run rather than the story.

SQLite, one connection per operation. FastAPI calls in from its threadpool
and the supervisor from its monitor threads; a connection per call is the
simplest thing that is safe across both, and at one operator's request rate
the cost is nothing. WAL keeps a reader from blocking the one writer.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

#: Waiting for a slot; never started.
QUEUED = "queued"
RUNNING = "running"
#: The child reported an outcome with exit code 0.
SUCCEEDED = "succeeded"
#: The child reported a failure, or crashed saying why.
FAILED = "failed"
#: The operator pressed stop.
STOPPED = "stopped"
#: The child vanished without saying why — killed, or lost across a server
#: restart. Its checkpoint is intact; resuming is offered, never taken.
INTERRUPTED = "interrupted"

ACTIVE = (QUEUED, RUNNING)
TERMINAL = (SUCCEEDED, FAILED, STOPPED, INTERRUPTED)
STATUSES = ACTIVE + TERMINAL

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS jobs (
    run_id          TEXT PRIMARY KEY,
    command         TEXT NOT NULL,
    argv            TEXT NOT NULL,
    cwd             TEXT NOT NULL,
    bundle          TEXT,
    status          TEXT NOT NULL CHECK (status IN ({", ".join(f"'{s}'" for s in STATUSES)})),
    pid             INTEGER,
    pid_created     REAL,
    exit_code       INTEGER,
    verdict         TEXT,
    error           TEXT,
    stop_requested  INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    started_at      TEXT,
    ended_at        TEXT,
    run_dir         TEXT NOT NULL,
    argv_path       TEXT NOT NULL,
    events_path     TEXT NOT NULL,
    stdout_path     TEXT NOT NULL,
    resumes_run_id  TEXT
);
CREATE INDEX IF NOT EXISTS jobs_by_status ON jobs (status, created_at);
"""


def utc_now() -> str:
    """UTC, ISO 8601, second precision: the one timestamp format in the index."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_run_id(now: datetime | None = None) -> str:
    """`r_YYYYMMDD_HHMM_xxxx`: sortable by eye, unique by the suffix."""
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%d_%H%M")
    return f"r_{stamp}_{secrets.token_hex(2)}"


@dataclass(frozen=True)
class Job:
    run_id: str
    command: str
    argv: list[str]
    cwd: str
    bundle: str | None
    status: str
    run_dir: str
    argv_path: str
    events_path: str
    stdout_path: str
    created_at: str
    pid: int | None = None
    #: When the process started (`runs.process_start`: seconds since boot on
    #: Linux, the creation time elsewhere), which is what tells this pid from
    #: a later process that reused the number.
    pid_created: float | None = None
    exit_code: int | None = None
    verdict: str | None = None
    #: Why it failed, in the child's words, redacted. Short.
    error: str | None = None
    stop_requested: bool = False
    started_at: str | None = None
    ended_at: str | None = None
    resumes_run_id: str | None = None

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL

    @property
    def started(self) -> bool:
        return self.started_at is not None

    def as_dict(self) -> dict:
        out = asdict(self)
        out["stop_requested"] = bool(self.stop_requested)
        return out


class JobIndex:
    """`<workspace>/jobs.db`."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # The directory and the schema are checked on every connection, not
        # just the first: nothing holds the file open between operations, so
        # it can be deleted under a running server, and the next connect
        # would then create an empty database with no table in it.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Autocommit: every statement here is a single atomic write, and the
        # ones that must not race (claim, finish) say so in their WHERE.
        with closing(sqlite3.connect(self.path, timeout=10, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout = 10000")
            if not _prepared(db):
                with _SETUP_LOCK:
                    _prepare(db)
            yield db

    # -- writes --------------------------------------------------------------

    def create(self, job: Job) -> None:
        row = job.as_dict()
        row["argv"] = json.dumps(job.argv, ensure_ascii=False)
        row["stop_requested"] = int(job.stop_requested)
        columns = ", ".join(row)
        marks = ", ".join(f":{k}" for k in row)
        with self._connect() as db:
            db.execute(f"INSERT INTO jobs ({columns}) VALUES ({marks})", row)

    def claim(self, run_id: str) -> bool:
        """queued -> running, atomically. False if someone else got there first."""
        with self._connect() as db:
            cur = db.execute(
                "UPDATE jobs SET status = ?, started_at = ? WHERE run_id = ? AND status = ?",
                (RUNNING, utc_now(), run_id, QUEUED),
            )
            return cur.rowcount == 1

    def set_process(self, run_id: str, *, pid: int, pid_created: float | None) -> bool:
        """Record the process a job runs as. False if there is no such job."""
        with self._connect() as db:
            cur = db.execute(
                "UPDATE jobs SET pid = ?, pid_created = ? WHERE run_id = ?",
                (pid, pid_created, run_id),
            )
            return cur.rowcount == 1

    def request_stop(self, run_id: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE jobs SET stop_requested = 1 WHERE run_id = ?", (run_id,))

    def finish(
        self,
        run_id: str,
        *,
        status: str,
        exit_code: int | None = None,
        verdict: str | None = None,
        error: str | None = None,
        only_from: tuple[str, ...] = ACTIVE,
    ) -> bool:
        """Record an outcome, once. False if the job had already moved on.

        The WHERE is what makes "exactly once" hold when a monitor and a stop,
        or two monitors, reach the same job at the same moment. `only_from`
        narrows it further: stopping a queued job must not also stop one that
        was claimed and started in the meantime.
        """
        if status not in TERMINAL:
            raise ValueError(f"{status!r} is not a terminal status")
        placeholders = ", ".join("?" for _ in only_from)
        with self._connect() as db:
            cur = db.execute(
                "UPDATE jobs SET status = ?, exit_code = ?, verdict = ?, error = ?, "
                f"ended_at = ? WHERE run_id = ? AND status IN ({placeholders})",
                (status, exit_code, verdict, error, utc_now(), run_id, *only_from),
            )
            return cur.rowcount == 1

    # -- reads ---------------------------------------------------------------

    def get(self, run_id: str) -> Job | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE run_id = ?", (run_id,)).fetchone()
        return _job(row) if row else None

    def list(self, *, status: str | None = None, limit: int = 100) -> list[Job]:
        """Newest first."""
        query, args = "SELECT * FROM jobs", []
        if status:
            query += " WHERE status = ?"
            args.append(status)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        args.append(limit)
        with self._connect() as db:
            return [_job(r) for r in db.execute(query, args).fetchall()]

    def active(self) -> list[Job]:
        """Queued and running, oldest first — the order the queue runs in."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM jobs WHERE status IN (?, ?) ORDER BY created_at, rowid",
                ACTIVE,
            ).fetchall()
        return [_job(r) for r in rows]

    def running_count(self) -> int:
        with self._connect() as db:
            return db.execute(
                "SELECT COUNT(*) FROM jobs WHERE status = ?", (RUNNING,)
            ).fetchone()[0]


#: Serialises making an index ready (WAL, then the table). Switching the
#: journal mode needs the database to itself, and SQLite refuses a connection
#: that races for it at once — `database is locked`, whatever the busy timeout
#: — so concurrent first requests on a new or recreated index failed.
_SETUP_LOCK = threading.Lock()


def _prepared(db: sqlite3.Connection) -> bool:
    """Whether the index is already WAL and has its table: then nothing on
    this connection needs the database to itself."""
    mode = db.execute("PRAGMA journal_mode").fetchone()[0]
    if str(mode).lower() != "wal":
        return False
    found = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'jobs'"
    ).fetchone()
    return found is not None


def _prepare(db: sqlite3.Connection) -> None:
    """WAL, then the schema. Both idempotent; a second process switching the
    mode at the same moment is waited out rather than failed on."""
    for attempt in range(20):
        try:
            db.execute("PRAGMA journal_mode = WAL")
            break
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or attempt == 19:
                raise
            time.sleep(0.05)
    db.executescript(_SCHEMA)


def _job(row: sqlite3.Row) -> Job:
    data = dict(row)
    data["argv"] = json.loads(data["argv"])
    data["stop_requested"] = bool(data["stop_requested"])
    return Job(**data)


__all__ = [
    "ACTIVE",
    "FAILED",
    "INTERRUPTED",
    "QUEUED",
    "RUNNING",
    "STATUSES",
    "STOPPED",
    "SUCCEEDED",
    "TERMINAL",
    "Job",
    "JobIndex",
    "new_run_id",
    "utc_now",
]
