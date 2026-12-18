"""The claude_cli backend runs every story call isolated, as a plain shell would.

No built-in tool (`--tools ""`; `--allowed-tools` only pre-approved them, and
the model tried 246 tool calls across 528 story calls), no saved session, no
API key to bill instead of the Claude Code login, no Claude Code session
variable, and a system prompt passed in a file, so an npm `claude.cmd` —
which cmd.exe limits to 8,191 characters — can still take the bible call.

Every test stubs the subprocess; nothing here starts `claude`.
"""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from typing import ClassVar

import pytest
from tests.test_schemas import PROMPTED_MODELS

from mnp_core.infra.env import (
    CLAUDE_SESSION_VARS,
    is_claude_session_var,
)
from mnp_core.infra.errors import RETRYABLE, ConfigError, ProviderAuthError, ProviderError
from mnp_story.providers.llm import claude_cli
from mnp_story.providers.llm.claude_cli import ClaudeCLIProvider
from mnp_story.schemas import json_schema_for

MODULE = "mnp_story.providers.llm.claude_cli"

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
    "total_cost_usd": 0.0316065,
    "usage": {"input_tokens": 19, "output_tokens": 279},
    "result": '{"title":"The Hundredfold Hunter"}',
    "structured_output": {"title": "The Hundredfold Hunter"},
}

#: A failed-call envelope in the recorded shape (`test_llm_providers.TOO_OLD`).
FAILED = {
    "type": "result",
    "subtype": "success",
    "is_error": True,
    "terminal_reason": "api_error",
    "total_cost_usd": 0,
    "usage": {"output_tokens": 0},
}


class Recorder:
    """A stand-in for `subprocess.run` that keeps every call, and reads the
    system prompt file while it still exists."""

    def __init__(self, stdout: str = "", code: int = 0, stderr: str = "") -> None:
        self.calls: list[dict] = []
        self.stdout = stdout or json.dumps(ENVELOPE)
        self.code = code
        self.stderr = stderr

    def __call__(self, argv, **kwargs):
        call = {"argv": list(argv), **kwargs}
        if "--append-system-prompt-file" in argv:
            path = Path(argv[argv.index("--append-system-prompt-file") + 1])
            call["system_path"] = path
            call["system_bytes"] = path.read_bytes()
        self.calls.append(call)
        return subprocess.CompletedProcess(
            argv, self.code, stdout=self.stdout, stderr=self.stderr
        )


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    rec = Recorder()
    monkeypatch.setattr(f"{MODULE}.subprocess.run", rec)
    return rec


@pytest.fixture
def which(monkeypatch: pytest.MonkeyPatch):
    """Resolve the binary to `path`, which defaults to a native exe."""

    def install(path: str = r"C:\fake\claude.EXE") -> None:
        monkeypatch.setattr(f"{MODULE}.shutil.which", lambda _: path)

    install()
    return install


