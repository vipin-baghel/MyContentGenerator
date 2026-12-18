"""What reaches a `claude` child, what a refused call is charged, and what
`providers --json` says of credentials.

* The session-variable rule is a denylist: the operator's `CLAUDE_CODE_*`
  routing settings (Bedrock, Vertex, a gateway, a proxy) reach `claude`, and
  only what a running session hands its children is dropped — for the
  `claude_cli` backend and for the web's children alike.
* `ANTHROPIC_BASE_URL` is the `anthropic` backend's, like its key: a gateway
  set for the key must never receive the Claude Code login's credentials.
* An npm shim whose path, or the temp folder's, cmd.exe would mangle is
  refused when the backend is built — by the free pre-flight and `providers
  --json` — not after the run was confirmed.
* A failure that certainly reached no model is a known $0, never a whole
  assumed call against `--max-cost`; a failure that may have is still assumed.

Nothing here starts `claude` or opens a connection.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.env import CLAUDE_SESSION_VARS, is_claude_session_var
from mnp_core.infra.errors import (
    ConfigError,
    ProviderAuthError,
    ProviderError,
    ProviderServerError,
    ProviderTimeout,
)
from mnp_core.infra.retry import RetryConfig
from mnp_story.generate import call_counted
from mnp_story.providers.llm import anthropic_sdk, claude_cli, readiness
from mnp_story.providers.llm.claude_cli import ClaudeCLIProvider

MODULE = "mnp_story.providers.llm.claude_cli"
SCHEMA = {"type": "object", "properties": {"title": {"type": "string"}}}
NATIVE = r"C:\fake\claude.EXE"
SHIM = r"C:\Users\someone\AppData\Roaming\npm\claude.cmd"

#: The operator's configuration in the `CLAUDE_CODE_*` namespace, as the
#: installed `claude` reads it. An allowlist of fourteen once stripped every
#: name here it did not list.
ROUTING = {
    "CLAUDE_CODE_USE_BEDROCK": "1",
    "CLAUDE_CODE_USE_VERTEX": "1",
    "CLAUDE_CODE_USE_FOUNDRY": "1",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS": "1",
    "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD": "1",
    "CLAUDE_CODE_USE_GATEWAY": "1",
    "CLAUDE_CODE_SKIP_BEDROCK_AUTH": "1",
    "CLAUDE_CODE_OAUTH_TOKEN": "the-login-itself",
    "CLAUDE_CODE_CLIENT_CERT": r"C:\certs\me.pem",
    "CLAUDE_CODE_GIT_BASH_PATH": r"C:\Git\bin\bash.exe",
    "CLAUDE_CODE_PROXY_RESOLVES_HOSTS": "1",
    "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "64000",
    "CLAUDE_BINARY": NATIVE,
    "HTTPS_PROXY": "http://proxy.example:8080",
}

#: What the installed `claude` sets for a child process it starts — read from
#: the binary — and what an IDE extension sets for the session it hosts.
SESSION = {
    "CLAUDECODE": "1",
    "CLAUDE_CODE_SESSION_ID": "session-xyz",
    "CLAUDE_CODE_CHILD_SESSION": "1",
    "CLAUDE_CODE_SESSION_ATTENDED": "1",
    "CLAUDE_PID": "4242",
    "CLAUDE_EFFORT": "max",
    "CLAUDE_AGENT_SDK_VERSION": "0.9.0",
    "CLAUDE_CODE_ENTRYPOINT": "claude-vscode",
    "CLAUDE_CODE_SSE_PORT": "52000",
    "CLAUDE_CODE_EXECPATH": r"C:\ext\claude.exe",
    "CLAUDE_CODE_MESSAGING_SOCKET": r"\\.\pipe\claude-x",
    "CLAUDE_CODE_MESSAGING_TOKEN": "messaging-token",
    "CLAUDE_CODE_EMIT_STARTUP_TIMING": "1",
    "CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING": "1",
    "CLAUDE_CODE_ENABLE_TASKS": "1",
    "CLAUDE_CODE_QUESTION_PREVIEW_FORMAT": "markdown",
}


@pytest.fixture(autouse=True)
def fresh_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_cli, "_credential_notice_given", False)


@pytest.fixture
def which(monkeypatch: pytest.MonkeyPatch):
    def install(path: str = NATIVE) -> None:
        monkeypatch.setattr(f"{MODULE}.shutil.which", lambda _: path)

    install()
    return install


def run_returning(monkeypatch, *, stdout: str = "", stderr: str = "", code: int = 1) -> list:
    calls: list = []

    def fake(argv, **kwargs):
        calls.append({"argv": list(argv), **kwargs})
        return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(f"{MODULE}.subprocess.run", fake)
    return calls


def call(provider: ClaudeCLIProvider) -> None:
    provider.complete_json(system="Narrate.", user="Write.", schema=SCHEMA, model="m")


# -- 1. the session-variable rule is a denylist ------------------------------------


class TestRoutingSurvivesSessionGoes:
    def test_the_claude_cli_child(self, which, monkeypatch) -> None:
        for name, value in {**ROUTING, **SESSION}.items():
            monkeypatch.setenv(name, value)
        calls = run_returning(
            monkeypatch,
            code=0,
            stdout=json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "total_cost_usd": 0.01,
                    "usage": {},
                    "structured_output": {"title": "t"},
                }
            ),
        )
        call(ClaudeCLIProvider())
        upper = {k.upper(): v for k, v in calls[0]["env"].items()}
        for name, value in ROUTING.items():
            assert upper.get(name) == value, f"{name} is the operator's, and must reach claude"
        for name in SESSION:
            assert name not in upper, f"{name} ties the child to another session"

    def test_the_webs_children(self) -> None:
        from mnp_web import programs

        env, removed = programs.child_env({**ROUTING, **SESSION, "PATH": "p"})
        for name, value in ROUTING.items():
            assert env.get(name) == value, name
            assert name not in removed
        for name in SESSION:
            assert name not in env and name in removed, name

    @pytest.mark.parametrize("name", sorted(ROUTING))
    def test_no_routing_name_is_a_session_variable(self, name) -> None:
        assert not is_claude_session_var(name)
        assert not is_claude_session_var(name.lower())

    @pytest.mark.parametrize("name", sorted({*SESSION, *CLAUDE_SESSION_VARS}))
    def test_every_session_name_is_one_whatever_its_case(self, name) -> None:
        assert is_claude_session_var(name)
        assert is_claude_session_var(name.lower())

    def test_an_unknown_claude_code_name_is_kept(self) -> None:
        """A setting a later `claude` adds is configuration until shown otherwise."""
        assert not is_claude_session_var("CLAUDE_CODE_SOME_FUTURE_SETTING")

    def test_the_web_drops_only_its_own_extra_besides(self) -> None:
        from mnp_web import programs

        for name in [*ROUTING, *SESSION, "FORCE_COLOR", "PATH"]:
            expected = name == "FORCE_COLOR" or is_claude_session_var(name)
            assert programs._is_dropped(name) == expected, name


# -- 2. ANTHROPIC_BASE_URL is the anthropic backend's ------------------------------


class TestTheBaseURLIsWithheld:
    def test_never_reaches_claude(self, which, monkeypatch) -> None:
        monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.example/v1")
        calls = run_returning(monkeypatch, stderr="boom")
        with pytest.raises(ProviderError):
            call(ClaudeCLIProvider())
        assert "ANTHROPIC_BASE_URL" not in {k.upper() for k in calls[0]["env"]}

    def test_whatever_its_case(self) -> None:
        source = {"anthropic_base_url": "https://g", "Path": "p"}
        assert claude_cli.child_env(source) == {"Path": "p"}

    def test_the_notice_names_it(self, caplog) -> None:
        with caplog.at_level(logging.WARNING, logger=MODULE):
            claude_cli.note_unused_credentials({"ANTHROPIC_BASE_URL": "https://g"})
        text = caplog.text
        assert "ANTHROPIC_BASE_URL is set but the claude_cli backend does not use it" in text
        assert "https://g" not in text

    def test_named_with_the_key_in_one_notice(self, caplog) -> None:
        with caplog.at_level(logging.WARNING, logger=MODULE):
            claude_cli.note_unused_credentials(
                {"ANTHROPIC_API_KEY": "a", "ANTHROPIC_BASE_URL": "b"}
            )
            claude_cli.note_unused_credentials({"ANTHROPIC_AUTH_TOKEN": "c"})
        notices = [r for r in caplog.records if "does not use" in r.getMessage()]
        assert len(notices) == 1
        assert "ANTHROPIC_API_KEY and ANTHROPIC_BASE_URL are set" in notices[0].getMessage()


# -- 3. a shim cmd.exe would mangle is refused for free ----------------------------


class TestAShimIsJudgedWhenBuilt:
    @pytest.fixture
    def windows(self, monkeypatch) -> None:
        monkeypatch.setattr(claude_cli, "_ON_WINDOWS", True)

    def test_a_binary_path_cmd_exe_acts_on(self, windows, which, monkeypatch) -> None:
        which(r"C:\Tools & Things\npm\claude.cmd")
        calls = run_returning(monkeypatch)
        with pytest.raises(ConfigError, match=r"its path holds '&'.*CLAUDE_BINARY"):
            ClaudeCLIProvider()
        assert calls == []

    def test_a_temp_folder_cmd_exe_acts_on(self, windows, which, monkeypatch) -> None:
        which(SHIM)
        monkeypatch.setattr(f"{MODULE}.tempfile.gettempdir", lambda: r"C:\Users\a%b\Temp")
        with pytest.raises(ConfigError, match=r"temp folder's path holds '%'"):
            ClaudeCLIProvider()

    def test_a_clean_shim_builds(self, windows, which, monkeypatch) -> None:
        which(SHIM)
        monkeypatch.setattr(f"{MODULE}.tempfile.gettempdir", lambda: r"C:\Temp")
        ClaudeCLIProvider()

    def test_a_native_exe_is_never_judged(self, windows, which, monkeypatch) -> None:
        which(r"C:\Tools & Things\claude.exe")
        monkeypatch.setattr(f"{MODULE}.tempfile.gettempdir", lambda: r"C:\a%b")
        ClaudeCLIProvider()

    def test_readiness_says_it_in_its_own_words(self, windows, which, monkeypatch) -> None:
        which(SHIM)
        monkeypatch.setattr(f"{MODULE}.tempfile.gettempdir", lambda: r"C:\a!b\Temp")
        entry = readiness.readiness("claude_cli")
        assert entry["ready"] is False
        assert "cmd.exe" in entry["detail"] and "CLAUDE_BINARY" in entry["detail"]
        assert r"C:\a!b" not in entry["detail"]

    def test_the_free_pre_flight_refuses_it(self, windows, which, monkeypatch) -> None:
        """`generate --dry-run` builds the backend the run would use."""
        which(SHIM)
        monkeypatch.setattr(f"{MODULE}.tempfile.gettempdir", lambda: r"C:\a^b")
        from mnp_story.providers.llm import base

        factory = base._REGISTRY["claude_cli"]
        with pytest.raises(ConfigError, match=r"cmd.exe"):
            factory()


# -- 4. a failure that reached no model costs nothing ------------------------------


ASSUMED = 1.45  # a chapter's measured price


def booked(provider_call) -> CostTracker:
    costs = CostTracker(assume=lambda stage: ASSUMED)
    once = RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0)
    with pytest.raises(ProviderError):
        call_counted(provider_call, costs=costs, stage="chapter", retry=once)
    return costs


class TestClaudeCLIFailuresBeforeTheModel:
    @pytest.mark.parametrize(
        "stderr",
        [
            "Not logged in · Please run /login",
            "error: unknown option '--tools'",
            "error: option '--effort <level>' argument 'xhigh' is invalid.",
            "error: too many arguments",
            "'node' is not recognized as an internal or external command,",
        ],
    )
    def test_without_an_envelope(self, which, monkeypatch, stderr) -> None:
        run_returning(monkeypatch, stderr=stderr)
        provider = ClaudeCLIProvider()
        with pytest.raises(ProviderError) as caught:
            call(provider)
        usage = caught.value.usage
        assert usage is not None and usage.cost_usd == 0 and not usage.partial
        costs = booked(lambda: call(provider))
        assert costs.assumed_usd == 0 and costs.unknown_cost_calls == 0
        assert costs.failed_calls == 1

    @pytest.mark.parametrize(
        "result",
        [
            "Not logged in · Please run /login",
            "Claude AI usage limit reached|1760000000",
            "You've hit your limit · resets 3pm",
        ],
    )
    def test_an_envelope_that_reports_no_cost(self, which, monkeypatch, result) -> None:
        envelope = {"type": "result", "subtype": "success", "is_error": True, "result": result}
        run_returning(monkeypatch, stdout=json.dumps(envelope))
        provider = ClaudeCLIProvider()
        costs = booked(lambda: call(provider))
        assert costs.assumed_usd == 0 and costs.unknown_cost_calls == 0

    def test_an_auth_status_envelope_with_no_cost(self, which, monkeypatch) -> None:
        envelope = {
            "type": "result",
            "is_error": True,
            "api_error_status": 401,
            "result": "API Error",
        }
        run_returning(monkeypatch, stdout=json.dumps(envelope))
        with pytest.raises(ProviderAuthError) as caught:
            call(ClaudeCLIProvider())
        assert caught.value.usage is not None and caught.value.usage.cost_usd == 0

    def test_a_reported_cost_is_never_replaced(self, which, monkeypatch) -> None:
        envelope = {
            "type": "result",
            "subtype": "success",
            "is_error": True,
            "result": "usage limit reached",
            "total_cost_usd": 0.42,
            "usage": {},
        }
        run_returning(monkeypatch, stdout=json.dumps(envelope))
        with pytest.raises(ProviderError) as caught:
            call(ClaudeCLIProvider())
        assert caught.value.usage.cost_usd == pytest.approx(0.42)

    @pytest.mark.parametrize(
        "stderr",
        [
            "Segmentation fault",
            "Error: something broke\n    at main (cli.js:1:1)",
            "socket hang up",
            "panic: error: unknown option '--x'",  # not the parser's own line
        ],
    )
    def test_anything_else_is_still_unknown(self, which, monkeypatch, stderr) -> None:
        run_returning(monkeypatch, stderr=stderr)
        provider = ClaudeCLIProvider()
        with pytest.raises(ProviderError) as caught:
            call(provider)
        assert caught.value.usage is None
        costs = booked(lambda: call(provider))
        assert costs.assumed_usd == pytest.approx(ASSUMED)
        assert costs.unknown_cost_calls == 1

    def test_an_envelope_saying_nothing_is_still_unknown(self, which, monkeypatch) -> None:
        run_returning(monkeypatch, stdout=json.dumps({"subtype": "error_during_execution"}))
        with pytest.raises(ProviderError) as caught:
            call(ClaudeCLIProvider())
        assert caught.value.usage is None

    def test_a_timeout_is_still_unknown(self, which, monkeypatch) -> None:
        def hang(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, 900)

        monkeypatch.setattr(f"{MODULE}.subprocess.run", hang)
        with pytest.raises(ProviderTimeout) as caught:
            call(ClaudeCLIProvider())
        assert caught.value.usage is None

    def test_a_binary_that_will_not_start_is_never_booked(self, which, monkeypatch) -> None:
        def missing(argv, **kwargs):
            raise FileNotFoundError(2, "No such file", argv[0])

        monkeypatch.setattr(f"{MODULE}.subprocess.run", missing)
        provider = ClaudeCLIProvider()
        costs = CostTracker(assume=lambda stage: ASSUMED)
        with pytest.raises(ConfigError):
            call_counted(lambda: call(provider), costs=costs, stage="chapter")
        assert costs.calls == 0 and costs.assumed_usd == 0


def _httpx_error(name: str) -> BaseException:
    """An exception shaped like the SDK's HTTP library's own class."""
    return type(name, (Exception,), {"__module__": "httpx2"})("recorded")


class TestAnthropicConnectionsNeverMade:
    @pytest.mark.parametrize(
        "name", ["ConnectError", "ConnectTimeout", "PoolTimeout", "ProxyError"]
    )
    def test_a_connection_never_made_is_recognised(self, name) -> None:
        wrapper = RuntimeError("Connection error.")
        wrapper.__cause__ = _httpx_error(name)
        assert anthropic_sdk._never_sent(wrapper)

    @pytest.mark.parametrize(
        "name", ["ReadError", "ReadTimeout", "RemoteProtocolError", "WriteError"]
    )
    def test_one_that_may_have_been_sent_is_not(self, name) -> None:
        wrapper = RuntimeError("Connection error.")
        wrapper.__cause__ = _httpx_error(name)
        assert not anthropic_sdk._never_sent(wrapper)

    def test_a_like_named_class_from_elsewhere_is_not(self) -> None:
        wrapper = RuntimeError("Connection error.")
        wrapper.__cause__ = type("ConnectError", (Exception,), {"__module__": "mylib"})()
        assert not anthropic_sdk._never_sent(wrapper)
        assert not anthropic_sdk._never_sent(RuntimeError("no cause"))

    def test_classified_as_a_known_zero(self) -> None:
        sdk = type(sys)("fake_anthropic")

        class AnthropicError(Exception):
            pass

        class APIConnectionError(AnthropicError):
            pass

        class APITimeoutError(APIConnectionError):
            pass

        for cls in (AnthropicError, APIConnectionError, APITimeoutError):
            setattr(sdk, cls.__name__, cls)
        provider = object.__new__(anthropic_sdk.AnthropicProvider)
        provider._sdk = sdk

        def wrapped(cls, cause):
            exc = cls("Connection error.")
            exc.__cause__ = cause
            return exc

        refused = provider._classify(
            wrapped(APIConnectionError, _httpx_error("ConnectError")), model="m"
        )
        assert isinstance(refused, ProviderServerError)
        assert refused.usage is not None and refused.usage.cost_usd == 0
        connect = provider._classify(
            wrapped(APITimeoutError, _httpx_error("ConnectTimeout")), model="m"
        )
        assert isinstance(connect, ProviderTimeout) and connect.usage.cost_usd == 0
        dropped = provider._classify(
            wrapped(APIConnectionError, _httpx_error("RemoteProtocolError")), model="m"
        )
        assert dropped.usage is None
        read = provider._classify(
            wrapped(APITimeoutError, _httpx_error("ReadTimeout")), model="m"
        )
        assert read.usage is None


# -- 5. providers --json says what each backend does with credentials --------------


class TestTheCredentialsSentence:
    def test_claude_cli_names_everything_it_withholds(self, which) -> None:
        entry = readiness.readiness("claude_cli")
        sentence = entry["credentials"]
        for name in claude_cli.WITHHELD:
            assert name in sentence
        assert "ANTHROPIC_BASE_URL" in claude_cli.WITHHELD
        assert "Claude Code login" in sentence
        assert "anthropic backend" in sentence

    def test_the_sentence_follows_the_list(self, which, monkeypatch) -> None:
        monkeypatch.setattr(claude_cli, "WITHHELD", ("ONE_VAR", "TWO_VAR"))
        assert "ONE_VAR or TWO_VAR" in readiness.readiness("claude_cli")["credentials"]

    def test_said_even_when_the_backend_is_not_ready(self, monkeypatch) -> None:
        monkeypatch.setattr(f"{MODULE}.shutil.which", lambda _: None)
        entry = readiness.readiness("claude_cli")
        assert entry["ready"] is False and entry["credentials"]

    def test_in_the_payload_beside_every_earlier_key(self, which, monkeypatch) -> None:
        from mnp_story.cli import app

        monkeypatch.setitem(sys.modules, "anthropic", None)  # not installed
        result = CliRunner().invoke(app, ["providers", "--json"])
        assert result.exit_code == 0, result.output
        found = {e["name"]: e for e in json.loads(result.stdout)["providers"]}
        for entry in found.values():
            assert {
                "name",
                "label",
                "bills",
                "default",
                "enabled",
                "ready",
                "detail",
                "credentials",
            } <= set(entry)
        assert found["claude_cli"]["credentials"] == claude_cli.credentials_note()
        assert "Claude Code login" in found["anthropic"]["credentials"]
