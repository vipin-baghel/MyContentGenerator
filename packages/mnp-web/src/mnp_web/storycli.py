"""The free mnp-story commands, run and read. PRD 12.3, 12.7.

Everything story-side the web module knows, it learns here: the command and
option list from `schema --json`, prices from `estimate --json`, the whole
pre-flight from `generate --dry-run --json`, reports from `validate --json`
and `show --json`. Each is a short subprocess whose stdout is one JSON
object — the CLI's contract, including on failure (`{"error", "detail",
"exit_code"}`). Nothing here computes what the CLI would; a calculation
reimplemented on this side of the boundary is the boundary violation PRD 12.3
warns about, only harder to see.

These run synchronously, not as jobs: they cost nothing and finish in about
a second, and a form waiting on its own estimate is a request, not a run.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from mnp_core.infra.redaction import Redactor

from mnp_web.programs import child_env, command_too_long, story_program

#: The `--json` payload versions this module understands. The CLI bumps its
#: version when a field changes meaning; reading a newer one as if it were
#: this one is how a form starts quoting the wrong number.
SUPPORTED_SCHEMA_VERSIONS = frozenset({2})

DEFAULT_TIMEOUT_S = 120.0


class StoryCLIError(Exception):
    """A free command could not answer. Carries what a response needs."""

    def __init__(
        self,
        error: str,
        detail: str,
        *,
        exit_code: int | None = None,
        status: int = 502,
        payload: dict | None = None,
    ) -> None:
        super().__init__(f"{error}: {detail}")
        self.error = error
        self.detail = detail
        self.exit_code = exit_code
        #: The HTTP status this should become.
        self.status = status
        self.payload = payload

    def as_dict(self) -> dict:
        out = dict(self.payload or {})
        out.update({"error": self.error, "detail": self.detail, "exit_code": self.exit_code})
        return out


@dataclass(frozen=True)
class CLIResult:
    payload: dict
    exit_code: int


def windows_flags() -> int:
    """No console window: the server may run without one, and a window per
    free command flashing on the operator's screen is not a UI."""
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