@pytest.fixture(autouse=True)
def fresh_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts in a process that has not said the notice yet."""
    monkeypatch.setattr(claude_cli, "_credential_notice_given", False)


def call(provider: ClaudeCLIProvider, *, system: str = "Narrate.", schema=None) -> None:
    provider.complete_json(system=system, user="Write.", schema=schema or SCHEMA, model="m")


class TestToolsAreDisabled:
    @pytest.mark.parametrize("reuse", [False, True])
    @pytest.mark.parametrize("effort", [None, "high"])
    @pytest.mark.parametrize("system", ["", "Narrate."])
    def test_every_call_passes_tools_empty(
        self, which, recorder, reuse, effort, system
    ) -> None:
        """`--tools ""` disables the built-in tools; `--allowed-tools` only
        approves them and must not be what is relied on."""
        provider = ClaudeCLIProvider(reuse_session=reuse, effort=effort)
        call(provider, system=system)
        call(provider, system=system)
        for made in recorder.calls:
            argv = made["argv"]
            assert argv.count("--tools") == 1
            assert argv[argv.index("--tools") + 1] == ""
            assert "--allowed-tools" not in argv
            assert "--allowedTools" not in argv
            assert "--strict-mcp-config" in argv
            # `--tools` takes a list, which only an option (or the end) ends:
            # never a bare value after it.
            rest = argv[argv.index("--tools") + 2 :]
            assert not rest or rest[0].startswith("--")

    def test_the_field_says_what_it_does(self, which) -> None:
        provider = ClaudeCLIProvider()
        assert provider.tools == ""
        assert not hasattr(provider, "allowed_tools")


class TestSessionsAreNotSaved:
    def test_off_by_default_on_every_call(self, which, recorder) -> None:
        provider = ClaudeCLIProvider()
        call(provider)
        call(provider)
        assert all("--no-session-persistence" in c["argv"] for c in recorder.calls)
        assert all("--resume" not in c["argv"] for c in recorder.calls)

    def test_chained_sessions_are_saved_so_they_can_be_resumed(self, which, recorder) -> None:
        """`--no-session-persistence` cannot combine with `--resume`, and the
        first call's session is the one the second resumes."""
        provider = ClaudeCLIProvider(reuse_session=True)
        call(provider)
        call(provider)
        assert all("--no-session-persistence" not in c["argv"] for c in recorder.calls)
        second = recorder.calls[1]["argv"]
        assert second[second.index("--resume") + 1] == ENVELOPE["session_id"]

    def test_a_reply_past_the_timeout_is_read_from_stdout(
        self, which, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """The salvage needs no saved session: home points at an empty folder."""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))

        def expired(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, 900, output=json.dumps(ENVELOPE), stderr="")

        monkeypatch.setattr(f"{MODULE}.subprocess.run", expired)
        result = ClaudeCLIProvider().complete_json(
            system="", user="x", schema=SCHEMA, model="m"
        )
        assert result.data == {"title": "The Hundredfold Hunter"}
        assert list(tmp_path.iterdir()) == []


