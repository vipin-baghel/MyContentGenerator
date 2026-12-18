"""The free mnp-produce commands, run and read. PRD 12.3, 12.5 "Produce".

What the Settings and Produce screens know of production, they learn here:
which TTS and image providers can be used now (`providers --json`), whether a
config file loads (`config --json`), Kokoro's voices (`voices --json`), and a
production's whole pre-flight and price (`run --dry-run --json`). Each is a
short subprocess whose stdout is one JSON object, an error included
(`{"error", "detail", "exit_code"}`) — the contract mnp-story's commands
follow (`storycli.StoryCLI`). Nothing here computes what mnp-produce would.

mnp-produce not installed is a status (`installed`), never a crash: the
Produce screen is still served (NFR20).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from collections.abc import Sequence
from pathlib import Path

from mnp_core.infra.redaction import Redactor

from mnp_web.programs import child_env, produce_program
from mnp_web.storycli import windows_flags

#: The `--json` payload versions this module understands.
SUPPORTED_SCHEMA_VERSIONS = frozenset({1})
DEFAULT_TIMEOUT_S = 120.0


class ProduceCLIError(Exception):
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
        self.status = status
        self.payload = payload or {}


class ProduceCLI:
    """Runs `mnp-produce <command> ... --json` and reads its one object."""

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
        self.env = dict(env or {})
        self.redactor = redactor or Redactor.from_env()
        self.timeout_s = timeout_s
        self._recent: dict[tuple[str, ...], tuple[float, dict]] = {}
        self._lock = threading.Lock()

    @property
    def program(self) -> list[str]:
        found = produce_program(self._program)
        if found is None:
            raise ProduceCLIError(
                "ProgramMissing",
                "mnp-produce is not installed beside this server or on PATH",
                status=503,
            )
        return found

    @property
    def installed(self) -> bool:
        """Whether mnp-produce can be started — without starting it."""
        found = produce_program(self._program)
        if not found:
            return False
        head = found[0]
        return Path(head).is_file() or shutil.which(head) is not None

    def run(self, args: Sequence[str], *, timeout_s: float | None = None) -> tuple[dict, int]:
        """`(payload, exit code)`. A payload carrying `error` raises."""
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
            raise ProduceCLIError(
                "Timeout",
                f"mnp-produce {args[0] if args else ''} gave no answer in "
                f"{timeout_s or self.timeout_s:.0f}s",
                status=504,
            ) from exc
        except OSError as exc:
            raise ProduceCLIError(
                "ProgramMissing", f"could not run {argv[0]!r}: {exc}", status=503
            ) from exc
        try:
            payload = json.loads(proc.stdout)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            tail = "\n".join((proc.stderr or proc.stdout or "").strip().splitlines()[-20:])
            raise ProduceCLIError(
                "UnreadableOutput",
                self.redactor.redact(
                    f"mnp-produce exited {proc.returncode} without a JSON answer"
                    + (f": {tail}" if tail else "")
                ),
                exit_code=proc.returncode,
            )
        payload = self.redactor.redact_obj(payload)
        version = payload.get("schema_version")
        if version not in SUPPORTED_SCHEMA_VERSIONS:
            raise ProduceCLIError(
                "SchemaVersion",
                f"mnp-produce answered with schema_version {version!r}; this mnp-web reads "
                f"{', '.join(map(str, sorted(SUPPORTED_SCHEMA_VERSIONS)))}. Upgrade whichever "
                "is older.",
                exit_code=proc.returncode,
            )
        if "error" in payload:
            raise ProduceCLIError(
                str(payload.get("error")),
                str(payload.get("detail") or ""),
                exit_code=payload.get("exit_code", proc.returncode),
                status=422,
                payload=payload,
            )
        return payload, proc.returncode

    def recent(self, args: Sequence[str], *, max_age_s: float) -> dict:
        """`run(args)`'s payload, asked again only after `max_age_s`: a page
        view must not start a process every time it is drawn."""
        key = tuple(args)
        now = time.monotonic()
        with self._lock:
            hit = self._recent.get(key)
            if hit is not None and now - hit[0] < max_age_s:
                return hit[1]
        payload, _ = self.run(args)
        with self._lock:
            self._recent[key] = (now, payload)
        return payload

    def forget(self) -> None:
        with self._lock:
            self._recent.clear()


__all__ = ["ProduceCLI", "ProduceCLIError"]
