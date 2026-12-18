"""Every way a command ends is reported in the form its readers expect.

PRD 12.7: under `--json` a failure is the JSON error object on stdout, and
under `--log-json` the stream is JSON to its last line and a run that did not
finish ends in `run.error`, with the spend so far and its exit code. Only
`MnpError` was caught around a run, so a Ctrl-C left the stream ending in a
`progress` record, and a pydantic `ValidationError`, a `TypeError` or an
`OSError` in a Rich traceback with no terminal event and no final spend. A
missing or undecodable `--premise-file` was a traceback before anything ran.

All offline: the runs use the scripted stub at $0.01 a call.
"""

from __future__ import annotations

import json

import pytest
from tests.test_parts import provider as parts_provider
from tests.test_resume_scope import generate, inject, outline
from typer.testing import CliRunner

from mnp_core.infra.logs import enable_events
from mnp_story.cli import app

cli = CliRunner()
PREMISE = "a clockmaker who repairs the hours other people lose"


@pytest.fixture(autouse=True)
def _events_off():
    yield
    enable_events(False)


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def events(stderr: str) -> list[dict]:
    """Every line of a `--log-json` stderr, each of which must be JSON."""
    return [json.loads(line) for line in stderr.splitlines() if line.strip()]


class Failing:
    """A provider that raises `exc` on call number `on`, after real answers."""

    name = "failing"

    def __init__(self, exc: BaseException, on: int) -> None:
        self.inner = parts_provider()
        self.exc = exc
        self.on = on
        self.calls = 0

    def complete_json(self, **kwargs):
        self.calls += 1
        if self.calls == self.on:
            raise self.exc
        return self.inner.complete_json(**kwargs)


class TestThePremiseFile:
    @pytest.mark.parametrize("command", ["generate", "outline"])
    @pytest.mark.parametrize("problem", ["missing", "undecodable"])
    def test_json(self, tmp_path, names, command, problem) -> None:
        path = tmp_path / "missing premise.txt"
        if problem == "undecodable":
            path.write_bytes(b"\xff\xfe\x00bad")
        result = cli.invoke(
            app,
            [
                command,
                "--premise-file",
                str(path),
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 2
        body = json.loads(result.stdout)
        assert body["error"] == "ConfigError"
        assert "--premise-file" in body["detail"]

    def test_log_json_stays_json_to_the_last_line(self, tmp_path, names) -> None:
        result = cli.invoke(
            app,
            [
                "generate",
                "--premise-file",
                str(tmp_path / "absent.txt"),
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--dry-run",
                "--log-json",
            ],
        )
        assert result.exit_code == 2
        last = events(result.stderr)[-1]
        assert last["event"] == "run.error"
        assert last["exit_code"] == 2


class TestAnInterrupt:
    def test_generate_ends_in_run_error_with_the_spend(
        self, monkeypatch, tmp_path, names
    ) -> None:
        provider = Failing(KeyboardInterrupt(), on=6)
        result = generate(monkeypatch, provider, tmp_path / "out", names, "--yes", "--log-json")
        assert result.exit_code == 130
        stream = events(result.stderr)
        last = stream[-1]
        assert last["event"] == "run.error"
        assert last["exit_code"] == 130
        assert last["error"] == "KeyboardInterrupt"
        assert last["calls"] == 5
        assert last["spent_usd"] == pytest.approx(0.05)
        assert [e for e in stream if e.get("event") == "run.start"]

    def test_outline_under_json_prints_the_error_object(
        self, monkeypatch, tmp_path, names
    ) -> None:
        result = outline(
            monkeypatch, Failing(KeyboardInterrupt(), on=2), tmp_path / "o", names, "--json"
        )
        assert result.exit_code == 130
        body = json.loads(result.stdout)
        assert body["error"] == "KeyboardInterrupt"
        assert body["exit_code"] == 130
        assert body["calls"] == 1

    def test_a_person_gets_one_line(self, monkeypatch, tmp_path, names) -> None:
        result = generate(
            monkeypatch, Failing(KeyboardInterrupt(), on=3), tmp_path / "out", names, "--yes"
        )
        assert result.exit_code == 130
        assert "interrupted" in result.output
        assert "Traceback" not in result.output


class TestAnUnexpectedError:
    @pytest.mark.parametrize(
        "exc", [TypeError("unsupported operand"), OSError("disk vanished"), ValueError("bad")]
    )
    def test_ends_in_run_error_not_a_traceback(self, monkeypatch, tmp_path, names, exc) -> None:
        result = generate(
            monkeypatch, Failing(exc, on=6), tmp_path / "out", names, "--yes", "--log-json"
        )
        assert result.exit_code == 1
        stream = events(result.stderr)  # every line parses
        last = stream[-1]
        assert last["event"] == "run.error"
        assert last["error"] == type(exc).__name__
        assert last["exit_code"] == 1
        assert last["calls"] == 5

    def test_a_contract_validation_error_is_one_too(self, monkeypatch, tmp_path, names) -> None:
        from pydantic import ValidationError

        from mnp_core.models.script import Plan

        try:
            Plan.model_validate({})
        except ValidationError as caught:
            error = caught
        result = generate(
            monkeypatch, Failing(error, on=6), tmp_path / "out", names, "--yes", "--log-json"
        )
        assert result.exit_code == 1
        assert events(result.stderr)[-1]["error"] == "ValidationError"

    def test_the_checkpoint_keeps_what_was_spent(self, monkeypatch, tmp_path, names) -> None:
        out = tmp_path / "out"
        generate(
            monkeypatch, Failing(TypeError("boom"), on=6), out, names, "--yes", "--log-json"
        )
        state = json.loads((out / ".work" / "story_state.json").read_text(encoding="utf-8"))
        assert state["costs"]["calls"] == 5


def test_nothing_is_reported_twice(monkeypatch, tmp_path, names) -> None:
    """An expected failure is still reported once, by its own handler."""
    inject(monkeypatch, parts_provider())
    result = cli.invoke(
        app,
        [
            "generate",
            "-p",
            PREMISE,
            "-o",
            str(tmp_path / "out"),
            "--protected-names",
            names,
            "--wpm",
            "250",
            "--log-json",
        ],
    )
    errors = [e for e in events(result.stderr) if e.get("event") == "run.error"]
    assert len(errors) == 1
