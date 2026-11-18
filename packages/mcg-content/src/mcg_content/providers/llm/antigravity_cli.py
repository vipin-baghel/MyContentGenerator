"""LLM backend that shells out to the Antigravity CLI (`agy`).

A second login-billed backend beside `claude_cli`: if `agy` is installed and
signed in, story generation runs on the Antigravity account's plan, with no
API key. Verified against agy 1.3.3, which reports tokens per call but no
cost.

What this backend does, and why, each found on the installed CLI:

1. **No built-in tool reaches the story call.** agy has no flag that turns
   its tools off, and its default agent carries some sixty — `run_command`,
   `write_to_file`, `search_web`, a browser — which `--sandbox` restricts
   but does not remove. So every call writes a tool-less custom agent into
   its own empty sandbox (`.agents/agents/mcgcontent.md`, `--agent mcgcontent`):
   `excludeDefaultComponents: true`, which drops the default tools and
   prompt sections, and `tools: [finish]`, the one tool agy delivers a
   `--json-schema` reply through. Without `finish` the reply came back as
   prose with a JSON fence in it, four turns long. With it the model sees
   `finish` and `manage_task` (which lists and stops the session's own
   background tasks, of which a story call starts none).

2. **The system prompt is the agent's body; the prompt goes on stdin.** agy
   has no `--append-system-prompt`, and `-p` takes the prompt as an
   argument — a chapter's prompt and record would run past the command line
   Windows allows. So the pass's system prompt is the custom agent's own
   (dropping agy's default one: ~16,900 input tokens a call fell to ~800),
   and the prompt is one `stream-json` message on stdin
   (`{"event": "user", "message": {...}}`). The schema is a file in the
   sandbox, which `--json-schema` reads.

3. **It must not run inside a project directory, and it runs as a plain
   shell would.** An empty temporary directory keeps agy from folding a
   workspace's rules or files into the prompt. `GEMINI_API_KEY` and
   `GOOGLE_API_KEY` are withheld (`WITHHELD`): with one inherited, agy runs
   on that key instead of the login. One run, one way to pay.

4. **It reports tokens, not dollars.** Each call's `Usage` carries its tokens
   and is marked `partial` with a cost of $0: of unknown cost, so
   `CostTracker` assumes the stage's measured price for it against
   `--max-cost` (`estimate.assumed_call_usd`) rather than booking it free.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from mcg_content.providers.llm.base import register
from mcg_core.infra.errors import (
    ConfigError,
    McgError,
    ProviderAuthError,
    ProviderBadResponse,
    ProviderError,
    ProviderRateLimit,
    ProviderServerError,
    ProviderTimeout,
)
from mcg_core.infra.files import write_bytes
from mcg_core.models.results import LLMResult, Usage

log = logging.getLogger(__name__)

#: What `agy --effort` accepts.
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

#: The model a run on this backend uses unless told otherwise (`--model`).
DEFAULT_MODEL = "gemini-3.8-flash-high"

#: The models `agy models` offered when this backend was built. A typo guard,
#: as `base.KNOWN_MODELS` is; agy decides what it accepts.
MODELS = (
    "gemini-3.8-flash-high",
    "gemini-3.8-flash-medium",
    "gemini-3.8-flash-low",
    "claude-sonnet-4-6",
    "claude-opus-4-6-thinking",
    "gpt-oss-120b-medium",
)

#: Credentials agy runs on instead of the operator's login when it finds them
#: in its environment.
WITHHELD = ("GEMINI_API_KEY", "GOOGLE_API_KEY")

#: The custom agent each call writes into its sandbox, and selects.
AGENT_NAME = "mcgcontent"
AGENT_FILE = Path(".agents") / "agents" / f"{AGENT_NAME}.md"
#: The schema's file inside a call's sandbox.
SCHEMA_FILE = "mcg-schema.json"

#: Extra seconds the process is given past `--print-timeout`, so agy's own
#: deadline — which ends the turn and still prints its result — comes first.
_KILL_GRACE_S = 30.0

#: Prefix of a call's sandbox in the temporary folder.
SANDBOX_PREFIX = "mcg-agy-"
#: How old a leftover sandbox must be before a later call removes it. Long
#: past any call's deadline, so a sandbox a parallel call is using is never
#: touched.
STALE_SANDBOX_S = 24 * 3600.0

#: agy's words for a missing or refused login. Matched case-insensitively.
_AUTH_MARKERS = (
    "not logged in",
    "not signed in",
    "please sign in",
    "please log in",
    "unauthenticated",
    "authentication",
    "permission_denied",
)
_AUTH_HINT = (
    "The antigravity_cli backend bills your Antigravity login, and that login is "
    "missing or was refused: run `agy` and sign in, then try again — or use "
    "--provider claude_cli."
)
_RATE_LIMIT_MARKERS = (
    "rate limit",
    "resource_exhausted",
    "quota",
    "too many requests",
    "overloaded",
)
_SERVER_MARKERS = ("unavailable", "internal", "deadline_exceeded", "server error")
_RATE_LIMIT_STATUS = re.compile(r"(?<![\w.])429(?!\.?\w)")
_SERVER_STATUS = re.compile(r"(?<![\w.])(?:500|502|503|504)(?!\.?\w)")
#: agy's structured error line on stderr (`AGY_ERROR: {...}`).
_AGY_ERROR = re.compile(r"^AGY_ERROR:\s*(\{.*\})\s*$", re.MULTILINE)
#: agy refusing its own command line or agent before any request was made:
#: a usage error, an unknown agent, a bad schema. Nothing was billed.
_NEVER_STARTED = re.compile(
    r"^error: (?:unknown |invalid |flag |stream input|agent |json schema|--)",
    re.IGNORECASE | re.MULTILINE,
)
#: agy's note when `--print-timeout` ended the turn early.
_PRINT_TIMEOUT_MARKERS = ("print-timeout", "print timeout", "time limit")

#: Whether the notice about an unused key has been logged in this process.
_credential_notice_given = False


def child_env(source: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment an `agy` child runs in: inherited, less `WITHHELD`."""
    source = os.environ if source is None else source
    return {name: value for name, value in source.items() if name.upper() not in WITHHELD}