class TestTheChildEnvironment:
    LEAKS: ClassVar[dict[str, str]] = {
        "ANTHROPIC_API_KEY": "sk-ant-api03-planted-key-value",
        "ANTHROPIC_AUTH_TOKEN": "planted-bearer-token",
        "CLAUDECODE": "1",
        "CLAUDE_CODE_SESSION_ID": "session-xyz",
        "CLAUDE_CODE_MESSAGING_TOKEN": "messaging-token",
        "CLAUDE_CODE_ENTRYPOINT": "cli",
        "CLAUDE_EFFORT": "max",
        "CLAUDE_PID": "4242",
    }
    KEPT: ClassVar[dict[str, str]] = {
        "CLAUDE_BINARY": r"C:\tools\claude.exe",
        "CLAUDE_CODE_OAUTH_TOKEN": "the-login-itself",
        "CLAUDE_CODE_GIT_BASH_PATH": r"C:\Git\bin\bash.exe",
        "MNP_SOMETHING_ELSE": "kept",
    }

    def test_nothing_that_bills_or_nests_reaches_claude(
        self, which, recorder, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name, value in {**self.LEAKS, **self.KEPT}.items():
            monkeypatch.setenv(name, value)
        call(ClaudeCLIProvider())
        env = recorder.calls[0]["env"]
        assert env is not None, "the child must not inherit os.environ wholesale"
        upper = {k.upper(): v for k, v in env.items()}
        for name in self.LEAKS:
            assert name not in upper, name
        for name, value in self.KEPT.items():
            assert upper[name] == value
        assert "PATH" in upper

    def test_names_are_matched_whatever_their_case(self) -> None:
        source = {
            "anthropic_api_key": "x",
            "Anthropic_Auth_Token": "y",
            "claudecode": "1",
            "claude_code_session_id": "s",
            "Path": "p",
        }
        assert claude_cli.child_env(source) == {"Path": "p"}

    def test_the_rule_is_mnp_cores_and_the_webs_too(self) -> None:
        """One rule for both places a `claude` is started from."""
        from mnp_web import programs

        names = [
            *CLAUDE_SESSION_VARS,
            "CLAUDE_CODE_OAUTH_TOKEN",
            "CLAUDE_CODE_USE_BEDROCK",
            "CLAUDE_CODE_USE_GATEWAY",
            "CLAUDE_CODE_SESSION_ID",
            "CLAUDE_CODE_MESSAGING_TOKEN",
            "CLAUDE_BINARY",
            "PATH",
            "claudecode",
        ]
        for name in names:
            assert programs._is_dropped(name) == is_claude_session_var(name), name
        # The web's own extra stays the web's.
        assert programs._is_dropped("FORCE_COLOR")
        assert not is_claude_session_var("FORCE_COLOR")
        assert not is_claude_session_var("CLAUDE_BINARY")
        assert not is_claude_session_var("CLAUDE_CODE_OAUTH_TOKEN")


class TestTheUnusedKeyNotice:
    def test_said_once_per_process_and_only_by_name(
        self, which, recorder, monkeypatch: pytest.MonkeyPatch, caplog, capsys
    ) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-planted-key-value")
        monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
        with caplog.at_level(logging.WARNING, logger=MODULE):
            provider = ClaudeCLIProvider()
            call(provider)
            call(provider)
            call(ClaudeCLIProvider())
        notices = [r for r in caplog.records if "does not use" in r.getMessage()]
        assert len(notices) == 1
        text = notices[0].getMessage()
        assert text == (
            "ANTHROPIC_API_KEY is set but the claude_cli backend does not use it: it "
            "bills your Claude Code login. Use --provider anthropic to bill the Claude "
            "API instead."
        )
        assert "planted" not in caplog.text
        assert capsys.readouterr().out == "", "a notice on stdout would break --json"

    def test_both_named_when_both_are_set(self, caplog) -> None:
        with caplog.at_level(logging.WARNING, logger=MODULE):
            claude_cli.note_unused_credentials(
                {"ANTHROPIC_API_KEY": "a", "ANTHROPIC_AUTH_TOKEN": "b"}
            )
        assert "ANTHROPIC_API_KEY and ANTHROPIC_AUTH_TOKEN are set" in caplog.text
        assert "does not use them" in caplog.text

    def test_silent_without_a_key(self, which, recorder, monkeypatch, caplog) -> None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
        with caplog.at_level(logging.DEBUG, logger=MODULE):
            call(ClaudeCLIProvider())
        assert "does not use" not in caplog.text

    def test_an_empty_key_is_not_one(self, caplog) -> None:
        with caplog.at_level(logging.WARNING, logger=MODULE):
            claude_cli.note_unused_credentials({"ANTHROPIC_API_KEY": ""})
        assert "does not use" not in caplog.text


class TestTheSystemPromptFile:
    def test_written_in_the_sandbox_exactly_and_gone_after(self, which, recorder) -> None:
        system = "Line one — “quoted”.\nLine two.\n"
        call(ClaudeCLIProvider(), system=system)
        made = recorder.calls[0]
        path = made["system_path"]
        assert made["system_bytes"] == system.encode("utf-8"), "no CRLF, no BOM"
        assert path.parent == Path(made["cwd"])
        assert path.name.lower() != "claude.md"
        assert not path.exists(), "the sandbox goes with the call"
        assert system not in made["argv"]

    def test_a_long_system_prompt_stays_off_the_command_line(self, which, recorder) -> None:
        """The bible's ~9.9k-character system prompt failed through cmd.exe."""
        call(ClaudeCLIProvider(), system="x" * 20_000)
        assert len(subprocess.list2cmdline(recorder.calls[0]["argv"])) < 2_000


class TestAnNpmShim:
    @pytest.fixture
    def shim(self, which, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(claude_cli, "_ON_WINDOWS", True)
        path = r"C:\Users\someone\AppData\Roaming\npm\claude.CMD"
        which(path)
        return path

    def test_takes_a_long_system_prompt(self, shim, recorder) -> None:
        call(ClaudeCLIProvider(), system="x" * 20_000)
        assert recorder.calls[0]["argv"][0] == shim

    @pytest.mark.parametrize("model", PROMPTED_MODELS, ids=lambda m: m.__name__)
    def test_every_prompted_schema_fits_cmd_exe(
        self, which, monkeypatch, recorder, model
    ) -> None:
        """Measured with a long install path and the longest options: each
        pass's command line, built as the pass builds its schema."""
        monkeypatch.setattr(claude_cli, "_ON_WINDOWS", True)
        which("C:\\" + "deep\\" * 45 + "claude.cmd")
        provider = ClaudeCLIProvider(effort="xhigh")
        provider.complete_json(
            system="Narrate.",
            user="Write.",
            schema=json_schema_for(model),
            model="claude-opus-5-5",
        )
        argv = recorder.calls[0]["argv"]
        assert claude_cli.shim_problem(argv) is None
        assert len(subprocess.list2cmdline(argv)) <= claude_cli.CMD_LINE_LIMIT

    def test_a_command_line_past_the_limit_is_refused_before_the_call(
        self, shim, recorder
    ) -> None:
        big = {**SCHEMA, "description": "y" * 9_000}
        with pytest.raises(ConfigError) as caught:
            call(ClaudeCLIProvider(), schema=big)
        message = str(caught.value)
        assert "CLAUDE_BINARY" in message and "claude.exe" in message
        assert "8,191" in message
        assert recorder.calls == []

    def test_a_character_cmd_exe_acts_on_is_refused(self, shim, recorder) -> None:
        risky = {**SCHEMA, "description": "this & that"}
        with pytest.raises(ConfigError, match=r"cmd\.exe would act on"):
            call(ClaudeCLIProvider(), schema=risky)
        assert recorder.calls == []

    def test_a_native_exe_is_never_judged(self, which, monkeypatch, recorder) -> None:
        monkeypatch.setattr(claude_cli, "_ON_WINDOWS", True)
        big = {**SCHEMA, "description": "y & " * 3_000}
        call(ClaudeCLIProvider(), schema=big)
        assert len(recorder.calls) == 1

    def test_off_windows_a_cmd_name_is_just_a_name(self, which, monkeypatch) -> None:
        monkeypatch.setattr(claude_cli, "_ON_WINDOWS", False)
        assert claude_cli.shim_problem(["claude.cmd", "y" * 10_000]) is None


class TestAMissingLogin:
    """No recorded envelope of an auth failure exists. The wording matched is
    the installed CLI's own; the envelope shape is the recorded failed one."""

    def _raise(self, monkeypatch, *, stdout: str, code: int = 1) -> Exception:
        monkeypatch.setattr(f"{MODULE}.subprocess.run", Recorder(stdout=stdout, code=code))
        with pytest.raises(Exception) as caught:
            call(ClaudeCLIProvider())
        return caught.value

    @pytest.mark.parametrize(
        "text",
        [
            "Not logged in · Please run /login",
            "Invalid API key · Fix external API key",
            "Failed to authenticate. API Error: authentication failed",
        ],
    )
    @pytest.mark.parametrize("code", [0, 1])
    def test_says_how_to_log_in_or_switch(self, which, monkeypatch, text, code) -> None:
        exc = self._raise(monkeypatch, stdout=json.dumps({**FAILED, "result": text}), code=code)
        assert type(exc) is ProviderAuthError
        assert not isinstance(exc, RETRYABLE)
        assert "run `claude`" in str(exc)
        assert "--provider anthropic" in str(exc)
        assert text in str(exc)

    @pytest.mark.parametrize("status", [401, 403])
    def test_an_auth_status_says_it_too(self, which, monkeypatch, status) -> None:
        stdout = json.dumps({**FAILED, "api_error_status": status, "result": "API Error"})
        exc = self._raise(monkeypatch, stdout=stdout)
        assert type(exc) is ProviderAuthError
        assert "--provider anthropic" in str(exc)

    def test_a_status_still_decides(self, which, monkeypatch) -> None:
        """A permanent 400 that mentions a login stays the 400 it is."""
        stdout = json.dumps({**FAILED, "api_error_status": 400, "result": "not logged in?"})
        exc = self._raise(monkeypatch, stdout=stdout)
        assert type(exc) is ProviderError

    def test_without_an_envelope_too(self, which, monkeypatch) -> None:
        monkeypatch.setattr(
            f"{MODULE}.subprocess.run",
            lambda argv, **kw: subprocess.CompletedProcess(
                argv, 1, stdout="", stderr="Not logged in · Please run /login"
            ),
        )
        with pytest.raises(ProviderAuthError, match="--provider anthropic"):
            call(ClaudeCLIProvider())
