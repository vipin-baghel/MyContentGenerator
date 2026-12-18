"""LLM provider layer. PRD sections 4.8, 10.2, NFR13.

Every test stubs the subprocess or SDK. Nothing here touches the network, and
a regression that would have made a real call shows up as a missing stub
rather than a surprise bill.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import (
    RETRYABLE,
    BudgetExceededError,
    ConfigError,
    ProviderAuthError,
    ProviderBadResponse,
    ProviderError,
    ProviderRateLimit,
    ProviderServerError,
    ProviderTimeout,
    exit_code_for,
)
from mnp_core.infra.retry import RetryConfig, call_with_retry
from mnp_core.models.results import Usage
from mnp_story.providers.llm.base import available_providers, get_provider
from mnp_story.providers.llm.claude_cli import ClaudeCLIProvider

SCHEMA = {
    "type": "object",
    "required": ["title"],
    "properties": {"title": {"type": "string"}},
    "additionalProperties": False,
}

#: Shape recorded from a real `claude -p --output-format json` call.
ENVELOPE = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "session_id": "2b0419cc-78fa-41ee-9b1b-d90e5d0d6167",
    "duration_api_ms": 2221,
    "duration_ms": 2529,
    "num_turns": 2,
    "total_cost_usd": 0.0316065,
    "usage": {
        "input_tokens": 19,
        "output_tokens": 279,
        "cache_creation_input_tokens": 24819,
        "cache_read_input_tokens": 24670,
    },
    "modelUsage": {"claude-haiku-4-5-20251001": {"costUSD": 0.0316065}},
    "result": '{"title":"The Hundredfold Hunter"}',
    "structured_output": {"title": "The Hundredfold Hunter"},
}

#: Recorded from a real call to a model newer than the installed CLI. It
#: exits 1, prints this on stdout, and prints only `TAG` on stderr.
TOO_OLD = {
    "type": "result",
    "subtype": "success",
    "is_error": True,
    "terminal_reason": "api_error",
    "api_error_status": 400,
    "total_cost_usd": 0,
    "usage": {"output_tokens": 0},
    "result": (
        "API Error: 400 Claude Code 2.1.251 does not support this model; version "
        "2.1.280 or newer is required. Run 'claude update', or update the Claude "
        "desktop app, then try again."
    ),
}
TAG = '[claude-code:unrecognized_model] {"model":"claude-opus-5-5","query_source":"sdk"}'


def api_error(status, result: str, **extra) -> str:
    """A failed-call envelope with the given status, compact as the CLI prints it."""
    return json.dumps(
        {**TOO_OLD, "api_error_status": status, "result": result, **extra},
        separators=(",", ":"),
    )


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> ClaudeCLIProvider:
    monkeypatch.setattr(
        "mnp_story.providers.llm.claude_cli.shutil.which",
        lambda _: r"C:\fake\claude.EXE",
    )
    return ClaudeCLIProvider()


def stub_run(monkeypatch: pytest.MonkeyPatch, *, stdout="", stderr="", code=0, capture=None):
    def fake_run(argv, **kwargs):
        if capture is not None:
            capture["argv"] = argv
            capture["kwargs"] = kwargs
        return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr=stderr)

    monkeypatch.setattr("mnp_story.providers.llm.claude_cli.subprocess.run", fake_run)


class TestRegistry:
    def test_backends_register_on_lookup(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A caller must not need to know which module defines which backend."""
        monkeypatch.setattr(
            "mnp_story.providers.llm.claude_cli.shutil.which",
            lambda _: r"C:\fake\claude.EXE",
        )
        assert get_provider("claude_cli").name == "claude_cli"
        assert {"claude_cli", "anthropic"} <= set(available_providers())

    def test_unknown_provider_names_the_alternatives(self) -> None:
        with pytest.raises(ConfigError, match="registered providers"):
            get_provider("gpt5000")