def credentials_note() -> str:
    """What this backend does with the API keys agy would otherwise run on,
    in a sentence a screen can show (`providers --json`'s `credentials`)."""
    return (
        f"It does not use {' or '.join(WITHHELD)}, even when one is set in .env or "
        "the environment: mcg-content leaves them out of agy's environment, so a run "
        "on it bills the Antigravity login alone."
    )


def note_unused_credentials(source: Mapping[str, str] | None = None) -> None:
    """Say once per process that a key in the environment is not what pays.
    Logged, never printed (stdout is the `--json` payload); names only."""
    global _credential_notice_given
    source = os.environ if source is None else source
    given = {n.upper() for n, v in source.items() if v}
    present = [name for name in WITHHELD if name in given]
    if not present or _credential_notice_given:
        return
    _credential_notice_given = True
    log.warning(
        "%s %s set but the antigravity_cli backend does not use %s: it bills your "
        "Antigravity login.",
        " and ".join(present),
        "are" if len(present) > 1 else "is",
        "them" if len(present) > 1 else "it",
    )


def agent_document(system: str) -> str:
    """The custom agent a call runs as: no default tool or prompt section,
    only `finish`, and `system` as its whole system prompt.

    agy reads a Markdown agent's body as H1-delimited sections, so a line of
    `system` that starts a new H1 is demoted one level: the prompt stays one
    section, its words unchanged.
    """
    body = re.sub(r"(?m)^# ", "## ", system.strip())
    return (
        "---\n"
        f"name: {AGENT_NAME}\n"
        "description: One mcg-content pass. Answers only through the structured output.\n"
        "mainAgent: true\n"
        "subagent: false\n"
        "hidden: true\n"
        "excludeDefaultComponents: true\n"
        "inheritMcp: false\n"
        "tools: [finish]\n"
        "---\n"
        f"# {AGENT_NAME}\n"
        f"{body}\n"
    )


def sweep_sandboxes(now: float | None = None) -> None:
    """Remove call sandboxes left in the temporary folder more than
    `STALE_SANDBOX_S` ago — what a lingering agy process kept from being
    removed when its call ended. Best effort: one still held stays."""
    now = time.time() if now is None else now
    try:
        found = list(Path(tempfile.gettempdir()).glob(f"{SANDBOX_PREFIX}*"))
    except OSError:
        return
    for folder in found:
        try:
            if folder.is_symlink() or not folder.is_dir():
                continue
            if now - folder.stat().st_mtime < STALE_SANDBOX_S:
                continue
        except OSError:
            continue
        shutil.rmtree(folder, ignore_errors=True)


def stdin_message(user: str) -> str:
    """The one `stream-json` input line carrying the prompt."""
    message = {"event": "user", "message": {"role": "user", "content": user}}
    return json.dumps(message, ensure_ascii=False) + "\n"


def _events(stdout: str) -> list[dict]:
    """The `stream-json` events agy printed, in order; other lines skipped."""
    found = []
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            found.append(event)
    return found


