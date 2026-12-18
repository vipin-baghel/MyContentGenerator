"""LLM backend that shells out to the Claude Code CLI.

The default backend, because it needs no API key: if `claude` is installed and
authenticated, story generation works with an empty `.env`.

Three things about this backend are worth knowing before relying on it.

1. **It carries Claude Code's own system prompt, ~24,700 tokens per call.**
   Measured on this machine::

       fresh session   cache_write=24,784  cache_read=0       $0.0356 (haiku)
       --resume        cache_write=223     cache_read=24,784  $0.0033 (haiku)

   A fresh `claude -p` pays full cache *creation* every time. At Sonnet rates
   that is ~$0.09 of pure overhead per call, and across the ~55 calls a
   three-hour story needs it approaches the entire Stage 1 budget (NFR14).

   `reuse_session` turns on `--resume` chaining and reclaims roughly 11x of
   that, but it is **off by default** because resuming also accumulates the
   conversation: chaining fifteen chapter calls would carry every previous
   chapter's full output forward, which is both expensive and architecturally
   wrong — the continuity ledger is deliberately the memory, not the raw
   transcript. Use it for short chains of small calls; use the `anthropic`
   backend for volume, where the overhead disappears entirely.

2. **`--append-system-prompt-file` appends, it does not replace.** Our
   instructions sit on top of Claude Code's, rather than instead of them. They
   go in a file, not on the command line: an npm install's `claude.cmd` runs
   through cmd.exe, whose command line stops at 8,191 characters, and the
   bible's system prompt alone came to ~9,900.

3. **It must not run inside a project directory.** The CLI would pick up
   `CLAUDE.md` and project settings as context, polluting the story prompt with
   this repository's engineering conventions. Every call therefore runs from an
   empty temporary directory, with no MCP server (`--strict-mcp-config`) and
   no built-in tool (`--tools ""`). `--allowed-tools` is not that: it is a
   permission allow-list, and with it alone the model tried 246 tool calls
   across 528 story calls — `wc -w` on its own drafts, mostly. The structured
   output `--json-schema` asks for is the CLI's own, not a built-in tool.

4. **It runs as a plain shell would, billed to the Claude Code login.** Calls
   are not saved as sessions (`--no-session-persistence`, unless sessions are
   chained), Claude Code's own session variables are dropped
   (`mnp_core.infra.env.is_claude_session_var`, the rule `mnp-web` follows),
   and so are `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and
   `ANTHROPIC_BASE_URL` (`WITHHELD`): inherited, the CLI bills that key
   instead of the login, or sends the login's own credentials to a gateway
   set up for the `anthropic` backend. One run, one way to pay — the key and
   its endpoint are the `anthropic` backend's.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from mnp_core.infra.env import is_claude_session_var
from mnp_core.infra.errors import (
    ConfigError,
    MnpError,
    ProviderAuthError,
    ProviderBadResponse,
    ProviderError,
    ProviderRateLimit,
    ProviderServerError,
    ProviderTimeout,
)
from mnp_core.infra.files import write_bytes
from mnp_core.models.results import LLMResult, Usage

from mnp_story.providers.llm.base import register

log = logging.getLogger(__name__)

#: What `claude --effort` accepts.
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

#: Substrings that identify a retryable condition in the CLI's error text.
#: Matched case-insensitively. Deliberately narrow: misclassifying a permanent
#: failure as retryable turns one clear error into five slow ones.
_RATE_LIMIT_MARKERS = ("rate limit", "rate_limit", "overloaded", "too many requests")
_SERVER_MARKERS = ("internal server error", "upstream", "api_error")
#: Status codes in free text, matched only as whole numbers. As bare
#: substrings they matched inside anything numeric in an error envelope:
#: "204291 tokens" read as a 429 and a version "2.1.500" as a 500, so a
#: permanent "prompt is too long" was retried on every attempt as a rate limit.
_RATE_LIMIT_STATUS = re.compile(r"(?<![\w.])429(?!\.?\w)")
_SERVER_STATUS = re.compile(r"(?<![\w.])(?:500|502|503|504|529)(?!\.?\w)")

#: The server's `error.details.error_code` for a CLI too old for the model,
#: copied into the result envelope as `api_error_code`.
_VERSION_TOO_OLD_CODE = "claude_code_version_too_old"
#: The CLI's own wording for the same condition, for builds that do not copy
#: the code across. Both are upgrade instructions, so no retry can help.
_VERSION_TOO_OLD_MARKERS = ("or newer is required", "claude update")
#: Printed on stderr when the CLI does not know the model id it was given.
_UNRECOGNIZED_MODEL_TAG = "[claude-code:unrecognized_model]"

#: The CLI's own wording for a missing or refused login, as the installed
#: build carries it ("Not logged in · Please run /login", "Invalid API key",
#: "Failed to authenticate."). Matched case-insensitively, only where the
#: envelope gives no status — a status always decides.
_AUTH_MARKERS = (
    "not logged in",
    "please run /login",
    "invalid api key",
    "failed to authenticate",
)
#: What an authentication failure tells the operator to do. "/login" alone
#: means nothing to someone who never ran `claude` in a terminal.
_AUTH_HINT = (
    "The claude_cli backend bills your Claude Code login, and that login is "
    "missing or was refused: run `claude` and log in (/login), then try "
    "again — or use --provider anthropic to bill an API key."
)

#: Credentials the Claude Code CLI bills in preference to the operator's
#: login when it finds them in its environment. `load_env` puts a `.env`'s key
#: there for the `anthropic` backend; this backend must not spend it.
API_CREDENTIALS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
#: Everything of the `anthropic` backend's this one leaves out of a `claude`
#: child's environment: its credentials, and its endpoint. A gateway set in
#: `ANTHROPIC_BASE_URL` for the API key would otherwise receive the Claude
#: Code login's own credentials — the one-billing-path rule broken the other
#: way round.
WITHHELD = (*API_CREDENTIALS, "ANTHROPIC_BASE_URL")

#: The system prompt's file inside a call's sandbox. Never `CLAUDE.md`, which
#: the CLI would also read as project memory.
SYSTEM_PROMPT_FILE = "mnp-system-prompt.txt"

#: cmd.exe's command-line limit, which binds a `claude.cmd` / `.bat` (an npm
#: install's shim): Windows runs one through cmd.exe. A native `claude.exe`
#: has CreateProcess's 32,767.
CMD_LINE_LIMIT = 8191
#: Characters cmd.exe acts on in a command line. `subprocess` quotes argv for
#: the C runtime (`\"`), which cmd.exe does not understand, so every JSON
#: quote in the schema toggles its quoting and any of these after one would
#: be read as an operator rather than passed on.
_CMD_METACHARACTERS = frozenset("%^&|<>!\r\n")
#: Whether this is Windows, where a `.cmd` / `.bat` runs through cmd.exe.
_ON_WINDOWS = os.name == "nt"

#: Whether the notice about an unused key has been logged in this process.
_credential_notice_given = False

#: Failures the CLI reports before any request reached the model, so nothing
#: was billed. Matched case-insensitively. A plan's usage or spend limit
#: refuses the request outright; a login that is missing or refused sends
#: none (`_AUTH_MARKERS`, and every `ProviderAuthError`).
_UNBILLED_MARKERS = (
    "usage limit",
    "hit your limit",
    "spend limit reached",
)
#: The CLI's argument parser refusing its command line (Commander's wording,
#: as the installed build carries it), and cmd.exe failing to start an npm
#: shim's interpreter: the process ended before it made a request. Matched at
#: the start of the output only, and only when the CLI printed no envelope.
_NEVER_STARTED = re.compile(
    r"^(?:error: (?:unknown option|unknown command|too many arguments"
    r"|missing required argument|required option|option ')"
    r"|'[^']*' is not recognized as an internal or external command)"
)


def child_env(source: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment a `claude` child runs in: inherited, less what would
    tie it to another session or bill another account.

    `CLAUDE_BINARY`, `CLAUDE_CODE_OAUTH_TOKEN` and the operator's routing
    settings stay (where `claude` is, the login itself, how it reaches the
    model); `WITHHELD` — the `anthropic` backend's key, token and endpoint —
    and the Claude Code session variables go.
    """
    source = os.environ if source is None else source
    return {
        name: value
        for name, value in source.items()
        if name.upper() not in WITHHELD and not is_claude_session_var(name)
    }