class TestBinaryResolution:
    def test_missing_binary_suggests_a_way_forward(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("mnp_story.providers.llm.claude_cli.shutil.which", lambda _: None)
        """Fix this backend first; the Claude API is named as the other way."""
        with pytest.raises(ConfigError, match="CLAUDE_BINARY") as caught:
            ClaudeCLIProvider()
        assert "--provider anthropic" in str(caught.value)

    def test_env_override_is_honoured(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen = {}

        def which(name):
            seen["name"] = name
            return r"C:\custom\claude.EXE"

        monkeypatch.setattr("mnp_story.providers.llm.claude_cli.shutil.which", which)
        monkeypatch.setenv("CLAUDE_BINARY", "claude-beta")
        ClaudeCLIProvider()
        assert seen["name"] == "claude-beta"


class TestInvocation:
    def test_argv_is_locked_down(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tools and MCP off, schema inline, system appended from a file."""
        cap: dict = {}

        def fake_run(argv, **kwargs):
            cap["argv"] = argv
            path = argv[argv.index("--append-system-prompt-file") + 1]
            with open(path, encoding="utf-8") as fh:
                cap["system"] = fh.read()
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(ENVELOPE), stderr="")

        monkeypatch.setattr("mnp_story.providers.llm.claude_cli.subprocess.run", fake_run)
        provider.complete_json(
            system="You are a narrator.",
            user="Write a title.",
            schema=SCHEMA,
            model="claude-haiku-4-5-20251001",
        )
        argv = cap["argv"]
        assert argv[1] == "-p"
        assert "--strict-mcp-config" in argv
        assert argv[argv.index("--tools") + 1] == ""
        assert "--allowed-tools" not in argv
        assert argv[argv.index("--model") + 1] == "claude-haiku-4-5-20251001"
        assert json.loads(argv[argv.index("--json-schema") + 1]) == SCHEMA
        assert "--append-system-prompt" not in argv
        assert cap["system"] == "You are a narrator."

    def test_runs_outside_any_project_directory(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A cwd inside the repo would fold CLAUDE.md into the story prompt."""
        cap: dict = {}
        stub_run(monkeypatch, stdout=json.dumps(ENVELOPE), capture=cap)
        provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        cwd = cap["kwargs"]["cwd"]
        assert "mnp-llm-" in str(cwd)

    def test_never_uses_a_shell(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cap: dict = {}
        stub_run(monkeypatch, stdout=json.dumps(ENVELOPE), capture=cap)
        provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert cap["kwargs"].get("shell") in (None, False)
        assert cap["kwargs"]["encoding"] == "utf-8"

    def test_system_prompt_is_omitted_when_empty(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cap: dict = {}
        stub_run(monkeypatch, stdout=json.dumps(ENVELOPE), capture=cap)
        provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert "--append-system-prompt" not in cap["argv"]
        assert "--append-system-prompt-file" not in cap["argv"]

    def test_sessions_are_not_chained_by_default(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Chaining is cheaper but accumulates the transcript; the ledger is
        the intended memory, so independence is the default."""
        cap: dict = {}
        stub_run(monkeypatch, stdout=json.dumps(ENVELOPE), capture=cap)
        provider.complete_json(system="", user="a", schema=SCHEMA, model="m")
        provider.complete_json(system="", user="b", schema=SCHEMA, model="m")
        assert "--resume" not in cap["argv"]

    def test_effort_is_not_sent_unless_pinned(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Unset keeps today's behaviour: the CLI's own configured effort."""
        cap: dict = {}
        stub_run(monkeypatch, stdout=json.dumps(ENVELOPE), capture=cap)
        provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert "--effort" not in cap["argv"]

    def test_pinned_effort_reaches_the_cli(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An operator's interactive `xhigh` otherwise applies to every story
        call — measured at 4x the wall clock of `medium` for the same output."""
        monkeypatch.setattr(
            "mnp_story.providers.llm.claude_cli.shutil.which",
            lambda _: r"C:\fake\claude.EXE",
        )
        cap: dict = {}
        stub_run(monkeypatch, stdout=json.dumps(ENVELOPE), capture=cap)
        ClaudeCLIProvider(effort="medium").complete_json(
            system="", user="x", schema=SCHEMA, model="m"
        )
        argv = cap["argv"]
        assert argv[argv.index("--effort") + 1] == "medium"

    def test_an_unknown_effort_fails_before_any_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "mnp_story.providers.llm.claude_cli.shutil.which",
            lambda _: r"C:\fake\claude.EXE",
        )
        with pytest.raises(ConfigError, match="effort must be one of"):
            ClaudeCLIProvider(effort="extreme")

    def test_reuse_session_chains_after_the_first_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "mnp_story.providers.llm.claude_cli.shutil.which",
            lambda _: r"C:\fake\claude.EXE",
        )
        provider = ClaudeCLIProvider(reuse_session=True)
        cap: dict = {}
        stub_run(monkeypatch, stdout=json.dumps(ENVELOPE), capture=cap)

        provider.complete_json(system="", user="a", schema=SCHEMA, model="m")
        assert "--resume" not in cap["argv"], "nothing to resume on the first call"

        provider.complete_json(system="", user="b", schema=SCHEMA, model="m")
        argv = cap["argv"]
        assert argv[argv.index("--resume") + 1] == ENVELOPE["session_id"]


class TestResponseParsing:
    def test_happy_path(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_run(monkeypatch, stdout=json.dumps(ENVELOPE))
        result = provider.complete_json(
            system="", user="x", schema=SCHEMA, model="claude-haiku-4-5-20251001"
        )
        assert result.data == {"title": "The Hundredfold Hunter"}

    def test_usage_is_mapped_for_cost_tracking(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """NFR13: spend must be derivable without re-querying the provider."""
        stub_run(monkeypatch, stdout=json.dumps(ENVELOPE))
        usage = provider.complete_json(
            system="", user="x", schema=SCHEMA, model="claude-haiku-4-5-20251001"
        ).usage
        assert usage.input_tokens == 19
        assert usage.output_tokens == 279
        assert usage.cache_write_tokens == 24819
        assert usage.cached_input_tokens == 24670
        assert usage.cost_usd == pytest.approx(0.0316065)
        assert usage.latency_ms == 2221
        assert usage.model == "claude-haiku-4-5-20251001"

    def test_session_id_is_captured(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_run(monkeypatch, stdout=json.dumps(ENVELOPE))
        provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert provider.last_session_id == ENVELOPE["session_id"]

    def test_falls_back_to_result_string(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A CLI version that drops structured_output should degrade, not break."""
        envelope = {k: v for k, v in ENVELOPE.items() if k != "structured_output"}
        stub_run(monkeypatch, stdout=json.dumps(envelope))
        result = provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert result.data == {"title": "The Hundredfold Hunter"}

    def test_non_object_payload_is_rejected(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        envelope = {**ENVELOPE, "structured_output": ["not", "an", "object"]}
        stub_run(monkeypatch, stdout=json.dumps(envelope))
        with pytest.raises(ProviderBadResponse, match="expected a JSON object"):
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")

    def test_non_json_stdout_is_rejected(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_run(monkeypatch, stdout="Usage: claude [options]")
        with pytest.raises(ProviderBadResponse, match="not JSON"):
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")

    def test_empty_stdout_is_rejected(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stub_run(monkeypatch, stdout="   ")
        with pytest.raises(ProviderBadResponse, match="no output"):
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")


class TestErrorClassification:
    """Retryability is decided here, so a misclassification is expensive."""

    @pytest.mark.parametrize(
        ("stderr", "expected"),
        [
            ("Error: rate limit exceeded", ProviderRateLimit),
            ("HTTP 429 Too Many Requests", ProviderRateLimit),
            ("model overloaded, try again", ProviderRateLimit),
            ("internal server error", ProviderServerError),
            ("upstream connect failure 502", ProviderServerError),
            # The CLI's own word for "the API leg failed", which arrives as a
            # JSON envelope on a non-zero exit. It killed a four-hour run with
            # four finished chapters in it before it was classified.
            ('{"terminal_reason":"api_error","total_cost_usd":0}', ProviderServerError),
            ("invalid model name 'nope'", ProviderError),
        ],
    )
    def test_exit_code_failures_map_to_the_right_class(
        self,
        provider: ClaudeCLIProvider,
        monkeypatch: pytest.MonkeyPatch,
        stderr: str,
        expected: type,
    ) -> None:
        stub_run(monkeypatch, stderr=stderr, code=1)
        with pytest.raises(expected):
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")

    def test_permanent_failures_are_not_retryable(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Treating a permanent error as transient turns one error into five."""
        stub_run(monkeypatch, stderr="invalid model name", code=1)
        with pytest.raises(ProviderError) as caught:
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert not isinstance(caught.value, (ProviderRateLimit, ProviderServerError))

    def test_an_api_error_is_retried_not_fatal(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A run of hours must not die on a call that never reached the API.

        The real payload carries zero tokens and zero cost, which is the tell
        that nothing landed and repeating it is safe.
        """
        from mnp_core.infra.errors import RETRYABLE

        stub_run(
            monkeypatch,
            stderr='{"terminal_reason":"api_error","usage":{"output_tokens":0}}',
            code=1,
        )
        with pytest.raises(ProviderServerError) as caught:
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert isinstance(caught.value, RETRYABLE)

    def test_is_error_envelope_is_raised(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        envelope = {**ENVELOPE, "is_error": True, "result": "rate limit reached"}
        stub_run(monkeypatch, stdout=json.dumps(envelope))
        with pytest.raises(ProviderRateLimit):
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")

    def test_non_success_subtype_is_raised(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        envelope = {**ENVELOPE, "subtype": "error_max_turns"}
        stub_run(monkeypatch, stdout=json.dumps(envelope))
        with pytest.raises(ProviderError):
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")

    def test_timeout_maps_to_provider_timeout(
        self, provider: ClaudeCLIProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def raise_timeout(*_a, **_k):
            raise subprocess.TimeoutExpired(cmd="claude", timeout=300)

        monkeypatch.setattr("mnp_story.providers.llm.claude_cli.subprocess.run", raise_timeout)
        with pytest.raises(ProviderTimeout):
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")


class TestATimeoutAfterTheReply:
    """`subprocess` counts a machine's sleep against its deadline; the waits
    it makes do not. A call that slept and then finished comes back as
    TimeoutExpired with the whole reply in `exc.stdout` — the iron_shadow
    audit of 2026-09-28, $0.41 of it, thrown away as a timeout."""

    def _expire(self, monkeypatch, stdout, stderr=None) -> None:
        def expired(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, 900, output=stdout, stderr=stderr)

        monkeypatch.setattr("mnp_story.providers.llm.claude_cli.subprocess.run", expired)

    @pytest.mark.parametrize(
        "encode", [pytest.param(str, id="text"), pytest.param(str.encode, id="bytes")]
    )
    def test_a_finished_reply_is_used(self, provider, monkeypatch, caplog, encode) -> None:
        """Text on Windows, where `run` collects the output after the kill;
        bytes elsewhere, as `TimeoutExpired` documents."""
        self._expire(monkeypatch, encode(json.dumps(ENVELOPE)))
        with caplog.at_level("WARNING", logger="mnp_story.providers.llm.claude_cli"):
            result = provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert result.data == {"title": "The Hundredfold Hunter"}
        assert result.usage.cost_usd == pytest.approx(ENVELOPE["total_cost_usd"])
        assert any("already replied" in r.getMessage() for r in caplog.records)

    def test_a_finished_error_is_classified_as_the_error(self, provider, monkeypatch) -> None:
        """A finished call is whatever it finished as: here a permanent 400."""
        self._expire(monkeypatch, api_error(400, "API Error: 400 bad request"))
        with pytest.raises(ProviderError) as caught:
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert not isinstance(caught.value, ProviderTimeout)
        assert not isinstance(caught.value, RETRYABLE)

    @pytest.mark.parametrize(
        "stdout",
        [
            pytest.param(None, id="nothing"),
            pytest.param("", id="empty"),
            pytest.param(json.dumps(ENVELOPE)[:200], id="cut off"),
            pytest.param('{"type": "system", "subtype": "init"}', id="not a result"),
        ],
    )
    def test_anything_short_of_a_reply_is_a_timeout(
        self, provider, monkeypatch, stdout
    ) -> None:
        self._expire(monkeypatch, stdout)
        with pytest.raises(ProviderTimeout) as caught:
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert caught.value.usage is None, "a real timeout is still of unknown cost"


class TestTheEnvelopeDecides:
    """The CLI prints its result envelope even when it exits 1, and the
    envelope carries the HTTP status. Text matching was reading the raw
    envelope instead, so a permanent 400 whose `terminal_reason` is
    `api_error` was retried on every attempt, and a CLI too old for the model
    came back as a bare stderr tag with the instruction to update dropped.
    """

    NO_WAIT = RetryConfig(initial_wait_s=0, max_wait_s=0, jitter_s=0)

    def _calls(self, monkeypatch) -> list:
        """Count subprocess invocations; install after `stub_run`."""
        import mnp_story.providers.llm.claude_cli as module

        calls: list = []
        stubbed = module.subprocess.run

        def counted(argv, **kwargs):
            calls.append(argv)
            return stubbed(argv, **kwargs)

        monkeypatch.setattr("mnp_story.providers.llm.claude_cli.subprocess.run", counted)
        return calls

    def _raise(self, provider, monkeypatch, **run) -> tuple[Exception, int]:
        stub_run(monkeypatch, **run)
        calls = self._calls(monkeypatch)
        with pytest.raises(Exception) as caught:
            call_with_retry(
                lambda: provider.complete_json(
                    system="", user="x", schema=SCHEMA, model="claude-opus-5-5"
                ),
                self.NO_WAIT,
            )
        return caught.value, len(calls)

    def test_a_cli_too_old_for_the_model_is_a_config_error_not_retried(
        self, provider, monkeypatch
    ) -> None:
        exc, calls = self._raise(
            provider,
            monkeypatch,
            stdout=json.dumps(TOO_OLD, separators=(",", ":")),
            code=1,
        )
        assert type(exc) is ConfigError
        assert "claude update" in str(exc)
        assert "claude-opus-5-5" in str(exc)
        assert exit_code_for(exc) == 2
        assert calls == 1, "an upgrade instruction cannot be retried into success"

    def test_too_old_with_the_stderr_tag_keeps_the_actionable_text(
        self, provider, monkeypatch
    ) -> None:
        """stderr held only the tag, and preferring it dropped the fix."""
        exc, _ = self._raise(
            provider, monkeypatch, stdout=json.dumps(TOO_OLD), stderr=TAG, code=1
        )
        assert type(exc) is ConfigError
        assert "2.1.280 or newer is required" in str(exc)

    def test_too_old_on_exit_zero_is_a_config_error(self, provider, monkeypatch) -> None:
        exc, _ = self._raise(provider, monkeypatch, stdout=json.dumps(TOO_OLD), code=0)
        assert type(exc) is ConfigError
        assert "claude update" in str(exc)

    def test_an_envelope_on_stderr_is_read_as_an_envelope(self, provider, monkeypatch) -> None:
        """Read as text, its bare `api_error` marker made a permanent 400
        retryable again — every attempt spent on one clear answer."""
        exc, calls = self._raise(
            provider,
            monkeypatch,
            stdout="",
            stderr=api_error(400, "API Error: 400 bad request"),
            code=1,
        )
        assert type(exc) is ProviderError
        assert not isinstance(exc, RETRYABLE)
        assert calls == 1
        assert "[stderr:" not in str(exc), "the envelope is not repeated as stderr"

    def test_the_version_error_code_alone_is_enough(self, provider, monkeypatch) -> None:
        stdout = api_error(
            400, "API Error: 400 upgrade needed", api_error_code="claude_code_version_too_old"
        )
        exc, _ = self._raise(provider, monkeypatch, stdout=stdout, code=1)
        assert type(exc) is ConfigError

    @pytest.mark.parametrize("code", [0, 1])
    @pytest.mark.parametrize("status", [400, 404, 413])
    def test_a_client_error_is_permanent_whatever_the_exit_code(
        self, provider, monkeypatch, code, status
    ) -> None:
        exc, calls = self._raise(
            provider,
            monkeypatch,
            stdout=api_error(status, f"API Error: {status} x"),
            code=code,
        )
        assert type(exc) is ProviderError
        assert not isinstance(exc, RETRYABLE)
        assert calls == 1

    @pytest.mark.parametrize("code", [0, 1])
    @pytest.mark.parametrize("status", [401, 403])
    def test_auth_statuses_are_auth_errors(self, provider, monkeypatch, code, status) -> None:
        exc, _ = self._raise(
            provider, monkeypatch, stdout=api_error(status, "API Error: denied"), code=code
        )
        assert type(exc) is ProviderAuthError
        assert not isinstance(exc, RETRYABLE)

    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            (408, ProviderTimeout),
            (429, ProviderRateLimit),
            (500, ProviderServerError),
            (529, ProviderServerError),
        ],
    )
    @pytest.mark.parametrize("code", [0, 1])
    def test_transient_statuses_are_retried(
        self, provider, monkeypatch, code, status, expected
    ) -> None:
        exc, calls = self._raise(
            provider,
            monkeypatch,
            stdout=api_error(status, f"API Error: {status} x"),
            code=code,
        )
        assert type(exc) is expected
        assert calls == self.NO_WAIT.max_attempts

    @pytest.mark.parametrize("code", [0, 1])
    def test_a_400_quoting_429_in_its_text_is_permanent(
        self, provider, monkeypatch, code
    ) -> None:
        """ "204291 tokens" contains 429; the status says what happened."""
        stdout = api_error(400, "API Error: 400 prompt is too long: 204291 tokens > 200000")
        exc, _ = self._raise(provider, monkeypatch, stdout=stdout, code=code)
        assert not isinstance(exc, RETRYABLE)

    def test_digits_elsewhere_in_the_envelope_do_not_classify(
        self, provider, monkeypatch
    ) -> None:
        stdout = api_error(
            400,
            "API Error: 400 bad request",
            duration_ms=1502,
            session_id="2b0419cc-78fa-41ee-9b1b-d90e5d042967",
        )
        exc, _ = self._raise(provider, monkeypatch, stdout=stdout, code=1)
        assert not isinstance(exc, RETRYABLE)

    @pytest.mark.parametrize("code", [0, 1])
    def test_an_api_error_with_no_status_is_retried(self, provider, monkeypatch, code) -> None:
        """A dropped connection: zero tokens, zero cost, safe to repeat."""
        stdout = api_error(None, "API Error: Connection error.")
        exc, _ = self._raise(provider, monkeypatch, stdout=stdout, code=code)
        assert type(exc) is ProviderServerError

    def test_an_unrecognised_model_on_a_permanent_error_is_config(
        self, provider, monkeypatch
    ) -> None:
        exc, _ = self._raise(
            provider,
            monkeypatch,
            stdout=api_error(404, "API Error: 404 model: nope"),
            stderr=TAG,
            code=1,
        )
        assert type(exc) is ConfigError
        assert "does not recognise model" in str(exc)

    def test_the_model_tag_never_masks_a_transient_error(self, provider, monkeypatch) -> None:
        exc, _ = self._raise(
            provider,
            monkeypatch,
            stdout=api_error(529, "API Error: 529 overloaded"),
            stderr=TAG,
            code=1,
        )
        assert type(exc) is ProviderServerError

    @pytest.mark.parametrize(
        "stderr", ["claude CLI 2.1.500 failed", "prompt is too long: 204291 tokens"]
    )
    def test_free_text_status_codes_must_be_whole_numbers(
        self, provider, monkeypatch, stderr
    ) -> None:
        exc, _ = self._raise(provider, monkeypatch, stderr=stderr, code=1)
        assert not isinstance(exc, RETRYABLE)

    def test_a_whole_status_code_in_free_text_still_counts(self, provider, monkeypatch) -> None:
        exc, _ = self._raise(provider, monkeypatch, stderr="Error: HTTP 503.", code=1)
        assert type(exc) is ProviderServerError


class TestRetryPolicy:
    def test_transient_failure_then_success(self) -> None:
        attempts = {"n": 0}

        def flaky():
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise ProviderServerError("500")
            return "ok"

        cfg = RetryConfig(max_attempts=5, initial_wait_s=0, max_wait_s=0, jitter_s=0)
        assert call_with_retry(flaky, cfg) == "ok"
        assert attempts["n"] == 3

    def test_exhaustion_reraises_the_original(self) -> None:
        cfg = RetryConfig(max_attempts=3, initial_wait_s=0, max_wait_s=0, jitter_s=0)
        with pytest.raises(ProviderServerError):
            call_with_retry(lambda: (_ for _ in ()).throw(ProviderServerError("500")), cfg)

    def test_permanent_failure_is_not_retried(self) -> None:
        attempts = {"n": 0}

        def boom():
            attempts["n"] += 1
            raise ConfigError("bad config")

        cfg = RetryConfig(max_attempts=5, initial_wait_s=0, max_wait_s=0, jitter_s=0)
        with pytest.raises(ConfigError):
            call_with_retry(boom, cfg)
        assert attempts["n"] == 1, "config errors must not be retried"


class TestCostTracker:
    def _usage(self, cost: float, model: str = "claude-sonnet-5") -> Usage:
        return Usage(input_tokens=100, output_tokens=200, cost_usd=cost, model=model)

    def test_accumulates_by_stage_and_model(self) -> None:
        t = CostTracker()
        t.add(self._usage(1.0), stage="bible")
        t.add(self._usage(2.0), stage="chapter")
        t.add(self._usage(0.5, "claude-haiku-4-5-20251001"), stage="chapter")
        assert t.total_usd == pytest.approx(3.5)
        assert t.by_stage["chapter"] == pytest.approx(2.5)
        assert t.by_model["claude-sonnet-5"] == pytest.approx(3.0)
        assert t.calls == 3

    def test_unlimited_by_default(self) -> None:
        t = CostTracker()
        t.add(self._usage(10_000.0))
        t.checkpoint(where="ch_01")  # must not raise
        assert t.remaining_usd is None

    def test_checkpoint_raises_once_over_budget(self) -> None:
        t = CostTracker(max_usd=5.0)
        t.add(self._usage(6.0))
        with pytest.raises(BudgetExceededError, match="ch_07"):
            t.checkpoint(where="ch_07")

    def test_under_budget_passes(self) -> None:
        t = CostTracker(max_usd=5.0)
        t.add(self._usage(4.0))
        t.checkpoint(where="ch_02")
        assert t.remaining_usd == pytest.approx(1.0)

    def test_summary_is_serialisable(self) -> None:
        t = CostTracker(max_usd=5.0)
        t.add(self._usage(1.25), stage="bible")
        assert json.loads(json.dumps(t.summary()))["total_usd"] == 1.25


class TestAnthropicProviderWithoutSDK:
    """The SDK backend's own behaviour is in test_anthropic_sdk.py."""

    def test_missing_sdk_explains_both_fixes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Absent SDK must name the extra AND the no-install alternative."""
        import builtins

        from mnp_story.providers.llm.anthropic_sdk import AnthropicProvider

        real_import = builtins.__import__

        def blocked(name, *args, **kwargs):
            if name == "anthropic":
                raise ImportError("no module named anthropic")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", blocked)
        with pytest.raises(ConfigError) as caught:
            AnthropicProvider()
        assert "mnp-story[anthropic]" in str(caught.value)
        assert "claude_cli" in str(caught.value)


class TestCostEstimation:
    def test_unpriced_model_reads_zero_not_wrong(self) -> None:
        """A wrong number is worse than an obviously missing one."""
        from mnp_story.providers.llm.anthropic_sdk import estimate_cost

        class U:
            input_tokens = 1000
            output_tokens = 1000

        assert estimate_cost("some-unreleased-model", U()) == 0.0

    def test_cache_tiers_are_priced_differently(self) -> None:
        from mnp_story.providers.llm.anthropic_sdk import estimate_cost

        class Fresh:
            input_tokens = 1_000_000
            output_tokens = 0
            cache_creation_input_tokens = 0
            cache_read_input_tokens = 0

        class Cached:
            input_tokens = 0
            output_tokens = 0
            cache_creation_input_tokens = 0
            cache_read_input_tokens = 1_000_000

        fresh = estimate_cost("claude-sonnet-5", Fresh())
        cached = estimate_cost("claude-sonnet-5", Cached())
        assert fresh == pytest.approx(2.0)
        assert cached == pytest.approx(0.20)


class TestPriceTable:
    """The table priced Opus 5 at three times list and had no row for the
    default model, so a default run booked $0 a call and `--max-cost` could
    never trip. Every model the pipeline knows must be priced, at list."""

    def _tokens(self, **counts):
        class U:
            input_tokens = counts.get("input", 0)
            output_tokens = counts.get("output", 0)
            cache_creation_input_tokens = counts.get("write", 0)
            cache_read_input_tokens = counts.get("read", 0)

        return U()

    def test_every_known_model_is_priced(self) -> None:
        from mnp_story.providers.llm.anthropic_sdk import PRICES
        from mnp_story.providers.llm.base import KNOWN_MODELS

        assert set(KNOWN_MODELS) <= set(PRICES), set(KNOWN_MODELS) - set(PRICES)

    @pytest.mark.parametrize(
        ("model", "inp", "out", "read"),
        [
            ("claude-opus-5-5", 4.0, 20.0, 0.20),
            ("claude-opus-5", 5.0, 25.0, 0.50),
            ("claude-sonnet-5", 2.0, 10.0, 0.20),
            ("claude-haiku-4-5", 1.0, 5.0, 0.10),
            ("claude-haiku-4-5-20251001", 1.0, 5.0, 0.10),
            ("claude-fable-5-1", 10.0, 50.0, 0.25),
        ],
    )
    def test_list_rates_per_million_tokens(self, model, inp, out, read) -> None:
        from mnp_story.providers.llm.anthropic_sdk import estimate_cost

        million = 1_000_000
        assert estimate_cost(model, self._tokens(input=million)) == pytest.approx(inp)
        assert estimate_cost(model, self._tokens(output=million)) == pytest.approx(out)
        assert estimate_cost(model, self._tokens(read=million)) == pytest.approx(read)
        assert estimate_cost(model, self._tokens(write=million)) == pytest.approx(inp * 1.25), (
            "five-minute cache writes are 1.25x input"
        )

    def test_the_measured_average_call_prices_at_list(self) -> None:
        """683,219 output tokens over 49 calls, with the run's cache mix."""
        from mnp_story.providers.llm.anthropic_sdk import estimate_cost

        call = self._tokens(output=13_943, write=22_797, read=7_870)
        assert estimate_cost("claude-opus-5-5", call) == pytest.approx(0.394, abs=0.001)


class TestFailedCallsCarryTheirCost:
    """A failure is not free, and the spend has to reach the tracker with it."""

    def test_a_non_success_envelope_reports_what_it_billed(self, provider, monkeypatch) -> None:
        envelope = {
            **ENVELOPE,
            "subtype": "error_max_structured_output_retries",
            "is_error": True,
            "total_cost_usd": 0.42,
        }
        stub_run(monkeypatch, stdout=json.dumps(envelope))
        with pytest.raises(ProviderError) as caught:
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert caught.value.usage.cost_usd == pytest.approx(0.42)

    def test_an_error_exit_with_an_envelope_reports_it_too(self, provider, monkeypatch) -> None:
        stub_run(
            monkeypatch,
            stdout=api_error(529, "overloaded", total_cost_usd=0.05),
            code=1,
        )
        with pytest.raises(ProviderServerError) as caught:
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert caught.value.usage.cost_usd == pytest.approx(0.05)

    def test_a_paid_reply_with_nothing_usable_is_billed(self, provider, monkeypatch) -> None:
        envelope = {**ENVELOPE, "structured_output": None, "result": "prose, not JSON"}
        stub_run(monkeypatch, stdout=json.dumps(envelope))
        with pytest.raises(ProviderBadResponse) as caught:
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert caught.value.usage.cost_usd == pytest.approx(ENVELOPE["total_cost_usd"])
        assert caught.value.usage.output_tokens == 279

    def test_a_timeout_reports_nothing_rather_than_zero(self, provider, monkeypatch) -> None:
        """Unknown is not free: None, so the tracker counts it as unknown."""

        def hang(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, 900)

        monkeypatch.setattr("mnp_story.providers.llm.claude_cli.subprocess.run", hang)
        with pytest.raises(ProviderTimeout) as caught:
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert caught.value.usage is None

    def test_an_envelope_that_says_nothing_about_cost_is_unknown(
        self, provider, monkeypatch
    ) -> None:
        stub_run(monkeypatch, stdout=json.dumps({"subtype": "error_during_execution"}))
        with pytest.raises(ProviderError) as caught:
            provider.complete_json(system="", user="x", schema=SCHEMA, model="m")
        assert caught.value.usage is None