@dataclass
class AntigravityCLIProvider:
    """Structured-output calls via `agy --input-format stream-json --json-schema`."""

    name: str = "antigravity_cli"
    binary: str | None = None
    timeout_s: float = 300.0
    #: `--effort`. None leaves agy's own: a Gemini model id here carries its
    #: thinking level in its name (`gemini-3.8-flash-high`), so nothing is
    #: pinned by default.
    effort: str | None = None

    def __post_init__(self) -> None:
        if self.effort and self.effort not in EFFORT_LEVELS:
            raise ConfigError(
                f"effort must be one of {', '.join(EFFORT_LEVELS)}, not {self.effort!r}"
            )
        self._binary = self._resolve_binary()
        note_unused_credentials()

    def _resolve_binary(self) -> str:
        candidate = self.binary or os.environ.get("ANTIGRAVITY_BINARY") or "agy"
        resolved = shutil.which(candidate)
        if not resolved:
            raise ConfigError(
                f"agy (the Antigravity CLI) not found (looked for {candidate!r} on PATH). "
                "Install it and sign in, or point ANTIGRAVITY_BINARY at it. Or use the "
                "default --provider claude_cli."
            )
        return resolved

    def complete_json(
        self,
        *,
        system: str,
        user: str,
        schema: dict,
        model: str,
        max_output_tokens: int | None = None,
        temperature: float | None = None,
        cache_prefix: str | None = None,
    ) -> LLMResult:
        # agy exposes no output cap or sampling temperature; accepted for the
        # protocol and not pretended to.
        del max_output_tokens, temperature, cache_prefix
        argv = [
            self._binary,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--json-schema",
            SCHEMA_FILE,
            "--agent",
            AGENT_NAME,
            "--model",
            model,
            "--sandbox",
            "--disable-slash-commands",
            "--print-timeout",
            f"{max(1, int(self.timeout_s))}s",
        ]
        if self.effort:
            argv += ["--effort", self.effort]
        # The prompt is the stdin message; `-p` takes a value, so an empty one.
        argv += ["-p", ""]
        stdout, stderr, code = self._run(argv, system=system, user=user, schema=schema)
        return self._parse(stdout, stderr, code, model=model)

    # -- subprocess -------------------------------------------------------

    def _run(
        self, argv: list[str], *, system: str, user: str, schema: dict
    ) -> tuple[str, str, int]:
        sweep_sandboxes()
        # agy (1.4.3) starts a background updater that outlives the call and
        # inherits its working directory, and Windows will not remove a
        # folder that is some process's working directory. So the sandbox is
        # removed as far as it can be, never at the cost of the reply: what
        # is left — an empty folder — a later call's sweep removes.
        with tempfile.TemporaryDirectory(
            prefix=SANDBOX_PREFIX, ignore_cleanup_errors=True
        ) as sandbox:
            root = Path(sandbox)
            # Bytes, so each file reaches agy exactly as built.
            (root / AGENT_FILE).parent.mkdir(parents=True)
            write_bytes(root / AGENT_FILE, agent_document(system).encode("utf-8"))
            write_bytes(
                root / SCHEMA_FILE,
                json.dumps(schema, separators=(",", ":")).encode("utf-8"),
            )
            note_unused_credentials()
            try:
                proc = subprocess.run(
                    argv,
                    input=stdin_message(user),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_s + _KILL_GRACE_S,
                    cwd=sandbox,
                    env=child_env(),
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise ProviderTimeout(f"agy exceeded {self.timeout_s:.0f}s") from exc
            except OSError as exc:
                raise ConfigError(f"could not execute {argv[0]!r}: {exc}") from exc
        return proc.stdout or "", (proc.stderr or "").strip(), proc.returncode

    # -- response ---------------------------------------------------------

    def _parse(self, stdout: str, stderr: str, code: int, *, model: str) -> LLMResult:
        events = _events(stdout)
        init = next((e.get("init") for e in events if e.get("event") == "init"), None) or {}
        result = next(
            (e.get("result") for e in reversed(events) if e.get("event") == "result"), None
        )
        used_model = str(init.get("model") or model)

        if not isinstance(result, dict):
            text = stderr or stdout.strip() or f"agy exited {code} with no output"
            raise self._classify(
                f"agy exited {code}: {text[:800]}",
                stderr=stderr,
                model=used_model,
                never_started=bool(_NEVER_STARTED.search(stderr)),
            )

        usage = self._usage(result, used_model)
        if result.get("status") != "SUCCESS":
            detail = str(result.get("error") or result.get("status") or "unknown error")
            exc = self._classify(
                f"agy reported failure: {detail[:800]}",
                stderr=stderr,
                model=used_model,
                never_started=bool(_NEVER_STARTED.search(stderr)) or not self._billed(result),
            )
            if isinstance(exc, ProviderError) and exc.usage is None and self._billed(result):
                exc.usage = usage
            raise exc

        data = result.get("structured_output")
        if data is None:
            # agy returns the reply in `structured_output` when `finish` was
            # called. Without it the turn ended some other way — its own
            # `--print-timeout`, or a reply that never submitted — and the
            # text is never scraped for JSON.
            lowered = stderr.lower()
            if any(m in lowered for m in _PRINT_TIMEOUT_MARKERS):
                raise ProviderTimeout(
                    f"agy's turn reached its {self.timeout_s:.0f}s limit before it "
                    "returned the structured output",
                    usage=usage,
                )
            raise ProviderBadResponse(
                "agy returned no structured_output (the reply was never submitted "
                f"through the schema): {str(result.get('response') or '')[:300]}",
                usage=usage,
            )
        if not isinstance(data, dict):
            raise ProviderBadResponse(
                f"expected a JSON object, got {type(data).__name__}", usage=usage
            )
        log.debug(
            "antigravity_cli ok: conversation=%s model=%s in=%s out=%s",
            result.get("conversation_id"),
            used_model,
            usage.input_tokens,
            usage.output_tokens,
        )
        return LLMResult(data=data, usage=usage, raw_text=str(result.get("response") or ""))

    @staticmethod
    def _billed(result: dict) -> bool:
        """Whether a result says any tokens were spent."""
        raw = result.get("usage") or {}
        return bool(
            raw.get("total_tokens") or raw.get("input_tokens") or raw.get("output_tokens")
        )

    @staticmethod
    def _usage(result: dict, model: str) -> Usage:
        """The call's tokens, at an unknown cost: agy reports no dollars."""
        raw = result.get("usage") or {}
        return Usage(
            input_tokens=int(raw.get("input_tokens") or 0),
            # Thinking is generated output; counted with it.
            output_tokens=int(raw.get("output_tokens") or 0)
            + int(raw.get("thinking_tokens") or 0),
            cached_input_tokens=int(raw.get("cache_read_tokens") or 0),
            cost_usd=0.0,
            latency_ms=int(float(result.get("duration_seconds") or 0) * 1000),
            model=model,
            partial=True,
        )

    @staticmethod
    def _agy_error(stderr: str) -> dict:
        """agy's structured `AGY_ERROR: {...}` line, if it printed one."""
        match = _AGY_ERROR.search(stderr or "")
        if not match:
            return {}
        try:
            parsed = json.loads(match.group(1))
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    @classmethod
    def _classify(
        cls, message: str, *, stderr: str, model: str, never_started: bool = False
    ) -> McgError:
        """Map an agy failure onto the retry policy.

        agy's `AGY_ERROR` line decides first (its HTTP or gRPC status and its
        own `retryable`), then the text — kept narrow, since treating a
        permanent failure as retryable turns one clear error into five slow
        ones. A failure agy raised before any request (`never_started`), and
        a refused login, is a known $0; anything else stays of unknown cost.
        """
        info = cls._agy_error(stderr)
        text = f"{message} {stderr[:300]}".lower()
        status = info.get("http_status") or info.get("code") or info.get("status_code")
        canonical = str(info.get("status") or info.get("canonical_status") or "").lower()
        exc: ProviderError
        if (
            status in (401, 403)
            or canonical in ("unauthenticated", "permission_denied")
            or (not info and any(m in text for m in _AUTH_MARKERS))
        ):
            exc = ProviderAuthError(f"{message} {_AUTH_HINT}")
        elif (
            status == 429
            or canonical == "resource_exhausted"
            or any(m in text for m in _RATE_LIMIT_MARKERS)
            or _RATE_LIMIT_STATUS.search(text)
        ):
            exc = ProviderRateLimit(message)
        elif (
            (isinstance(status, int) and 500 <= status < 600)
            or info.get("retryable") is True
            or any(m in text for m in _SERVER_MARKERS)
            or _SERVER_STATUS.search(text)
        ):
            exc = ProviderServerError(message)
        elif "not found" in text and "model" in text:
            return ConfigError(
                f"agy does not offer model {model!r}: run `agy models` for the list, "
                f"or choose another with --model. {message}"
            )
        else:
            exc = ProviderError(message)
        if never_started or isinstance(exc, ProviderAuthError):
            exc.usage = Usage(model=model)
        return exc


@register("antigravity_cli")
def _factory(**kwargs: object) -> AntigravityCLIProvider:
    return AntigravityCLIProvider(**kwargs)  # type: ignore[arg-type]
