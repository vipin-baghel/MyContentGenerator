"""Runs are long, so the request is not the run. PRD 12.

A job is one `mcg-content` / `mcg-produce` command run as a subprocess from
the server's working directory (so `config/mcg.yaml` and `history.jsonl`
resolve exactly as in a terminal there). Its output goes to
`<workspace>/jobs/<id>/log.txt` and its record to `job.json`, which holds the
pasteable command line: every web-started run is reproducible from a shell.

Two rules keep runs from colliding: one job per batch at a time, and one
`mcg-produce` job at a time across the server (one GPU, one ComfyUI).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from mcg_core.infra.files import write_text
from mcg_core.models.batch import now

PROGRAMS = {
    "mcg-kids": "mcg_produce.kids",
    "mcg-podcast": "mcg_produce.podcast",
    "mcg-content": "mcg_content.cli",
    "mcg-produce": "mcg_produce.cli",
}


class JobRefused(Exception):
    """A job that would collide with one already running."""


@dataclass
class Job:
    id: str
    program: str
    args: list[str]
    batch: str = ""
    label: str = ""
    status: str = "running"  # running | done | failed | stopped | lost
    exit_code: int | None = None
    started_at: str = field(default_factory=now)
    finished_at: str = ""
    pid: int = 0
    then: str = ""  # where the page should go when the job ends

    @property
    def command_line(self) -> str:
        return subprocess.list2cmdline([self.program, *self.args])

    @property
    def active(self) -> bool:
        return self.status == "running"


class JobManager:
    def __init__(self, workspace: Path, cwd: Path) -> None:
        self.root = workspace / "jobs"
        self.cwd = cwd
        self._procs: dict[str, subprocess.Popen] = {}
        # Reentrant: `start` holds it while asking `active()`, which polls.
        self._lock = threading.RLock()
        self.production_lock = threading.RLock()
        self.other_production_active = lambda: False
        self.root.mkdir(parents=True, exist_ok=True)
        self._recover()

    # -- records -----------------------------------------------------------------

    def _dir(self, job_id: str) -> Path:
        return self.root / job_id

    def log_path(self, job_id: str) -> Path:
        return self._dir(job_id) / "log.txt"

    def _save(self, job: Job) -> None:
        write_text(self._dir(job.id) / "job.json", json.dumps(asdict(job), indent=2) + "\n")

    def get(self, job_id: str) -> Job | None:
        if not job_id.isalnum():
            return None
        path = self._dir(job_id) / "job.json"
        try:
            return Job(**json.loads(path.read_text(encoding="utf-8")))
        except (FileNotFoundError, json.JSONDecodeError, TypeError):
            return None

    def all(self) -> list[Job]:
        jobs = [j for p in self.root.iterdir() if (j := self.get(p.name))]
        return sorted(jobs, key=lambda j: j.started_at, reverse=True)

    def active(self, batch: str | None = None) -> list[Job]:
        self.poll()
        return [j for j in self.all() if j.active and (batch is None or j.batch == batch)]

    def _recover(self) -> None:
        """A job recorded running whose process this server does not hold
        was cut off by a restart: its outcome is unknown."""
        for job in self.all():
            if job.active and job.id not in self._procs and not _alive(job.pid):
                job.status, job.finished_at = "lost", now()
                self._save(job)

    # -- running -----------------------------------------------------------------

    def start(
        self, program: str, args: list[str], *, batch: str = "", label: str = "", then: str = ""
    ) -> Job:
        if program not in PROGRAMS:
            raise ValueError(f"unknown program {program!r}")
        with self.production_lock, self._lock:
            if program == "mcg-produce" and self.other_production_active():
                raise JobRefused(
                    "Manhua, Podcast or Kids Stories is busy. Wait for it to finish."
                )
            running = self.active()
            if batch and any(j.batch == batch for j in running):
                raise JobRefused(f"a run is already going on batch {batch}")
            if program == "mcg-produce" and any(j.program == "mcg-produce" for j in running):
                raise JobRefused("a production is already running (one GPU, one at a time)")
            job = Job(
                id=uuid.uuid4().hex[:12],
                program=program,
                args=args,
                batch=batch,
                label=label,
                then=then,
            )
            folder = self._dir(job.id)
            folder.mkdir(parents=True)
            log = self.log_path(job.id).open("wb")
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            proc = subprocess.Popen(
                [sys.executable, "-m", PROGRAMS[program], *args],
                cwd=self.cwd,
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"},
                creationflags=flags,
            )
            log.close()
            job.pid = proc.pid
            self._procs[job.id] = proc
            self._save(job)
            return job

    def poll(self) -> None:
        with self._lock:
            for job_id, proc in list(self._procs.items()):
                code = proc.poll()
                if code is None:
                    continue
                job = self.get(job_id)
                del self._procs[job_id]
                if job is None:
                    continue
                if job.status == "running":
                    job.status = "done" if code == 0 else "failed"
                job.exit_code, job.finished_at = code, now()
                self._save(job)

    def stop(self, job_id: str) -> None:
        with self._lock:
            proc = self._procs.get(job_id)
            job = self.get(job_id)
            if proc is None or job is None or proc.poll() is not None:
                return
            job.status = "stopped"
            self._save(job)
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
        else:
            proc.terminate()

    def wait(self, job_id: str, timeout: float = 60.0) -> Job | None:
        """Block until a job ends (tests and the synchronous commands)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.poll()
            job = self.get(job_id)
            if job is None or not job.active:
                return job
            time.sleep(0.1)
        return self.get(job_id)

    def tail(self, job_id: str, lines: int = 400) -> str:
        try:
            raw = self.log_path(job_id).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return ""
        return "\n".join(raw.splitlines()[-lines:])


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def run_now(
    program: str, args: list[str], cwd: Path, timeout: float = 120.0
) -> tuple[int, str]:
    """Run a short command to completion (provide, select, gates, --json
    queries) and return its exit code and output."""
    proc = subprocess.run(
        [sys.executable, "-m", PROGRAMS[program], *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        check=False,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
