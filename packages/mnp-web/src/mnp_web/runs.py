"""The supervisor: spawn, watch, reap, stop, re-adopt. PRD 5.5, 12.4, NFR21.

A run is a process and a directory, not a request. `submit` records a job and
returns; the process is started when a slot is free (`max_concurrent_runs`,
FIFO), and a monitor thread records how it ended.

The rules this module exists to keep:

* **The child does not depend on this server.** Its stdout and stderr go
  straight to files in the run directory, not through pipes, and it runs in
  its own process group (its own session on POSIX, its own hidden console on
  Windows, out of this server's job object where Windows allows it). Stopping
  or restarting the server never stops a run, and a pipe that closed with the
  server cannot kill a child that writes to it.
* **A restart re-adopts, exactly once, or says what happened.** Every job
  left `running` is checked on startup: a live pid whose creation time
  matches the one recorded is the same process and is watched again; one
  that does not match is somebody else's process that inherited the number,
  and is never adopted or killed. A dead one is finished from its terminal
  event, or recorded `interrupted` — and never resumed automatically (PRD
  12.4). A workspace lock keeps a second server from adopting the same runs.
* **Stop means the whole tree.** mnp-story runs `claude`, and on Windows the
  console-script launcher runs mnp-story, so the pid this server knows is
  the top of three generations. All of them are stopped.

Process-tree work uses psutil. It is the one library that enumerates
descendants, compares creation times (the pid-reuse guard) and waits on a
process that is not this one's child on both platforms; `taskkill /T` needs
the root alive and cannot tell a reused pid, and `killpg` is POSIX-only and
misses a descendant that left the group.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from pathlib import Path

import psutil
from mnp_core.infra.errors import ConfigError
from mnp_core.infra.redaction import Redactor

from mnp_web import jobs
from mnp_web.events import StreamSummary, error_text, summarize
from mnp_web.jobs import Job, JobIndex, new_run_id, utc_now
from mnp_web.programs import (
    CHILD_ENV,
    PRODUCE_COMMANDS,
    child_env,
    command_too_long,
    story_program,
)
from mnp_web.settings import WebSettings

log = logging.getLogger(__name__)

ARGV_FILE = "argv.json"
#: The child's stderr. Under `--log-json` that is the event stream (PRD 12.7):
#: one JSON object per line, which is why it is named for what it holds.
EVENTS_FILE = "events.jsonl"
#: The child's stdout: the human report, kept for diagnosis.
STDOUT_FILE = "stdout.log"
LOCK_FILE = "server.lock"

#: psutil reports creation time as a float; the same process always reports
#: the same value, and a process reusing the pid was created later.
_SAME_PROCESS_S = 0.01

#: Linux reports a start time that moves with the wall clock (`process_start`).
_BOOT_RELATIVE = sys.platform.startswith("linux")

#: The longest wait between attempts to record how a run ended.
_SETTLE_MAX_S = 30.0


class Conflict(Exception):
    """Another active job already writes the same bundle."""

    def __init__(self, job: Job) -> None:
        super().__init__(f"run {job.run_id} is {job.status} on {job.bundle}")
        self.job = job


class ProgramMissing(Exception):
    pass


class BundleHeld(Exception):
    """A bundle the Edit screen is writing or validating at this moment
    (`Supervisor.hold`). A run started on it now could read a script half
    way between two versions, or have its own bundle re-stamped under it."""

    def __init__(self, bundle: Path, why: str) -> None:
        super().__init__(f"{why} on {bundle}; start the run again in a moment")
        self.bundle = bundle
        self.why = why


class Unstoppable(Exception):
    """A running job with no process this server can find: never marked
    stopped, because the bundle would then look free while it may still be
    writing it."""

    def __init__(self, job: Job) -> None:
        super().__init__(
            f"run {job.run_id} is recorded as running, but its process was never "
            "recorded, so this server cannot find it to stop it. If an mnp-story is "
            f"still writing {job.bundle or 'its bundle'}, end it from the operating "
            "system; restarting mnp-web records the run as interrupted."
        )
        self.job = job


def launch_failure(program: str, exc: OSError) -> str:
    """Why a child could not be started, in words that name the real cause.

    A command line over the operating system's limit (32,767 characters on
    Windows) fails in CreateProcess with an error that says nothing of the
    program being missing, and must not read as though it were.
    """
    if command_too_long(exc):
        return (
            f"could not start {program}: the request is too long to pass on a command "
            f"line ({exc}). Shorten the premise or another long value."
        )
    return f"could not start {program}: {exc}"


# -- processes ----------------------------------------------------------------


def process_start(proc: psutil.Process) -> float:
    """When `proc` started, as a value that stays the same for its lifetime.

    Linux: seconds since boot. psutil's `create_time()` there is the kernel's
    start tick plus a fresh read of the boot time, and the boot time moves
    whenever the wall clock is stepped (NTP, a resync after sleep, a manual
    change) — so the epoch figure of a process that never changed can move by
    a second or more, and a live run would look like a reused pid: never
    stopped, never re-adopted. Subtracting the boot time read alongside it
    leaves the tick, which never moves. Windows records the creation time
    once, in the kernel, and it does not follow the clock.
    """
    created = proc.create_time()
    if _BOOT_RELATIVE:
        return created - psutil.boot_time()
    return created


def _create_time(pid: int) -> float | None:
    try:
        return process_start(psutil.Process(pid))
    except psutil.Error:
        return None


def live_process(pid: int | None, created: float | None) -> psutil.Process | None:
    """The process `pid` if it is still the one that was started, else None.

    Pids are reused, quickly on Windows. Without the creation-time check a
    restarted server would adopt — and a stop would kill — whatever unrelated
    process now has the number.
    """
    if pid is None or created is None:
        return None
    try:
        proc = psutil.Process(pid)
        if abs(process_start(proc) - created) > _SAME_PROCESS_S:
            return None
        if proc.status() == psutil.STATUS_ZOMBIE:
            return None
        return proc
    except psutil.Error:
        return None


def _descendants(proc: psutil.Process) -> list[psutil.Process]:
    """Every descendant of `proc`, each checked against its own parent.

    Not `children(recursive=True)`: that checks every descendant's creation
    time against the root's only. Windows never reparents an orphan, so a
    process whose parent has exited keeps that parent's pid as its ppid; once
    the pid is reused by one of the run's processes, the orphan — an
    unrelated program, started after the run — passes the root's check and
    would be suspended and killed with the run. A child is never older than
    its parent, and the one-level `children()` checks exactly that, edge by
    edge.
    """
    found: list[psutil.Process] = []
    seen = {proc.pid}
    stack = [proc]
    while stack:
        parent = stack.pop()
        try:
            children = parent.children()
        except psutil.Error:
            continue
        for child in children:
            if child.pid not in seen:
                seen.add(child.pid)
                found.append(child)
                stack.append(child)
    return found


def _running(proc: psutil.Process) -> bool:
    """Alive, and not a zombie waiting to be reaped."""
    try:
        return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def _wait_gone(procs: Sequence[psutil.Process], timeout: float) -> None:
    """Wait for `procs` to exit, without reaping any of them.

    Not `psutil.wait_procs`: on POSIX it calls `os.waitpid`, which reaps a
    child of this process — and the root of a run is one, this server's own
    Popen. Reaped there, the monitor's `Popen.wait` finds no child and CPython
    reports exit code 0, so every stopped run would be recorded as a clean
    exit. A zombie counts as gone; the monitor collects its status.
    """
    deadline = time.monotonic() + timeout
    alive = list(procs)
    while alive:
        alive = [p for p in alive if _running(p)]
        if not alive or time.monotonic() >= deadline:
            return
        time.sleep(0.02)


def _freeze(root: psutil.Process) -> list[psutil.Process]:
    """Suspend `root` and every descendant, until enumerating finds no more.

    A suspended process cannot start another, so once a pass finds nothing
    new the tree is complete — which is what closes the race between listing
    the children and killing them, where a `claude` started in between would
    otherwise outlive the stop. No scan of the whole process table: that
    costs seconds on Windows, and children-of costs milliseconds.
    """
    frozen: dict[int, psutil.Process] = {}
    for _ in range(20):
        found = [root, *_descendants(root)]
        new = [p for p in found if p.pid not in frozen]
        if not new:
            break
        for proc in new:
            with contextlib.suppress(psutil.Error):
                proc.suspend()
            frozen[proc.pid] = proc
    return list(frozen.values())


def kill_tree(pid: int | None, created: float | None, *, grace_s: float = 5.0) -> list[int]:
    """Stop `pid` and every descendant. Returns the pids killed.

    POSIX gets a graceful first step: SIGINT to the child's process group,
    which Python turns into KeyboardInterrupt so the CLI unwinds the way
    Ctrl-C would (NFR7), then SIGKILL for anything still there after the
    grace. Windows has no equivalent to send: the child runs without a
    console this server shares, so there is no Ctrl-Break to deliver, and
    TerminateProcess is the only stop there is. That is safe for the same
    reason Ctrl-C is: the run is checkpointed per chapter and every
    checkpoint write is atomic.
    """
    root = live_process(pid, created)
    if root is None:
        return []

    before: list[psutil.Process] = []
    if os.name == "posix":
        before = [root, *_descendants(root)]
        # A group this child leads: it was started in a session of its own.
        with contextlib.suppress(OSError):
            os.killpg(root.pid, signal.SIGINT)
        _wait_gone(before, grace_s)

    tree = _freeze(root) if live_process(pid, created) is not None else []
    # On POSIX a process whose parent exited during the grace is reparented
    # and no longer a descendant; it was listed before, and is still owed a kill.
    seen = {p.pid for p in tree}
    tree += [p for p in before if p.pid not in seen and p.is_running()]
    killed = _kill_all(tree)
    if os.name == "posix":
        with contextlib.suppress(OSError):
            os.killpg(root.pid, signal.SIGKILL)
    return killed


def _kill_all(procs: Sequence[psutil.Process]) -> list[int]:
    killed = []
    for proc in procs:
        try:
            proc.kill()
            killed.append(proc.pid)
        except psutil.NoSuchProcess:
            killed.append(proc.pid)
        except psutil.Error:
            log.warning("could not kill pid %s", proc.pid)
    _wait_gone(procs, 5.0)
    return killed


def _launch(argv: list[str], **kwargs) -> subprocess.Popen:
    """Start a child that outlives this server.

    Windows: a new process group and a hidden console of its own, so neither
    Ctrl-C in the server's terminal nor closing that terminal reaches it; and
    out of this server's job object if the job allows it, because a launcher
    that kills its job on exit would otherwise take the run with it. A job
    that forbids breakaway refuses the flag with access denied, and the child
    is started inside it rather than not at all.
    POSIX: a new session, so the terminal's SIGHUP and SIGINT do not reach it.

    stdin is a pipe, closed at once: the child reads end-of-file and knows
    nobody is there. Not the null device — Windows reports NUL as a console
    (`isatty()` is True), so an `mnp-story` asked to confirm would wait on
    "Continue?", read EOF and abort. A run the CLI would ask about is given
    `--yes` when this server admits it (`launch.start_run`); anything that
    still asked is refused, exit 2, rather than left blocking.
    """
    kwargs.setdefault("stdin", subprocess.PIPE)
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen(
                argv, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kwargs
            )
        except OSError as exc:
            if getattr(exc, "winerror", None) != 5:
                raise
            proc = subprocess.Popen(argv, creationflags=flags, **kwargs)
    else:
        proc = subprocess.Popen(argv, start_new_session=True, **kwargs)
    if proc.stdin is not None:
        proc.stdin.close()
    return proc


#: What cmd.exe reads as syntax in an argument, quotes included.
_CMD_SPECIAL = re.compile(r'([()%!^"<>&|])')


def command_line(argv: Sequence[str]) -> str | None:
    """The same invocation as one line to paste into a shell: POSIX sh, or
    on Windows cmd.exe — not PowerShell, which parses a line its own way.

    cmd.exe reads the line before the program's C runtime splits it, and
    knows nothing of the runtime's `\\"`: `list2cmdline` alone lets a premise
    holding `"Smith & Sons"` flip cmd's quote state and run the rest of the
    line as commands. So every argument after the program is quoted for the
    runtime and then every character cmd.exe treats specially — the quotes
    too — is escaped with `^`, which cmd consumes and the program never sees.
    `%` escaped that way survives too: `%NAME^%` names no variable. The
    program itself is one plain quoted token, which is how cmd finds it.

    None when no single cmd.exe line can carry the arguments (a line break),
    or the program path holds a character cmd would expand. `argv` is exact
    either way; this line is a convenience for pasting.
    """
    if os.name != "nt":
        return shlex.join(argv)
    program, *args = argv
    if any(ch in "\r\n" for arg in argv for ch in arg) or any(c in program for c in '"%'):
        return None
    rest = _CMD_SPECIAL.sub(r"^\1", subprocess.list2cmdline(args))
    return f'"{program}"' + (f" {rest}" if rest else "")


# -- outcome ------------------------------------------------------------------


def classify(
    summary: StreamSummary, exit_code: int | None, *, stopped: bool
) -> tuple[str, int | None, str | None, str | None]:
    """How a run ended: `(status, exit_code, verdict, error)`.

    In order: a `run.finish` means the command did its work, and its exit
    code says whether that work passed. A stop the operator asked for is
    `stopped`, whatever the child said on the way down. A `run.error` is a
    failure in the child's own words. Past that the stream has no outcome,
    and its last lines decide: unstructured text is a crash that said why
    (`failed`, with the text); a stream that simply stops is a process that
    was killed (`interrupted`). Never blank: a failure always carries text.

    The process's exit code is preferred to the one the stream reported —
    a crash after `run.finish` is still a crash — except after a stop, when
    the process code is whatever the kill left.
    """
    terminal = summary.terminal or {}
    reported = terminal.get("exit_code")
    code = (
        exit_code
        if exit_code is not None
        else (reported if isinstance(reported, int) else None)
    )

    if stopped and isinstance(reported, int) and not isinstance(reported, bool):
        # The process's code is the kill's, not the CLI's: a run stopped
        # after it reported its outcome ended the way it said it did.
        code = reported

    if summary.finish is not None:
        verdict = summary.finish.get("verdict")
        verdict = verdict if isinstance(verdict, str) else None
        if code == 0:
            return jobs.SUCCEEDED, 0, verdict, None
        return (
            jobs.FAILED,
            code,
            verdict,
            error_text(summary) or _finished_with(summary.finish, code) or _exited(code),
        )
    if stopped:
        return jobs.STOPPED, code, None, None
    if summary.error is not None:
        return jobs.FAILED, code, None, error_text(summary) or _exited(code)
    if code == 0:
        return jobs.SUCCEEDED, 0, None, None
    if summary.unstructured_tail:
        return jobs.FAILED, code, None, error_text(summary)
    return (
        jobs.INTERRUPTED,
        code,
        None,
        error_text(summary)
        or "the process ended without reporting an outcome"
        + (f" (exit code {code})" if code is not None else ""),
    )


def _exited(code: int | None) -> str:
    return f"mnp-story exited {code} without saying why"


def _finished_with(finish: dict, code: int | None) -> str | None:
    """Why a run that reported its outcome exited non-zero, from its
    `run.finish` alone, when no error line said so: an audit that found
    contradictions (exit 11) or stopped at its ceiling (exit 9) is the
    command's ordinary answer, not a crash "without saying why"."""
    verdict = finish.get("verdict")
    if not isinstance(verdict, str) or not verdict:
        return None
    if finish.get("command") == "audit":
        found = finish.get("contradictions")
        if verdict == "contradictions":
            count = (
                f"{found} contradiction(s)"
                if isinstance(found, int) and not isinstance(found, bool)
                else "contradictions"
            )
            return f"the audit found {count} against the continuity record"
        if verdict == "incomplete":
            return "the audit stopped at its --max-cost ceiling before every chapter was read"
    return f"mnp-story finished with the verdict {verdict} (exit code {code})"


