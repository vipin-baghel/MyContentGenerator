"""The antigravity_cli backend: agy driven as claude_cli is, from recorded
replies only (tests/fixtures/agy/, captured from agy 1.3.3). No test starts
agy: `subprocess.run` and the binary lookup are replaced."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from pathlib import Path

import pytest

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import (
    ConfigError,
    ProviderAuthError,
    ProviderBadResponse,
    ProviderError,
    ProviderRateLimit,
    ProviderServerError,
    ProviderTimeout,
)
from mnp_story.providers.llm import antigravity_cli as agy
from mnp_story.providers.llm.base import get_provider, unknown_models

FIXTURES = Path(__file__).parent / "fixtures" / "agy"
SCHEMA = {"type": "object", "properties": {"tools": {"type": "array"}}, "required": ["tools"]}


class Recorder:
    """Stands in for `subprocess.run`: keeps what each call was given (and the
    sandbox files as they stood), and answers with a recorded reply."""

    def __init__(self, stdout: str = "", stderr: str = "", code: int = 0) -> None:
        self.stdout, self.stderr, self.code = stdout, stderr, code
        self.calls: list[dict] = []

    def __call__(self, argv, **kw):
        sandbox = Path(kw["cwd"])
        self.calls.append(
            {
                "argv": list(argv),
                "input": kw["input"],
                "env": dict(kw["env"]),
                "agent": (sandbox / agy.AGENT_FILE).read_text(encoding="utf-8"),
                "schema": json.loads((sandbox / agy.SCHEMA_FILE).read_text(encoding="utf-8")),
            }
        )
        return subprocess.CompletedProcess(
            argv, self.code, stdout=self.stdout, stderr=self.stderr
        )


@pytest.fixture
def fake_agy(monkeypatch):
    monkeypatch.setattr(agy.shutil, "which", lambda name: f"C:/bin/{name}.exe")
    monkeypatch.setattr(agy, "_credential_notice_given", False)

    def install(stdout: str = "", stderr: str = "", code: int = 0) -> Recorder:
        recorder = Recorder(stdout, stderr, code)
        monkeypatch.setattr(agy.subprocess, "run", recorder)
        return recorder

    return install


def call(provider=None, **kw):
    provider = provider or agy.AntigravityCLIProvider(timeout_s=120)
    return provider.complete_json(
        system=kw.get("system", "Write the scene."),
        user=kw.get("user", "The prompt."),
        schema=SCHEMA,
        model=kw.get("model", agy.DEFAULT_MODEL),
    )


OK = (FIXTURES / "stream_structured_ok.jsonl").read_text(encoding="utf-8")


class TestTheCall:
    def test_the_command_line(self, fake_agy) -> None:
        recorder = fake_agy(OK)
        call()
        argv = recorder.calls[0]["argv"]
        assert argv[0].endswith("agy.exe")
        joined = " ".join(argv[1:])
        for part in (
            "--input-format stream-json",
            "--output-format stream-json",
            f"--json-schema {agy.SCHEMA_FILE}",
            f"--agent {agy.AGENT_NAME}",
            f"--model {agy.DEFAULT_MODEL}",
            "--sandbox",
            "--disable-slash-commands",
            "--print-timeout 120s",
        ):
            assert part in joined
        # The prompt is the stdin message: `-p` is given an empty value, last.
        assert argv[-2:] == ["-p", ""]
        assert "--effort" not in argv, "nothing pinned: the model id carries its level"

    def test_effort_is_passed_when_given(self, fake_agy) -> None:
        recorder = fake_agy(OK)
        call(agy.AntigravityCLIProvider(effort="xhigh"))
        argv = recorder.calls[0]["argv"]
        assert argv[argv.index("--effort") + 1] == "xhigh"

    def test_a_bad_effort_is_refused_when_built(self, fake_agy) -> None:
        with pytest.raises(ConfigError, match="effort must be one of"):
            agy.AntigravityCLIProvider(effort="extreme")

    def test_the_agent_has_no_tool_but_finish_and_the_system_prompt_is_its_body(
        self, fake_agy
    ) -> None:
        recorder = fake_agy(OK)
        call(system="# Rules\nWrite one scene.\n# More\nNo ending.")
        doc = recorder.calls[0]["agent"]
        front, body = doc.split("---\n", 2)[1:]
        assert "excludeDefaultComponents: true" in front
        assert "tools: [finish]" in front
        assert f"name: {agy.AGENT_NAME}" in front
        # One H1, the agent's; the prompt's own headings demoted, words unchanged.
        assert re.findall(r"(?m)^# ", body) == ["# "]
        assert "## Rules\nWrite one scene.\n## More\nNo ending." in body

    def test_the_prompt_goes_on_stdin_and_the_schema_in_a_file(self, fake_agy) -> None:
        recorder = fake_agy(OK)
        call(user="Écris la scène — " + "x" * 50_000)
        sent = json.loads(recorder.calls[0]["input"])
        assert sent["event"] == "user"
        assert sent["message"]["role"] == "user"
        assert sent["message"]["content"].startswith("Écris la scène — ")
        assert len(sent["message"]["content"]) > 50_000, "never on the command line"
        assert recorder.calls[0]["schema"] == SCHEMA

    def test_the_api_keys_agy_would_run_on_are_withheld(
        self, fake_agy, monkeypatch, caplog
    ) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "g-secret-NEVER-SENT")
        monkeypatch.setenv("GOOGLE_API_KEY", "goog-secret-NEVER-SENT")
        monkeypatch.setenv("SOME_OTHER", "kept")
        recorder = fake_agy(OK)
        with caplog.at_level(logging.WARNING, logger=agy.log.name):
            call()
            call()
        env = recorder.calls[0]["env"]
        assert "GEMINI_API_KEY" not in env and "GOOGLE_API_KEY" not in env
        assert env.get("SOME_OTHER") == "kept"
        notices = [r for r in caplog.records if "does not use" in r.getMessage()]
        assert len(notices) == 1, "said once per process"
        assert "NEVER-SENT" not in notices[0].getMessage()

    def test_a_missing_binary_is_config(self, monkeypatch) -> None:
        monkeypatch.setattr(agy.shutil, "which", lambda name: None)
        with pytest.raises(ConfigError, match=r"agy .*not found.*ANTIGRAVITY_BINARY"):
            agy.AntigravityCLIProvider()

    def test_antigravity_binary_points_at_it(self, fake_agy, monkeypatch) -> None:
        monkeypatch.setenv("ANTIGRAVITY_BINARY", "D:/tools/agy-nightly")
        recorder = fake_agy(OK)
        call()
        assert recorder.calls[0]["argv"][0] == "C:/bin/D:/tools/agy-nightly.exe"


class TestTheReply:
    def test_a_recorded_structured_reply(self, fake_agy) -> None:
        fake_agy(OK)
        result = call()
        assert result.data == {"tools": ["manage_task", "finish"]}
        usage = result.usage
        assert usage.input_tokens == 836
        assert usage.output_tokens == 187 + 150, "thinking counted as output"
        assert usage.model == "gemini-3.8-flash-low", "the model agy says it used"
        # Tokens, no dollars: booked as of unknown cost, never as free.
        assert usage.cost_usd == 0.0 and usage.partial is True

    def test_the_ceiling_assumes_a_price_for_it(self, fake_agy) -> None:
        fake_agy(OK)
        tracker = CostTracker(max_usd=1.0)
        tracker.assume = lambda stage: 0.75
        tracker.add(call().usage, stage="chapter")
        assert tracker.total_usd == 0.0
        assert tracker.assumed_usd == pytest.approx(0.75)
        assert tracker.unknown_cost_calls == 1
        tracker.add(call().usage, stage="chapter")
        assert tracker.exceeded, "two assumed chapters pass a $1 ceiling"

    def test_a_reply_never_submitted_is_a_bad_response_with_its_tokens(self, fake_agy) -> None:
        events = [json.loads(line) for line in OK.splitlines()]
        events[-1]["result"].pop("structured_output")
        fake_agy("\n".join(json.dumps(e) for e in events))
        with pytest.raises(ProviderBadResponse, match="no structured_output") as caught:
            call()
        assert caught.value.usage is not None and caught.value.usage.input_tokens == 836

    def test_agys_own_deadline_is_a_timeout(self, fake_agy) -> None:
        events = [json.loads(line) for line in OK.splitlines()]
        events[-1]["result"].pop("structured_output")
        fake_agy(
            "\n".join(json.dumps(e) for e in events),
            stderr="warning: --print-timeout reached; returning partial output",
        )
        with pytest.raises(ProviderTimeout):
            call()

    def test_a_refused_input_is_a_known_zero(self, fake_agy) -> None:
        recorded = (FIXTURES / "stream_input_error.jsonl").read_text(encoding="utf-8")
        fake_agy(
            recorded, stderr='error: stream input message is missing the "event" field', code=1
        )
        with pytest.raises(ProviderError) as caught:
            call()
        assert type(caught.value) is ProviderError, "permanent: never retried"
        assert caught.value.usage is not None and caught.value.usage.cost_usd == 0.0
        assert caught.value.usage.partial is False, "nothing was sent: a known $0"

    def test_the_process_killed_at_its_deadline_is_a_timeout(
        self, fake_agy, monkeypatch
    ) -> None:
        def killed(argv, **kw):
            raise subprocess.TimeoutExpired(argv, kw["timeout"])

        fake_agy(OK)
        monkeypatch.setattr(agy.subprocess, "run", killed)
        with pytest.raises(ProviderTimeout):
            call()


class TestTheSandbox:
    def test_a_process_left_holding_it_never_costs_the_reply(
        self, fake_agy, monkeypatch, tmp_path
    ) -> None:
        """agy 1.4.3's background updater outlives the call with the sandbox
        as its working directory, so the sandbox could not be removed — and
        the removal's error threw away a reply already paid for."""
        monkeypatch.setattr(agy.tempfile, "tempdir", str(tmp_path))
        recorder = fake_agy(OK)
        held: list = []

        def run_and_linger(argv, **kw):
            done = recorder(argv, **kw)
            # A lingering process: on Windows an open file blocks removal.
            held.append(open(Path(kw["cwd"]) / "updater.lock", "w"))  # noqa: SIM115
            return done

        monkeypatch.setattr(agy.subprocess, "run", run_and_linger)
        try:
            assert call().data == {"tools": ["manage_task", "finish"]}
        finally:
            for handle in held:
                handle.close()

    def test_stale_sandboxes_are_swept_and_fresh_ones_kept(self, monkeypatch, tmp_path):
        monkeypatch.setattr(agy.tempfile, "tempdir", str(tmp_path))
        now = 1_800_000_000.0
        old = tmp_path / f"{agy.SANDBOX_PREFIX}old"
        fresh = tmp_path / f"{agy.SANDBOX_PREFIX}fresh"
        other = tmp_path / "someone-elses-old"
        for folder in (old, fresh, other):
            folder.mkdir()
            (folder / "x").write_text("x", encoding="utf-8")
        stale = now - agy.STALE_SANDBOX_S - 60
        for folder in (old, other):
            os.utime(folder, (stale, stale))
        os.utime(fresh, (now - 60, now - 60))
        agy.sweep_sandboxes(now=now)
        assert not old.exists()
        assert fresh.is_dir(), "a parallel call's sandbox is never touched"
        assert other.is_dir(), "only this backend's sandboxes"


