"""Where the two programs are, and whether they can run. PRD 12.3, NFR20.

The web module invokes `mnp-story` and `mnp-produce`; it never imports them.
Either may be absent — NFR20 requires the library to be served with a half
uninstalled — so a missing program is a status to report, not an error.
"""

from __future__ import annotations

import errno
import os
import shutil
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from mnp_core.infra.env import is_claude_session_var

#: The programs this module drives. Produce is listed so its absence is
#: reported plainly rather than discovered on a screen that does not exist.
PROGRAMS = ("mnp-story", "mnp-produce")


def find_program(name: str) -> Path | None:
    """The console script beside this interpreter first, then PATH.

    A server started as `.venv/Scripts/mnp-web` does not have the venv's
    scripts directory on PATH, and the sibling is the one installed with it.

    On Windows only an `.exe`. PATH lookup would also accept a `mnp-story.cmd`
    or `.bat` wrapper, and Windows runs those through cmd.exe, which reads the
    argv this module builds — quoted for the C runtime, not for a shell — as
    a command line: a premise holding `" & ... "` would run as a command
    before mnp-story started.
    """
    scripts = Path(sys.executable).parent
    if os.name == "nt":
        candidate = scripts / f"{name}.exe"
        if candidate.is_file():
            return candidate
        found = shutil.which(f"{name}.exe")
        return Path(found) if found and found.lower().endswith(".exe") else None
    candidate = scripts / name
    if candidate.is_file():
        return candidate
    found = shutil.which(name)
    return Path(found) if found else None


def story_program(program: Sequence[str] | None = None) -> list[str] | None:
    """The argv prefix that runs mnp-story: as given, else the installed one.

    A prefix rather than a path so a test can run a stub as
    `[sys.executable, "stub.py"]`. None when mnp-story is not installed,
    which NFR20 makes a status, not a crash.
    """
    if program:
        return [str(p) for p in program]
    found = find_program("mnp-story")
    return [str(found)] if found else None


#: mnp-produce's one-time installs this server may run as jobs, at the
#: Settings screen's buttons — the command named by `providers --json`'s
#: `install`, and only if it is one of these.
INSTALL_COMMANDS = frozenset({"kokoro-download", "comfyui-install"})
#: Every job command that is mnp-produce's, not mnp-story's.
PRODUCE_COMMANDS = frozenset({"produce"}) | INSTALL_COMMANDS


def produce_program(program: Sequence[str] | None = None) -> list[str] | None:
    """The argv prefix that runs mnp-produce: as given, else the installed one,
    else None (NFR20: a status, not a crash)."""
    if program:
        return [str(p) for p in program]
    found = find_program("mnp-produce")
    return [str(found)] if found else None


#: Always set in a child. UTF-8 because story text is full of dashes and
#: curly quotes and a Windows child defaults to cp1252; unbuffered so the run
#: files fill as the run goes rather than when a buffer does; no colour
#: because the streams are files, and ANSI in a file is noise to a person and
#: fatal to a parser.
CHILD_ENV = {
    "PYTHONIOENCODING": "utf-8",
    "PYTHONUTF8": "1",
    "PYTHONUNBUFFERED": "1",
    "NO_COLOR": "1",
}

#: Dropped from a child besides the Claude Code session variables
#: (`mnp_core.infra.env.is_claude_session_var`, the rule `mnp-story`'s own
#: `claude` children follow too): `FORCE_COLOR` would override `NO_COLOR`.
_DROPPED_VARS = frozenset({"FORCE_COLOR"})


def _is_dropped(name: str) -> bool:
    return name.upper() in _DROPPED_VARS or is_claude_session_var(name)


#: CreateProcess's "The filename or extension is too long": a command line
#: over 32,767 characters. Python raises it as FileNotFoundError, which is why
#: it has to be told apart from a missing program by its code.
_WINDOWS_COMMAND_TOO_LONG = 206


def command_too_long(exc: OSError) -> bool:
    """Whether starting a child failed because its command line was too long,
    rather than because the program is not there."""
    return (
        getattr(exc, "winerror", None) == _WINDOWS_COMMAND_TOO_LONG or exc.errno == errno.E2BIG
    )


def child_env(
    base: Mapping[str, str] | None = None, *, extra: Mapping[str, str] | None = None
) -> tuple[dict[str, str], list[str]]:
    """The environment a child runs in, and the names removed from it.

    Inherited, so the child finds the same keys and `claude` the server
    does — and it runs from the server's directory, so its own `load_env`
    finds the same `.env`. `CLAUDE_BINARY` is kept: it is where `claude` is,
    not which session it belongs to. The removed names, never their values,
    go into `argv.json` so a shell reproduction can match. `extra` is what
    the server's own settings give every child (`WebSettings.child_env`:
    the protected-names list), over anything inherited.
    """
    source = dict(os.environ if base is None else base)
    removed = sorted(name for name in source if _is_dropped(name))
    env = {k: v for k, v in source.items() if k not in removed}
    env.update(CHILD_ENV)
    env.update(extra or {})
    return env, removed


#: How a backend's status is shown: usable, missing something, refused by
#: mnp-story whatever is configured, or nobody to say whether mnp-story can
#: use it.
OK, MISSING, DISABLED, UNKNOWN = "ok", "missing", "disabled", "unknown"

