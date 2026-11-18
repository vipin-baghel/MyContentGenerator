"""`.env` loading. PRD section 3.1.

Both halves of the pipeline read their credentials from the environment, and
the PRD's precedence chain puts a `.env` file between the real environment and
the package defaults. Without something loading it, `ANTHROPIC_API_KEY=...` in
a `.env` does nothing and the provider's own error message — which names `.env`
as the place to set it — sends the operator somewhere that has no effect.

Two rules, both about not surprising anyone:

* **A real environment variable always wins.** `.env` is a convenience for a
  workstation, not a way to silently override what a CI job or a shell export
  deliberately set.
* **A missing file is not an error.** Plenty of runs need no keys at all — the
  default `claude_cli` backend has none, and every offline command has none.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

ENV_FILENAME = ".env"

#: How far up from the working directory to look. Deep enough to find the
#: repository root from a package directory, shallow enough not to wander into
#: a parent project's secrets.
_MAX_PARENTS = 4


def find_env_file(start: Path | None = None) -> Path | None:
    """The nearest `.env` at or above `start`, or None."""
    here = (start or Path.cwd()).resolve()
    for directory in (here, *list(here.parents)[:_MAX_PARENTS]):
        candidate = directory / ENV_FILENAME
        if candidate.is_file():
            return candidate
    return None


def load_env(start: Path | None = None) -> dict[str, str]:
    """Read the nearest `.env` into `os.environ`. Returns what it set.

    Values already present in the environment are left alone, so the return
    value is the keys this call actually introduced — which is also what is
    safe to log, since it is only the names.
    """
    path = find_env_file(start)
    if path is None:
        return {}

    applied: dict[str, str] = {}
    for key, value in _parse(path).items():
        if key in os.environ:
            continue
        os.environ[key] = value
        applied[key] = value

    if applied:
        # Names only. A value here is a secret by definition.
        log.debug("loaded %s from %s", ", ".join(sorted(applied)), path)
    return applied


def _parse(path: Path) -> dict[str, str]:
    """Parse KEY=value lines.

    Deliberately small rather than delegating: the format is a handful of
    assignments, and the failure this has to avoid is silently skipping a line
    that looks fine to a human. Anything unparseable is warned about by line
    number instead of being dropped.
    """
    values: dict[str, str] = {}
    # `utf-8-sig`: a byte-order mark (Notepad writes one) would otherwise be
    # part of the first name, which then "is not a valid name" and is dropped.
    for number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ").lstrip()

        key, sep, value = line.partition("=")
        if not sep:
            log.warning("%s:%d: no '=' in %r; ignored", path, number, raw.strip())
            continue

        key = key.strip()
        if not key.isidentifier():
            log.warning("%s:%d: %r is not a valid name; ignored", path, number, key)
            continue

        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


#: Variables that couple a process to the Claude Code *session* that started
#: it. Inherited by a `claude` child, they tell it that it is nested inside
#: another session — which it refuses, or worse, joins. A story call started
#: from inside a Claude Code session must behave like one from a plain shell.
#:
#: A denylist, and deliberately so. The `CLAUDE_CODE_*` namespace is mostly
#: the operator's configuration — `CLAUDE_CODE_USE_BEDROCK`,
#: `CLAUDE_CODE_USE_VERTEX`, `CLAUDE_CODE_USE_GATEWAY`, proxies, client
#: certificates, the OAuth token, hundreds more in the installed build — and
#: an allowlist of fourteen of them stripped every other one, so an operator
#: who routes Claude Code through any of the rest had every call broken. What
#: is listed here is what a running session hands its children: what the
#: installed `claude` sets for a child process (`CLAUDECODE`,
#: `CLAUDE_CODE_SESSION_ID`, `CLAUDE_CODE_CHILD_SESSION`,
#: `CLAUDE_CODE_SESSION_ATTENDED`, `CLAUDE_PID`, `CLAUDE_EFFORT`), what an IDE
#: extension or Agent SDK host sets for the session it starts, and the
#: identities of a bridged, remote or hosted session.
CLAUDE_SESSION_VARS = frozenset(
    {
        "CLAUDECODE",
        "CLAUDE_PID",
        "CLAUDE_EFFORT",
        "CLAUDE_AGENT_SDK_VERSION",
        "CLAUDE_AGENT_SDK_CLIENT_APP",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_CODE_CHILD_SESSION",
        "CLAUDE_CODE_SESSION_ATTENDED",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_SSE_PORT",
        "CLAUDE_CODE_EXECPATH",
        "CLAUDE_CODE_EMIT_STARTUP_TIMING",
        "CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING",
        "CLAUDE_CODE_ENABLE_TASKS",
        "CLAUDE_CODE_QUESTION_PREVIEW_FORMAT",
        "CLAUDE_CODE_SDK_HAS_OAUTH_REFRESH",
        "CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH",
        "CLAUDE_CODE_SPAWN_TIMESTAMP_MS",
        "CLAUDE_CODE_TASK_LIST_ID",
        "CLAUDE_CODE_RESUME_FROM_SESSION",
        "CLAUDE_CODE_SESSION_KIND",
        "CLAUDE_CODE_SESSION_NAME",
        "CLAUDE_CODE_SESSION_ORIGIN",
        "CLAUDE_CODE_SESSION_LOG",
        "CLAUDE_CODE_SESSION_ACCESS_TOKEN",
        "CLAUDE_CODE_BRIDGE_SESSION_ID",
        "CLAUDE_CODE_HOST_SESSION_ID",
        "CLAUDE_CODE_CLOUD_SESSION_ID",
        "CLAUDE_CODE_REMOTE_SESSION_ID",
        "CLAUDE_CODE_REMOTE_SESSION_UUID",
        "CLAUDE_CODE_REMOTE_SESSION_ORIGIN",
    }
)

#: Prefixes whose every name is a session's: the channel an IDE extension
#: opens to the session it hosts (`CLAUDE_CODE_MESSAGING_SOCKET`, `_TOKEN`).
CLAUDE_SESSION_PREFIXES = ("CLAUDE_CODE_MESSAGING_",)


def is_claude_session_var(name: str) -> bool:
    """Whether `name` belongs to a Claude Code session rather than to the
    operator's configuration, and so must not reach a `claude` child.

    The one rule for both places that start one: `mcg-content`'s `claude_cli`
    backend and `mcg-web`'s children. Everything not listed is kept —
    `CLAUDE_BINARY` (where `claude` is), `CLAUDE_CODE_OAUTH_TOKEN` (the login
    itself), `CLAUDE_CODE_USE_BEDROCK` and every other routing or proxy
    setting. Case-insensitive, as Windows names are.
    """
    upper = name.upper()
    return upper in CLAUDE_SESSION_VARS or upper.startswith(CLAUDE_SESSION_PREFIXES)


__all__ = [
    "CLAUDE_SESSION_PREFIXES",
    "CLAUDE_SESSION_VARS",
    "ENV_FILENAME",
    "find_env_file",
    "is_claude_session_var",
    "load_env",
]