def agy_error(**fields) -> str:
    return "AGY_ERROR: " + json.dumps(fields)


class TestFailures:
    @pytest.mark.parametrize(
        ("stderr", "expected"),
        [
            (agy_error(status="UNAUTHENTICATED", http_status=401), ProviderAuthError),
            (agy_error(status="RESOURCE_EXHAUSTED", http_status=429), ProviderRateLimit),
            (
                agy_error(status="UNAVAILABLE", http_status=503, retryable=True),
                ProviderServerError,
            ),
            ("error: you are not signed in", ProviderAuthError),
        ],
    )
    def test_agy_errors_map_onto_the_retry_policy(self, fake_agy, stderr, expected) -> None:
        fake_agy("", stderr=stderr, code=3)
        with pytest.raises(expected):
            call()

    def test_a_refused_login_says_what_to_do_and_costs_nothing(self, fake_agy) -> None:
        fake_agy("", stderr=agy_error(status="UNAUTHENTICATED", http_status=401), code=3)
        with pytest.raises(ProviderAuthError, match="sign in") as caught:
            call()
        assert caught.value.usage is not None and caught.value.usage.cost_usd == 0.0

    def test_an_unknown_model_is_config(self, fake_agy) -> None:
        fake_agy("", stderr="error: model not found: gemini-9", code=1)
        with pytest.raises(ConfigError, match="agy models"):
            call(model="gemini-9")