#: The backends listed when mnp-story cannot be asked at all, so the panel
#: still names them — each as not known, never as usable or missing.
FALLBACK_PROVIDERS = ("claude_cli", "antigravity_cli", "anthropic", "codex_cli")

#: What a backend does with the Claude API credentials an operator may have
#: in `.env` or the environment — mnp-story's own sentence when its
#: `providers --json` entry carries one (`credentials`), and this only as
#: the fallback for an entry it answered without it (an mnp-story from
#: before the field). Nothing is said of credentials when mnp-story did not
#: answer at all: then nobody here knows which mnp-story would run. The
#: `claude_cli` backend starts `claude` with both left out of its
#: environment (`mnp_story.providers.llm.claude_cli.API_CREDENTIALS`), so a
#: key there bills nothing on it — said plainly, because a key in `.env`
#: reads like the account a run will bill.
CREDENTIALS_NOTES = {
    "claude_cli": (
        "It does not use ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or ANTHROPIC_BASE_URL, "
        "even when one is set in .env or the environment: mnp-story leaves them out of "
        "the claude CLI's environment, so a run on it bills the Claude Code login alone. "
        "They are used only by a run on the anthropic backend."
    ),
}


@dataclass(frozen=True)
class ProviderStatus:
    """Whether a backend is usable — never what it is configured with."""

    name: str
    #: Whether mnp-story says it can build it now (`providers --json`'s `ready`).
    configured: bool
    detail: str
    #: `OK`, `MISSING`, `DISABLED` or `UNKNOWN`: what the Library colours.
    state: str = UNKNOWN
    #: What the New story form calls it, and what a run on it bills — both
    #: mnp-story's words (`providers --json`), empty when it was not asked.
    label: str = ""
    bills: str = ""
    #: mnp-story's default backend.
    default: bool = False
    #: How a run on it is paid — `login` (the plan a CLI is signed in with) or
    #: `per_token` (API credentials) — as `providers --json` says; empty when
    #: it was not asked. The backend choice shows login-billed ones up front.
    billing: str = ""
    #: What it does with Claude API credentials in `.env` or the
    #: environment, when that is worth saying (`CREDENTIALS_NOTES`).
    credentials: str = ""

    @property
    def usable(self) -> bool:
        return self.state == OK

    @property
    def offered(self) -> bool:
        """Whether a run may name it: anything mnp-story does not refuse."""
        return self.state != DISABLED


def _credentials(name: str, entry: Mapping[str, object]) -> str:
    """What `name` does with Claude API credentials, in mnp-story's words
    (`providers --json`'s `credentials`); the fixed note only for an entry it
    answered without one; nothing for a backend it did not answer about."""
    if not entry:
        return ""
    said = entry.get("credentials")
    if isinstance(said, str) and said.strip():
        return said.strip()
    return CREDENTIALS_NOTES.get(name, "")


def provider_status(
    schema: dict | None = None,
    answer: Mapping[str, dict] | None = None,
    *,
    unavailable: str | None = None,
) -> list[ProviderStatus]:
    """PRD 12.6: report whether a provider can be used, never with what.

    Every fact is mnp-story's (PRD 12.3): `schema --json` says whether it
    will use a backend at all (`enabled`, and the reason when not), and
    `providers --json` — `answer`, its entries by name — whether it can
    build each one now, by the very construction a run makes: the claude
    binary found, the Anthropic SDK installed and its credentials resolved,
    however they are given. A disabled backend is shown disabled whatever is
    configured for it. With no answer, `unavailable` says why and nothing is
    claimed: the backend is neither green nor a warning.
    """
    published = {
        str(p.get("name")): p
        for p in ((schema or {}).get("providers") or [])
        if isinstance(p, dict) and p.get("name")
    }
    answered = {str(k): v for k, v in (answer or {}).items() if isinstance(v, dict)}
    names = list(answered) or list(published) or list(FALLBACK_PROVIDERS)
    names += [n for n in published if n not in names]
    why_unknown = unavailable or "mnp-story has not said whether it can use it"
    out = []
    for name in names:
        entry = answered.get(name, {})
        facts = dict(
            label=str(entry.get("label") or ""),
            bills=str(entry.get("bills") or ""),
            default=entry.get("default") is True,
            billing=str(entry.get("billing") or ""),
            credentials=_credentials(name, entry),
        )
        schema_entry = published.get(name)
        refused = (schema_entry is not None and not schema_entry.get("enabled", True)) or (
            entry.get("enabled") is False
        )
        if refused:
            reason = str(
                (schema_entry or {}).get("reason")
                or str(entry.get("detail") or "").removeprefix("disabled: ")
                or "mnp-story refuses it"
            )
            out.append(ProviderStatus(name, False, f"disabled: {reason}", DISABLED, **facts))
        elif not entry:
            out.append(ProviderStatus(name, False, why_unknown, UNKNOWN, **facts))
        else:
            ready = entry.get("ready") is True
            detail = str(entry.get("detail") or ("ready" if ready else "not ready"))
            out.append(ProviderStatus(name, ready, detail, OK if ready else MISSING, **facts))
    return out