def _listed(names: list[str] | tuple[str, ...], last: str = "and") -> str:
    """`A`, `A and B`, `A, B and C`."""
    names = list(names)
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} {last} {names[-1]}"


def credentials_note() -> str:
    """What this backend does with the `anthropic` backend's variables, in a
    sentence a screen can show (`providers --json`'s `credentials`). Built
    from `WITHHELD`, so it names exactly what `child_env` leaves out."""
    return (
        f"It does not use {_listed(WITHHELD, 'or')}, even when one is set in .env "
        "or the environment: mnp-story leaves them out of the claude CLI's "
        "environment, so a run on it bills the Claude Code login alone. They are "
        "used only by a run on the anthropic backend."
    )


def note_unused_credentials(source: Mapping[str, str] | None = None) -> None:
    """Say once per process that a key in the environment is not what pays.

    Logged, never printed: stdout is the `--json` payload. Names only — a
    value is a secret by definition.
    """
    global _credential_notice_given
    source = os.environ if source is None else source
    given = {n.upper() for n, v in source.items() if v}
    present = [name for name in WITHHELD if name in given]
    if not present or _credential_notice_given:
        return
    _credential_notice_given = True
    plural = len(present) > 1
    log.warning(
        "%s %s set but the claude_cli backend does not use %s: it bills your "
        "Claude Code login. Use --provider anthropic to bill the Claude API "
        "instead.",
        _listed(present),
        "are" if plural else "is",
        "them" if plural else "it",
    )