class TestRegistered:
    def test_built_through_the_registry(self, fake_agy) -> None:
        provider = get_provider("antigravity_cli", timeout_s=60.0)
        assert isinstance(provider, agy.AntigravityCLIProvider)

    def test_its_models_are_known(self) -> None:
        assert unknown_models(list(agy.MODELS)) == []
        assert unknown_models(["gemini-3.8-flash-hihg"]) == ["gemini-3.8-flash-hihg"]


class TestTheCLI:
    def test_providers_reports_it_as_login_billed(self, fake_agy) -> None:
        from mnp_story.providers.llm.readiness import readiness

        entry = readiness("antigravity_cli")
        assert entry["ready"] is True
        assert entry["billing"] == "login"
        assert entry["label"] == "Antigravity login"
        assert "GEMINI_API_KEY" in entry["credentials"]
        assert readiness("claude_cli")["billing"] == "login"
        assert readiness("anthropic")["billing"] == "per_token"

    def test_providers_says_why_when_agy_is_missing(self, monkeypatch) -> None:
        from mnp_story.providers.llm.readiness import readiness

        monkeypatch.setattr(agy.shutil, "which", lambda name: None)
        entry = readiness("antigravity_cli")
        assert entry["ready"] is False
        assert "agy" in entry["detail"] and "not found" in entry["detail"]

    def test_estimate_defaults_its_model_and_is_unmeasured(self) -> None:
        from typer.testing import CliRunner

        from mnp_story.cli import app

        result = CliRunner().invoke(
            app, ["estimate", "--duration", "1h", "--provider", "antigravity_cli", "--json"]
        )
        assert result.exit_code == 0, result.output
        doc = json.loads(result.stdout)
        found = doc.get("estimate", doc)
        assert found["model"] == agy.DEFAULT_MODEL
        assert found["measured"] is False

    def test_effort_is_accepted_and_not_pinned(self) -> None:
        from mnp_story import cli

        assert cli._effort_for("antigravity_cli", "") == ""
        assert cli._effort_for("claude_cli", "") == cli.DEFAULT_EFFORT
        cli._check_effort("antigravity_cli", "high")  # accepted
        with pytest.raises(ConfigError):
            cli._check_effort("antigravity_cli", "turbo")


class TestTheWebChoice:
    def test_logins_up_front_and_the_api_collapsed(self, tmp_path, stub_program) -> None:
        from fastapi.testclient import TestClient

        from mnp_web.app import create_app
        from mnp_web.settings import load_settings

        stories = (tmp_path / "stories").resolve()
        stories.mkdir()
        app = create_app(
            load_settings(stories_root=stories, workspace=(tmp_path / "ws").resolve()),
            program=stub_program,
        )
        with TestClient(app, base_url="http://127.0.0.1:8080") as client:
            page = client.get("/new?command=generate").text
        field = re.search(r'<fieldset class="backend".*?</fieldset>', page, re.S).group(0)
        other = re.search(r'<details class="other-backends"[^>]*>.*?</details>', field, re.S)
        front = field.replace(other.group(0), "")
        assert re.findall(r'id="provider-(\w+)"', front) == [
            "claude_cli",
            "antigravity_cli",
            "codex_cli",
        ]
        assert re.findall(r'id="provider-(\w+)"', other.group(0)) == ["anthropic"]
        assert "Antigravity login" in front
        assert " open" not in other.group(0).split(">", 1)[0], "closed unless chosen"