class StoryCLI:
    """Runs `mnp-story <command> ... --json` and reads its one object."""

    def __init__(
        self,
        program: Sequence[str] | None = None,
        *,
        cwd: Path | None = None,
        redactor: Redactor | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        env: dict[str, str] | None = None,
    ) -> None:
        self._program = list(program) if program else None
        self.cwd = cwd or Path.cwd()
        #: Given to every child over the inherited environment
        #: (`WebSettings.child_env`).
        self.env = dict(env or {})
        self.redactor = redactor or Redactor.from_env()
        self.timeout_s = timeout_s
        self._schema: dict | None = None
        self._lock = threading.Lock()
        self._answers: OrderedDict[tuple[str, ...], tuple[tuple, dict]] = OrderedDict()
        self._answers_lock = threading.Lock()

    @property
    def program(self) -> list[str]:
        found = story_program(self._program)
        if found is None:
            raise StoryCLIError(
                "ProgramMissing",
                "mnp-story is not installed beside this server or on PATH",
                status=503,
            )
        return found

    @property
    def installed(self) -> bool:
        """Whether `program` names something that can be started — without
        starting it, for a page that promises it starts nothing. The same
        resolution `run` uses, so an explicit program is the one checked."""
        found = story_program(self._program)
        if not found:
            return False
        head = found[0]
        return Path(head).is_file() or shutil.which(head) is not None

    def run(self, args: Sequence[str], *, timeout_s: float | None = None) -> CLIResult:
        """Run once. Returns the payload and exit code, whatever the verdict.

        A non-zero exit is not by itself a failure: `validate` exits 11 with
        a complete report. A payload carrying `error` is a failure, and so is
        stdout that is not one JSON object — that is the contract broken, and
        the caller gets the child's stderr rather than a blank.
        """
        argv = [*self.program, *args]
        env, _ = child_env(extra=self.env)
        try:
            proc = subprocess.run(
                argv,
                cwd=self.cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s or self.timeout_s,
                creationflags=windows_flags(),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise StoryCLIError(
                "Timeout",
                f"mnp-story {args[0] if args else ''} gave no answer in "
                f"{timeout_s or self.timeout_s:.0f}s",
                status=504,
            ) from exc
        except OSError as exc:
            if command_too_long(exc):
                # The request, not the installation: a premise pasted whole
                # past the command-line limit. Said as what it is, and 422,
                # so nobody reinstalls a program that is there.
                raise StoryCLIError(
                    "CommandTooLong",
                    f"the request is too long to pass to mnp-story on a command line "
                    f"({sum(len(a) + 1 for a in argv):,} characters; {exc}). Shorten the "
                    "premise or another long value.",
                    status=422,
                ) from exc
            raise StoryCLIError(
                "ProgramMissing", f"could not run {argv[0]!r}: {exc}", status=503
            ) from exc

        try:
            payload = json.loads(proc.stdout)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            tail = "\n".join((proc.stderr or proc.stdout or "").strip().splitlines()[-20:])
            raise StoryCLIError(
                "UnreadableOutput",
                self.redactor.redact(
                    f"mnp-story exited {proc.returncode} without a JSON answer"
                    + (f": {tail}" if tail else "")
                ),
                exit_code=proc.returncode,
                status=502,
            )

        payload = self.redactor.redact_obj(payload)
        if "error" in payload:
            raise StoryCLIError(
                str(payload.get("error")),
                str(payload.get("detail") or ""),
                exit_code=payload.get("exit_code", proc.returncode),
                # Another writer holds the story (`mnp_core.infra.lock`): a
                # conflict with whoever it is, not a bad request.
                status=409 if payload.get("error") == "StoryLocked" else 422,
                payload=payload,
            )
        version = payload.get("schema_version")
        if version not in SUPPORTED_SCHEMA_VERSIONS:
            raise StoryCLIError(
                "SchemaVersion",
                f"mnp-story answered with schema_version {version!r}; this mnp-web "
                f"reads {', '.join(map(str, sorted(SUPPORTED_SCHEMA_VERSIONS)))}. "
                "Upgrade whichever is older.",
                exit_code=proc.returncode,
                status=502,
            )
        return CLIResult(payload, proc.returncode)

    def schema(self) -> dict:
        """`schema --json`, fetched once per server.

        The CLI's definitions do not change under a running server; after an
        upgrade of mnp-story, restart mnp-web.
        """
        with self._lock:
            if self._schema is None:
                self._schema = self.run(["schema", "--json"], timeout_s=60).payload
            return self._schema

    def known_schema(self) -> dict | None:
        """The schema if this server has already fetched it, else None —
        without starting a process, for a page that promises it starts none."""
        with self._lock:
            return self._schema

    def cached(self, args: Sequence[str], *, watch: Sequence[Path]) -> dict:
        """`run(args).payload`, reused until one of the `watch` files changes.

        For the read-only views (`show`): a Story screen asks for the same
        blueprint on every visit, and a process per section per request is a
        second of latency for an answer that cannot have changed. The key is
        the argv and the size and mtime of each file the answer is read from,
        so an edit to `story_bible.json` is seen on the next request. Failures
        are not kept: a fixed file, or an mnp-story installed since, answers
        at once.
        """
        key = tuple(str(a) for a in args)
        stamp = tuple(_stat(p) for p in watch)
        with self._answers_lock:
            hit = self._answers.get(key)
            if hit is not None and hit[0] == stamp:
                self._answers.move_to_end(key)
                return hit[1]
        payload = self.run(args).payload
        with self._answers_lock:
            self._answers[key] = (stamp, payload)
            self._answers.move_to_end(key)
            while len(self._answers) > ANSWER_CACHE_SIZE:
                self._answers.popitem(last=False)
        return payload

    def recent(self, args: Sequence[str], *, max_age_s: float) -> dict:
        """`run(args).payload`, reused for `max_age_s` seconds.

        For an answer no file stamps: which backends mnp-story can use now
        (`providers`) moves when a key is set, a login made or an SDK
        installed, so it is asked again after a short while rather than kept
        for the server's life. Failures are not kept.
        """
        key = ("recent", *(str(a) for a in args))
        now = time.monotonic()
        with self._answers_lock:
            hit = self._answers.get(key)
            if hit is not None and now - hit[0][0] < max_age_s:
                return hit[1]
        payload = self.run(args).payload
        with self._answers_lock:
            self._answers[key] = ((now,), payload)
            self._answers.move_to_end(key)
            while len(self._answers) > ANSWER_CACHE_SIZE:
                self._answers.popitem(last=False)
        return payload


#: How many `show` answers a server keeps: four views of a few dozen stories.
ANSWER_CACHE_SIZE = 256


def _stat(path: Path) -> tuple[str, int | None, int | None]:
    try:
        found = path.stat()
    except OSError:
        return (str(path), None, None)
    return (str(path), found.st_mtime_ns, found.st_size)


__all__ = [
    "SUPPORTED_SCHEMA_VERSIONS",
    "CLIResult",
    "StoryCLI",
    "StoryCLIError",
    "windows_flags",
]