def runs_through_cmd(binary: str) -> bool:
    """Whether Windows would start `binary` through cmd.exe."""
    return _ON_WINDOWS and Path(binary).suffix.lower() in (".cmd", ".bat")


def _cmd_unsafe(text: str) -> str | None:
    """The characters of `text` cmd.exe would act on, shown, or None."""
    unsafe = sorted({c for c in text if c in _CMD_METACHARACTERS})
    return "".join(map(repr, unsafe)) if unsafe else None


def shim_path_problem(binary: str, tempdir: str | None = None) -> str | None:
    """Why cmd.exe could never pass a call's command line on intact, judged
    from what every call's holds before it is built: the binary's own path
    and the temp folder its system-prompt file lives under. None if neither
    is a problem, or if `binary` does not run through cmd.exe.

    The free pre-flight's half of `shim_problem`: a dry run and `providers
    --json` build the backend, so a path no call could survive is refused
    there — never after the run was confirmed.
    """
    if not runs_through_cmd(binary):
        return None
    tempdir = tempfile.gettempdir() if tempdir is None else tempdir
    for what, path in (("its path", binary), ("the temp folder's path", tempdir)):
        if shown := _cmd_unsafe(path):
            return f"{what} holds {shown}, which cmd.exe would act on"
    return None


def shim_problem(argv: list[str]) -> str | None:
    """Why cmd.exe could not pass `argv` on intact, or None if it can.

    Only a `.cmd` / `.bat` binary is ever judged. Measured, the longest
    command line a pass builds is ~4,400 characters (the ledger's schema;
    `tests/test_fix_claude_cli_isolation.py` holds every prompted schema to
    it), so this is the backstop for a schema that grows, a long install
    path, or a character cmd.exe would act on, raised before the call is
    made — never a failure after it was paid for.
    """
    if not runs_through_cmd(argv[0]):
        return None
    line = subprocess.list2cmdline(argv)
    if len(line) > CMD_LINE_LIMIT:
        return (
            f"its command line would be {len(line):,} characters, past cmd.exe's "
            f"{CMD_LINE_LIMIT:,}"
        )
    if shown := _cmd_unsafe(line):
        return f"its command line holds {shown}, which cmd.exe would act on"
    return None