# -- the workspace lock -------------------------------------------------------


class WorkspaceLock:
    """One server per workspace, held for the server's lifetime.

    Two servers on one job index would both re-adopt the same runs and both
    start queued ones past the concurrency limit. An OS lock rather than a pid
    file, because it is released when the process dies, however it dies.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            raise ConfigError(
                f"another mnp-web is already serving the workspace {self.path.parent} "
                "(it holds server.lock). Stop it, or pass a different --workspace."
            ) from exc
        self._fd = fd

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(self._fd, 0, os.SEEK_SET)
                msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            os.close(self._fd)
            self._fd = None


# -- the supervisor -----------------------------------------------------------


class Supervisor:
    def __init__(
        self,
        settings: WebSettings,
        *,
        program: Sequence[str] | None = None,
        cwd: Path | None = None,
        redactor: Redactor | None = None,
        poll_s: float = 0.5,
        stop_grace_s: float = 5.0,
    ) -> None:
        self.settings = settings
        self.workspace = settings.workspace
        self.index = JobIndex(self.workspace / "jobs.db")
        self._program = list(program) if program else None
        #: The server's own directory, so a child's `load_env` finds the same
        #: `.env` the server read.
        self.cwd = (cwd or Path.cwd()).resolve()
        self.redactor = redactor or Redactor.from_env()
        self.poll_s = poll_s
        self.stop_grace_s = stop_grace_s
        self._lock = threading.RLock()
        self.production_lock = threading.RLock()
        self.other_production_active = lambda: False
        self._monitors: dict[str, threading.Thread] = {}
        #: The children this server started, while it watches them: the one
        #: handle that reaches a process whose pid never reached the index.
        self._children: dict[str, subprocess.Popen] = {}
        #: Why a run this server ended itself failed, for its monitor to record.
        self._failures: dict[str, str] = {}
        self._closing = threading.Event()
        self._workspace_lock = WorkspaceLock(self.workspace / LOCK_FILE)
        #: Bundles held against runs while the Edit screen writes or validates
        #: them (`hold`), with why: `(normalised path, reason)`.
        self._held: list[tuple[Path, str]] = []
        self.started = False

    # -- lifecycle ------------------------------------------------------------

    def start(self) -> None:
        """Take the workspace, reconcile what the last server left, fill slots."""
        with self._lock:
            if self.started:
                return
            self._workspace_lock.acquire()
            self._closing.clear()
            self.started = True
        self._reconcile(startup=True)
        self._pump()

    def shutdown(self, *, timeout_s: float = 2.0) -> None:
        """Stop watching. Never stops a run (NFR21): the children keep going,
        keep writing their files, and the next server re-adopts them."""
        with self._lock:
            if not self.started:
                return
            self.started = False
            self._closing.set()
            monitors = list(self._monitors.values())
        for thread in monitors:
            thread.join(timeout_s)
        self._workspace_lock.release()

    def reconcile(self) -> None:
        """Re-check every running job: adopt it if its process is alive and
        unwatched, settle it if not. Safe at any time; never adopts twice."""
        self._reconcile(startup=False)

    def _reconcile(self, *, startup: bool) -> None:
        """Account for every job the last server left queued or running.

        Queued jobs are only settled at startup: on a live server a queued
        job is simply waiting for a slot.
        """
        for job in self.index.active():
            if job.status == jobs.QUEUED:
                if not startup:
                    continue
                # Never started, so nothing was spent. Not re-queued: the
                # confirmation was given to a server that is gone, perhaps
                # hours ago, and a restart may have been the operator's way of
                # cancelling. Starting paid work unattended is the decision
                # PRD 12.4 says software must not make; resuming offers it.
                self.index.finish(
                    job.run_id,
                    status=jobs.INTERRUPTED,
                    error="never started: the server stopped while this run was "
                    "queued, so nothing was spent. Start it again to run it.",
                    only_from=(jobs.QUEUED,),
                )
                continue
            with self._lock:
                if job.run_id in self._monitors:
                    continue
            proc = live_process(job.pid, job.pid_created)
            if proc is not None:
                log.info("re-adopting %s (pid %s)", job.run_id, job.pid)
                self._watch(job.run_id, process=proc)
            else:
                self._finalize(job.run_id, exit_code=None)

    # -- submitting -----------------------------------------------------------

    def submit(
        self,
        command: str,
        args: list[str],
        *,
        bundle: Path | None,
        request: dict,
        resumes_run_id: str | None = None,
        program: Sequence[str] | None = None,
    ) -> Job:
        """Record a job and return it at once. It starts when a slot is free.

        `program` is the argv prefix to run — mnp-produce's, for a production;
        mnp-story's by default."""
        if program is None:
            program = story_program(self._program)
            if program is None:
                raise ProgramMissing("mnp-story is not installed beside this server or on PATH")
        program = list(program)
        argv = [*program, *args]
        given = self.settings.child_env
        _, removed = child_env(extra=given)

        with self.production_lock, self._lock:
            if command in PRODUCE_COMMANDS and self.other_production_active():
                raise ProgramMissing(
                    "Instagram, Podcast or Kids Stories is busy. Wait for it to finish."
                )
            if bundle is not None:
                clash = self.conflict(bundle)
                if clash is not None:
                    raise Conflict(clash)
                why = self._held_on(bundle)
                if why is not None:
                    raise BundleHeld(bundle, why)
            run_id = self._unused_run_id()
            run_dir = self.workspace / "runs" / run_id
            run_dir.mkdir(parents=True, exist_ok=False)
            job = Job(
                run_id=run_id,
                command=command,
                argv=argv,
                cwd=str(self.cwd),
                bundle=str(bundle) if bundle else None,
                status=jobs.QUEUED,
                run_dir=str(run_dir),
                argv_path=str(run_dir / ARGV_FILE),
                events_path=str(run_dir / EVENTS_FILE),
                stdout_path=str(run_dir / STDOUT_FILE),
                created_at=utc_now(),
                resumes_run_id=resumes_run_id,
            )
            record = {
                "run_id": run_id,
                "created_at": job.created_at,
                "command": command,
                "cwd": job.cwd,
                "argv": argv,
                # From the redacted argv: a secret pasted into a premise is
                # quoted and `^`-escaped here, and no longer reads as itself
                # to whatever redacts the line later. `argv` above is exact.
                "command_line": command_line([self.redactor.redact(a) for a in argv]),
                # Names only: the values are the environment's, and a
                # removed name may be a secret's. `from_settings` names what
                # the server's own settings gave the child (the
                # protected-names list), never its value.
                "env": {
                    "set": dict(CHILD_ENV),
                    "unset": removed,
                    "from_settings": sorted(given),
                },
                # An empty pipe, not a terminal: nothing is ever asked (_launch).
                "stdin": "closed",
                "streams": {"stdout": STDOUT_FILE, "stderr": EVENTS_FILE},
                "request": request,
                "resumes_run_id": resumes_run_id,
            }
            (run_dir / ARGV_FILE).write_text(
                json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            self.index.create(job)
        self._pump()
        return self.index.get(run_id) or job

    def conflict(self, bundle: Path) -> Job | None:
        """An active job whose bundle is this one, inside it, or around it."""
        mine = _norm(bundle)
        for job in self.index.active():
            if job.bundle is None:
                continue
            theirs = _norm(Path(job.bundle))
            if mine == theirs or mine.is_relative_to(theirs) or theirs.is_relative_to(mine):
                return job
        return None

    @contextlib.contextmanager
    def hold(self, bundle: Path, why: str) -> Iterator[None]:
        """Keep runs off `bundle` while the caller writes it (PRD 4.5, 12.5).

        The Edit screen changes `script.json` and runs `validate`, which
        re-stamps the bundle. Neither may happen under a run writing the same
        story — refused here with `Conflict`, the check `submit` makes — and
        no run may be recorded on it while one is under way: `submit`
        refuses with `BundleHeld` until the holder lets go. Checked and
        taken under the lock `submit` takes, so there is no moment between
        the check and the write for a run to start in.
        """
        key = _norm(bundle)
        with self._lock:
            clash = self.conflict(bundle)
            if clash is not None:
                raise Conflict(clash)
            entry = (key, why)
            self._held.append(entry)
        try:
            yield
        finally:
            with self._lock:
                self._held.remove(entry)

    def _held_on(self, bundle: Path) -> str | None:
        """Why `bundle` (or one inside or around it) is held, or None."""
        mine = _norm(bundle)
        for theirs, why in self._held:
            if mine == theirs or mine.is_relative_to(theirs) or theirs.is_relative_to(mine):
                return why
        return None

    def _unused_run_id(self) -> str:
        while True:
            run_id = new_run_id()
            if (
                self.index.get(run_id) is None
                and not (self.workspace / "runs" / run_id).exists()
            ):
                return run_id

    def _pump(self) -> None:
        """Start queued jobs, oldest first, while slots are free."""
        with self._lock:
            if not self.started or self._closing.is_set():
                return
            free = self.settings.max_concurrent_runs - self.index.running_count()
            for job in self.index.active():
                if free <= 0:
                    break
                if job.status != jobs.QUEUED or not self.index.claim(job.run_id):
                    continue
                # A job that could not start is failed, not running: its slot
                # is still free, and nothing else would come to fill it.
                if self._spawn(job):
                    free -= 1

    def _spawn(self, job: Job) -> bool:
        """Start a claimed job. False if it could not start (recorded failed).

        The child is watched from the moment it exists, before anything is
        written about it, so its exit is always settled. Its pid must then
        reach the index: without it no stop can find the process, a restart
        cannot re-adopt it, and a stop or a restart would record it ended —
        freeing its bundle for a second writer — while it went on spending.
        So a pid that cannot be recorded (a full disk, a deleted or locked
        index) is not left to chance: the child is stopped at once, through
        the Popen handle that still reaches it, and the job settled failed.
        """
        env, _ = child_env(extra=self.settings.child_env)
        try:
            with (
                open(job.stdout_path, "ab") as out,
                open(job.events_path, "ab") as err,
            ):
                proc = _launch(job.argv, cwd=job.cwd, env=env, stdout=out, stderr=err)
        except OSError as exc:
            self.index.finish(
                job.run_id,
                status=jobs.FAILED,
                error=self.redactor.redact(launch_failure(job.argv[0], exc)),
            )
            return False
        created = _create_time(proc.pid)
        self._watch(job.run_id, popen=proc)
        try:
            self._record_process(job.run_id, proc.pid, created)
        except Exception as exc:
            log.exception("could not record the process of %s; stopping it", job.run_id)
            # Set before the kill, so the monitor that sees the exit says why.
            self._failures[job.run_id] = self.redactor.redact(
                "mnp-web could not record the process it started in its job index "
                f"({type(exc).__name__}: {exc}), so it stopped it at once rather than "
                "leave a run nothing could stop. Start it again once the index is "
                "writable."
            )
            kill_tree(proc.pid, created, grace_s=0.0)
            with contextlib.suppress(OSError):
                proc.kill()
        # Either way its slot is taken until the monitor has recorded the end.
        return True

    def _record_process(self, run_id: str, pid: int, created: float | None) -> None:
        """`set_process`, once more after a moment if it fails: the busy
        timeout already waits out an ordinary lock, so a second failure is
        not a transient one. Raises if the row is gone, too."""
        for attempt in (1, 2):
            try:
                if self.index.set_process(run_id, pid=pid, pid_created=created):
                    return
                raise LookupError(f"the index has no job {run_id}")
            except (sqlite3.Error, OSError):
                if attempt == 2:
                    raise
            time.sleep(0.2)

    # -- watching -------------------------------------------------------------

    def _watch(
        self,
        run_id: str,
        *,
        popen: subprocess.Popen | None = None,
        process: psutil.Process | None = None,
    ) -> None:
        with self._lock:
            if run_id in self._monitors:
                return
            thread = threading.Thread(
                target=self._monitor,
                args=(run_id, popen, process),
                name=f"mnp-web monitor {run_id}",
                daemon=True,
            )
            self._monitors[run_id] = thread
            if popen is not None:
                self._children[run_id] = popen
        thread.start()

    def _monitor(
        self, run_id: str, popen: subprocess.Popen | None, process: psutil.Process | None
    ) -> None:
        try:
            exit_code = self._wait(popen, process)
            if exit_code is _CLOSING:
                return
            self._settle(run_id, exit_code)
        except Exception:
            log.exception("monitor for %s failed", run_id)
        finally:
            with self._lock:
                self._monitors.pop(run_id, None)
                self._children.pop(run_id, None)
                self._failures.pop(run_id, None)
        self._pump()

    def _settle(self, run_id: str, exit_code: int | None) -> None:
        """Record how a run ended, retrying until it is recorded.

        Giving up would leave the job `running` for good: its slot counted
        by every later `_pump`, its stream never ending, and the queue behind
        it stuck until a restart. A full disk or a locked index is usually
        temporary. A server that closes meanwhile leaves it to the next
        one, which settles it from the event file.
        """
        delay = self.poll_s
        while True:
            try:
                self._finalize(run_id, exit_code=exit_code)
                return
            except Exception:
                log.exception("could not record how %s ended; retrying", run_id)
            if self._closing.wait(delay):
                return
            delay = min(delay * 2, _SETTLE_MAX_S)

    def _wait(self, popen: subprocess.Popen | None, process: psutil.Process | None):
        while not self._closing.is_set():
            if popen is not None:
                try:
                    return popen.wait(timeout=self.poll_s)
                except subprocess.TimeoutExpired:
                    continue
            assert process is not None
            try:
                # An exit code on Windows, where any process's is readable;
                # None on POSIX for a process this one did not start.
                return process.wait(timeout=self.poll_s)
            except psutil.TimeoutExpired:
                try:
                    if process.status() == psutil.STATUS_ZOMBIE:
                        return None
                except psutil.Error:
                    return None
                continue
            except psutil.Error:
                return None
        return _CLOSING

    def _finalize(self, run_id: str, *, exit_code: int | None) -> Job | None:
        job = self.index.get(run_id)
        if job is None or job.is_terminal:
            return job
        failure = self._failures.get(run_id)
        if failure is not None:
            # This server ended it (`_spawn`); what the stream says of a kill
            # is not why.
            self.index.finish(run_id, status=jobs.FAILED, exit_code=exit_code, error=failure)
            return self.index.get(run_id)
        summary = summarize(Path(job.events_path), self.redactor)
        status, code, verdict, error = classify(summary, exit_code, stopped=job.stop_requested)
        if status == jobs.INTERRUPTED and job.pid is None:
            # A server that stopped between starting it and recording it: the
            # process cannot be found, so nothing says it has ended.
            error = (
                "its process was never recorded (the server stopped as it started "
                "it), so whether it is still running cannot be told. If an mnp-story "
                f"is still writing {job.bundle or 'its bundle'}, end it before "
                "resuming or starting another run there."
            )
        self.index.finish(run_id, status=status, exit_code=code, verdict=verdict, error=error)
        return self.index.get(run_id)

    # -- stopping -------------------------------------------------------------

    def stop(self, run_id: str, *, wait_s: float = 10.0) -> Job | None:
        """Stop a run and everything it started. The checkpoint is what makes
        this safe (PRD 12.5): the next `--resume` picks up after the last
        finished chapter."""
        with self._lock:
            job = self.index.get(run_id)
            if job is None or job.is_terminal:
                return job
            if job.status == jobs.QUEUED:
                self.index.finish(run_id, status=jobs.STOPPED, only_from=(jobs.QUEUED,))
                return self.index.get(run_id)
            pid, created = job.pid, job.pid_created
            if pid is None:
                # Only this server's own handle can reach it now. With none,
                # "stopped" would free the bundle for a second writer while
                # the process, wherever it is, went on writing it.
                child = self._children.get(run_id)
                if child is None:
                    raise Unstoppable(job)
                pid, created = child.pid, _create_time(child.pid)
            self.index.request_stop(run_id)

        kill_tree(pid, created, grace_s=self.stop_grace_s)

        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            current = self.index.get(run_id)
            if current is None or current.is_terminal:
                return current
            with self._lock:
                watched = run_id in self._monitors
            if not watched and live_process(pid, created) is None:
                # No monitor will pump for a job it is not watching.
                finished = self._finalize(run_id, exit_code=None)
                self._pump()
                return finished
            time.sleep(min(self.poll_s, 0.05))
        return self.index.get(run_id)


_CLOSING = object()


def _norm(path: Path) -> Path:
    return Path(os.path.normcase(os.path.abspath(path)))


def read_invocation(job: Job) -> dict | None:
    """The job's `argv.json`, or None if it is gone."""
    try:
        return json.loads(Path(job.argv_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def shown_invocation(job: Job, redactor: Redactor) -> dict | None:
    """`argv.json` as a response or a page may show it: redacted, with the
    pasteable line rebuilt from the redacted argv.

    Not the stored line: one written before it was built from redacted
    arguments holds a pasted secret quoted and `^`-escaped, and the argv it
    was built from is the same invocation in a form every redaction reads.
    """
    record = read_invocation(job)
    if not isinstance(record, dict):
        return None
    shown = redactor.redact_obj(record)
    argv = shown.get("argv")
    if isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv):
        shown["command_line"] = command_line(argv)
    return shown


__all__ = [
    "ARGV_FILE",
    "EVENTS_FILE",
    "STDOUT_FILE",
    "BundleHeld",
    "Conflict",
    "ProgramMissing",
    "Supervisor",
    "Unstoppable",
    "WorkspaceLock",
    "classify",
    "command_line",
    "kill_tree",
    "launch_failure",
    "live_process",
    "process_start",
    "read_invocation",
    "shown_invocation",
]