def _shim_refusal(binary: str, problem: str) -> ConfigError:
    return ConfigError(
        f"cannot run the claude CLI at {binary!r}: Windows starts a .cmd or .bat "
        f"through cmd.exe, and {problem}. Point CLAUDE_BINARY at the native "
        "claude.exe instead (Claude Code's own installer puts one in ~/.local/bin)."
    )


def _envelope(text: str | None) -> dict | None:
    """The CLI's JSON result object, if `text` is one."""
    try:
        parsed = json.loads(text or "")
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


@dataclass
class ClaudeCLIProvider:
    """Structured-output calls via `claude -p --json-schema`."""

    name: str = "claude_cli"
    binary: str | None = None
    timeout_s: float = 300.0
    #: `--tools`: the built-in tools the model may use. Empty disables every
    #: one of them; the structured output `--json-schema` asks for is the
    #: CLI's own and unaffected. (`--allowed-tools`, which this once passed,
    #: only pre-approves tools and disables none.)
    tools: str = ""
    #: Chain calls with `--resume` to trade cache creation for cache reads.
    #: Off by default: see point 1 in the module docstring for why cheaper is
    #: not automatically better here.
    reuse_session: bool = False
    #: `--effort`, pinned per run. None inherits the operator's own Claude
    #: Code setting — the empty cwd keeps project settings out but not user
    #: settings, so an `xhigh` chosen for interactive work silently applied
    #: to every story call. Measured on one task: 100 s and 11.0k output
    #: tokens at xhigh, 24 s and 1.6k at medium, for the same 330 words.
    effort: str | None = None

    def __post_init__(self) -> None:
        # Here rather than at the first call: a typo would otherwise surface
        # as a CLI error after the premise guard, and be retried as one.
        if self.effort and self.effort not in EFFORT_LEVELS:
            raise ConfigError(
                f"effort must be one of {', '.join(EFFORT_LEVELS)}, not {self.effort!r}"
            )
        self._binary = self._resolve_binary()
        # Here as well as before every call (`shim_problem`, the backstop for
        # what only a call's own command line shows): a path cmd.exe would
        # mangle fails every call, so the dry run refuses it.
        if problem := shim_path_problem(self._binary):
            raise _shim_refusal(self._binary, problem)
        # Here too, not only at the first call, so a dry run says it.
        note_unused_credentials()
        #: Session id of the most recent call. Each `claude -p` is a fresh
        #: session today; keeping this makes `--resume` chaining a small change
        #: when the cache-creation overhead is worth optimising away.
        self.last_session_id: str | None = None

    def _resolve_binary(self) -> str:
        # An npm `claude.cmd` is accepted: with the system prompt in a file,
        # every pass's command line measures well inside cmd.exe's limit, and
        # `shim_problem` refuses, before the call, one that would not fit.
        candidate = self.binary or os.environ.get("CLAUDE_BINARY") or "claude"
        resolved = shutil.which(candidate)
        if not resolved:
            raise ConfigError(
                f"claude CLI not found (looked for {candidate!r} on PATH). "
                "Install Claude Code and log in, or point CLAUDE_BINARY at it. "
                "Or use the Claude API directly with --provider anthropic."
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
        # max_output_tokens and temperature are not exposed by the CLI. They
        # are accepted for protocol compatibility and ignored here rather than
        # silently pretended to.
        del max_output_tokens, temperature, cache_prefix

        argv = [
            self._binary,
            "-p",
            "--model",
            model,
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(schema, separators=(",", ":")),
            "--strict-mcp-config",
            # A value that is a separate, possibly empty, argument: `--tools`
            # takes a list, and only an option after it ends that list.
            "--tools",
            self.tools,
        ]
        if not self.reuse_session:
            # Otherwise every call — premise, prompts and reply — is kept
            # under ~/.claude/projects. Chaining needs the session saved,
            # since `--resume` reads it back.
            argv.append("--no-session-persistence")
        if self.effort:
            argv += ["--effort", self.effort]
        if self.reuse_session and self.last_session_id:
            argv += ["--resume", self.last_session_id]

        payload = self._run(argv, user, model=model, system=system)
        return self._parse(payload, model=model)

    # -- subprocess -------------------------------------------------------

    def _run(
        self, argv: list[str], stdin_text: str, *, model: str = "", system: str = ""
    ) -> dict:
        # An empty cwd keeps the CLI from discovering a CLAUDE.md, project
        # settings, or source files and folding them into the prompt.
        with tempfile.TemporaryDirectory(prefix="mnp-llm-") as sandbox:
            if system:
                # Bytes, so the prompt reaches the model exactly as built —
                # text mode would turn every newline into CRLF on Windows.
                prompt_file = Path(sandbox) / SYSTEM_PROMPT_FILE
                write_bytes(prompt_file, system.encode("utf-8"))
                argv = [*argv, "--append-system-prompt-file", str(prompt_file)]
            if problem := shim_problem(argv):
                raise _shim_refusal(argv[0], problem)
            note_unused_credentials()
            try:
                proc = subprocess.run(
                    argv,
                    input=stdin_text,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_s,
                    cwd=sandbox,
                    env=child_env(),
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                proc = self._finished_anyway(argv, exc)
                if proc is None:
                    raise ProviderTimeout(f"claude CLI exceeded {self.timeout_s:.0f}s") from exc
            except OSError as exc:
                raise ConfigError(f"could not execute {argv[0]!r}: {exc}") from exc

        if proc.returncode != 0:
            # The CLI exits 1 on an API error but still prints its result
            # envelope on stdout, and the envelope carries the HTTP status.
            # Read it before any text: stderr may hold nothing but a tag, and
            # preferring it dropped the one line saying what to do.
            stderr = (proc.stderr or "").strip()
            context = f"claude CLI exited {proc.returncode}"
            payload = _envelope(proc.stdout)
            if payload is None and (payload := _envelope(stderr)) is not None:
                stderr = ""  # the envelope itself came from stderr
            if payload is not None:
                raise self._billed(
                    self._classify_envelope(
                        payload, context=context, stderr=stderr, model=model
                    ),
                    payload,
                    model,
                )
            text = (stderr or proc.stdout or "").strip()
            raise self._unbilled(
                self._with_model_hint(
                    self._classify(f"{context}: {text[:800]}"),
                    stderr=stderr,
                    model=model,
                ),
                model,
                never_started=bool(_NEVER_STARTED.match(text)),
            )

        if not (proc.stdout or "").strip():
            raise ProviderBadResponse("claude CLI produced no output")

        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise ProviderBadResponse(
                f"claude CLI output was not JSON: {proc.stdout.strip()[:400]}"
            ) from exc

    def _finished_anyway(
        self, argv: list[str], exc: subprocess.TimeoutExpired
    ) -> subprocess.CompletedProcess | None:
        """The call as a finished one, when a "timeout" came after its reply.

        `subprocess` measures its deadline with `time.monotonic`, which on
        Windows counts time the machine spent asleep, while the waits it
        makes do not. A call that sleeps through most of its timeout and then
        finishes is reported as timed out with its whole reply in
        `exc.stdout`, and throwing that away cost a live run a paid audit —
        and, through the retry policy of the time, the run itself.

        The CLI prints its result envelope only when the call is over, and a
        process killed mid-generation prints nothing, so an envelope that
        parses is a call that finished: it is read exactly as if the process
        had exited on time. Anything else is the timeout it says it is. What
        is read is the process's own stdout, never a saved session — calls are
        not saved (`--no-session-persistence`) unless sessions are chained.
        """
        stdout = exc.stdout
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        payload = _envelope(stdout)
        if payload is None or payload.get("type") != "result":
            return None
        stderr = exc.stderr
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        log.warning(
            "claude CLI was reported past its %.0fs timeout but had already "
            "replied (the machine likely slept); the reply is used",
            self.timeout_s,
        )
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr=stderr or "")

    # -- response ---------------------------------------------------------

    def _parse(self, payload: dict, *, model: str) -> LLMResult:
        if payload.get("is_error") or payload.get("subtype") != "success":
            raise self._billed(
                self._classify_envelope(
                    payload, context="claude CLI reported failure", model=model
                ),
                payload,
                model,
            )

        # A success envelope with nothing usable in it is still a whole paid
        # call, so each rejection below carries what it cost.
        billed = self._reported_usage(payload, model)
        data = payload.get("structured_output")
        if data is None:
            # The CLI puts the schema-conforming object in `structured_output`.
            # `result` holds the same content as a string; fall back to it so a
            # CLI version change degrades rather than breaks.
            raw = payload.get("result")
            if not isinstance(raw, str):
                raise ProviderBadResponse(
                    "claude CLI returned neither structured_output nor a string result",
                    usage=billed,
                )
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ProviderBadResponse(
                    f"structured_output missing and result was not JSON: {raw[:400]}",
                    usage=billed,
                ) from exc

        if not isinstance(data, dict):
            raise ProviderBadResponse(
                f"expected a JSON object, got {type(data).__name__}", usage=billed
            )

        self.last_session_id = payload.get("session_id")
        usage = payload.get("usage") or {}
        log.debug(
            "claude_cli ok: session=%s in=%s out=%s cache_write=%s cache_read=%s cost=%s",
            self.last_session_id,
            usage.get("input_tokens"),
            usage.get("output_tokens"),
            usage.get("cache_creation_input_tokens"),
            usage.get("cache_read_input_tokens"),
            payload.get("total_cost_usd"),
        )

        return LLMResult(
            data=data,
            usage=self._usage(payload, model),
            raw_text=payload.get("result") or "",
        )

    @staticmethod
    def _usage(payload: dict, model: str) -> Usage:
        raw = payload.get("usage") or {}
        used_model = model
        model_usage = payload.get("modelUsage") or {}
        if len(model_usage) == 1:
            used_model = next(iter(model_usage))

        return Usage(
            input_tokens=int(raw.get("input_tokens") or 0),
            output_tokens=int(raw.get("output_tokens") or 0),
            cached_input_tokens=int(raw.get("cache_read_input_tokens") or 0),
            cache_write_tokens=int(raw.get("cache_creation_input_tokens") or 0),
            # The CLI reports cost directly, so no local price table is needed
            # for this backend.
            cost_usd=float(payload.get("total_cost_usd") or 0.0),
            latency_ms=int(payload.get("duration_api_ms") or 0),
            model=used_model,
        )

    @classmethod
    def _reported_usage(cls, payload: dict, model: str) -> Usage | None:
        """What an envelope says it was billed, or None if it says nothing.

        An envelope with no cost or usage field is not evidence of a free
        call, so it is reported as unknown rather than as zero.
        """
        if "total_cost_usd" not in payload and "usage" not in payload:
            return None
        return cls._usage(payload, model)

    @classmethod
    def _billed(cls, exc: MnpError, payload: dict, model: str) -> MnpError:
        """Attach the envelope's spend to the failure it describes.

        A non-success envelope — `error_max_structured_output_retries` is
        the usual one — reports `total_cost_usd` like any other, and that
        money was spent whether or not the call produced anything.
        """
        if isinstance(exc, ProviderError) and exc.usage is None:
            exc.usage = cls._reported_usage(payload, model)
        return cls._unbilled(exc, model)

    @staticmethod
    def _unbilled(exc: MnpError, model: str, *, never_started: bool = False) -> MnpError:
        """A known $0 on a failure that certainly reached no model.

        A failure with no usage is assumed to have cost a whole call of its
        stage (`CostTracker.add_failure`), which is right for a timeout and
        wrong for a login that is missing or refused, a plan's usage limit,
        or a command line the CLI's parser refused: nothing was sent, and an
        assumed chapter's price for each against `--max-cost` stops a run for
        spend that never happened. Only these are made free; anything that
        may have reached the model stays of unknown cost, and what an
        envelope reported is never replaced.
        """
        if not isinstance(exc, ProviderError) or exc.usage is not None:
            return exc
        lowered = str(exc).lower()
        if (
            never_started
            or isinstance(exc, ProviderAuthError)
            or any(m in lowered for m in _UNBILLED_MARKERS)
        ):
            exc.usage = Usage(model=model)
        return exc

    @classmethod
    def _classify_envelope(
        cls, payload: dict, *, context: str, stderr: str = "", model: str = ""
    ) -> MnpError:
        """Map a failed result envelope onto the retry policy.

        Precedence: `api_error_code`, then `api_error_status`, then the text,
        then `terminal_reason`. A permanent 400 and a dropped connection look
        identical everywhere else — both `terminal_reason: api_error`, both
        zero tokens and zero cost — so only the status tells them apart, and
        a text marker must never override it.
        """
        detail = str(
            payload.get("result")
            or payload.get("subtype")
            or payload.get("terminal_reason")
            or "unknown error"
        )
        message = f"{context}: {detail[:800]}" + (
            f" [stderr: {stderr[:300]}]" if stderr else ""
        )

        # Too old for the model. An environment problem, like a missing
        # binary: the operator runs `claude update` and resumes.
        lowered = detail.lower()
        if payload.get("api_error_code") == _VERSION_TOO_OLD_CODE or any(
            m in lowered for m in _VERSION_TOO_OLD_MARKERS
        ):
            return ConfigError(
                f"the installed claude CLI is too old for model {model!r}. Run "
                "`claude update` (or update the Claude desktop app) and try "
                f"again, or choose another model. {message}"
            )

        status = payload.get("api_error_status")
        if isinstance(status, int) and not isinstance(status, bool):
            if status in (401, 403):
                exc: MnpError = ProviderAuthError(f"{message} {_AUTH_HINT}")
            elif status == 429:
                exc = ProviderRateLimit(message)
            elif status == 408:
                exc = ProviderTimeout(message)
            elif 500 <= status < 600:
                # 529 "overloaded" included, as in the SDK backend.
                exc = ProviderServerError(message)
            else:
                # Every other 4xx is permanent: bad request, unknown model,
                # prompt too long. Repeating it cannot change the answer.
                exc = ProviderError(message)
            return cls._with_model_hint(exc, stderr=stderr, model=model)

        exc = cls._classify(message)
        # `terminal_reason: api_error` with no status is the CLI's own word
        # for "the API leg failed" — a dropped connection, no response. It
        # arrives with zero tokens and zero cost, so nothing landed and the
        # call is safe to repeat. It killed a four-hour run with four
        # finished chapters in it before it was classified as transient.
        if type(exc) is ProviderError and payload.get("terminal_reason") == "api_error":
            exc = ProviderServerError(message)
        return cls._with_model_hint(exc, stderr=stderr, model=model)

    @staticmethod
    def _with_model_hint(exc: MnpError, *, stderr: str, model: str) -> MnpError:
        """A permanent failure on a model id the CLI does not know is config.

        Only ever applied to an error that is already permanent, so it can
        never turn a retryable failure into a fatal one.
        """
        if _UNRECOGNIZED_MODEL_TAG in stderr and type(exc) is ProviderError:
            return ConfigError(
                f"the claude CLI does not recognise model {model!r}. Check the "
                "model id, or run `claude update` if the model is newer than "
                f"this CLI. {exc}"
            )
        return exc

    @staticmethod
    def _classify(message: str) -> ProviderError:
        """Map CLI error text onto the retry policy.

        The fallback for when there is no envelope, or one with no status, so
        it is text matching and kept narrow on purpose: treating a permanent
        failure as retryable turns one clear error into five slow ones.
        """
        lowered = message.lower()
        if any(m in lowered for m in _RATE_LIMIT_MARKERS) or _RATE_LIMIT_STATUS.search(lowered):
            return ProviderRateLimit(message)
        if any(m in lowered for m in _SERVER_MARKERS) or _SERVER_STATUS.search(lowered):
            return ProviderServerError(message)
        if any(m in lowered for m in _AUTH_MARKERS):
            return ProviderAuthError(f"{message} {_AUTH_HINT}")
        return ProviderError(message)


@register("claude_cli")
def _factory(**kwargs: object) -> ClaudeCLIProvider:
    return ClaudeCLIProvider(**kwargs)  # type: ignore[arg-type]
