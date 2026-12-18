"""With nobody at a terminal, a paid command spends nothing without `--yes`.

A new run on a non-interactive stdin used to proceed as if `--yes` had been
given — only a resume beyond its agreement was refused — so a script that
meant to price a run, or a wrapper that forgot a flag, bought one unasked.
Now every paid command (`generate`, `outline`, `audit`, `regen-chapter`)
shows its price and asks at a terminal, and without one refuses (exit 2,
naming `--yes`) before any call: as a JSON error under `--json`, a
`run.error` under `--log-json`. `--dry-run` asks nothing and spends nothing,
and a resume within what its run agreed to is not asked at all.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import typer
from tests.test_cli_json import CLEAN, Queued
from tests.test_parts import provider as parts_provider
from tests.test_resume_scope import PREMISE, STORY, generate, inject
from typer.testing import CliRunner

from mnp_core.infra.logs import enable_events
from mnp_story.cli import app

cli = CliRunner()


@pytest.fixture(autouse=True)
def _events_off():
    yield
    enable_events(False)


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def outline_argv(out: Path, names: str) -> list[str]:
    return [
        "outline",
        "-p",
        PREMISE,
        "-o",
        str(out),
        "--protected-names",
        names,
        "--duration",
        "20m",
        "--chapter-length",
        "10m",
        "--parts",
        "2",
        "--arcs",
        "4-4",
    ]


def generate_argv(out: Path, names: str) -> list[str]:
    return ["generate", "-p", PREMISE, "-o", str(out), "--protected-names", names, *STORY]


def refused(result) -> str:
    assert result.exit_code == 2, result.output
    return " ".join(result.output.split())


class TestEveryPaidCommandNeedsYesUnattended:
    @pytest.mark.parametrize("command", ["generate", "outline"])
    def test_a_new_run_is_refused_before_any_call(
        self, command, tmp_path, monkeypatch, names
    ) -> None:
        provider = parts_provider()
        inject(monkeypatch, provider)
        argv = (generate_argv if command == "generate" else outline_argv)(tmp_path / "o", names)
        said = refused(cli.invoke(app, argv))
        assert "nobody here to confirm it" in said and "--yes" in said
        assert provider.calls == []
        assert not (tmp_path / "o" / ".work").exists(), "no checkpoint either"

    @pytest.mark.parametrize("command", ["generate", "outline"])
    def test_under_json_and_log_json_the_refusal_is_parseable(
        self, command, tmp_path, monkeypatch, names
    ) -> None:
        inject(monkeypatch, parts_provider())
        argv = (generate_argv if command == "generate" else outline_argv)(tmp_path / "o", names)
        streamed = cli.invoke(app, [*argv, "--log-json"])
        assert streamed.exit_code == 2
        last = json.loads(streamed.stderr.splitlines()[-1])
        assert last["event"] == "run.error" and last["error"] == "UsageError"
        assert "--yes" in last["detail"] and last["command"] == command
        if command == "outline":
            body = json.loads(cli.invoke(app, [*argv, "--json"]).stdout)
            assert body["error"] == "UsageError" and "--yes" in body["detail"]

    def test_audit_is_refused_too(self, story_bundle, monkeypatch) -> None:
        provider = Queued(CLEAN)
        inject(monkeypatch, provider)
        assert "--yes" in refused(cli.invoke(app, ["audit", str(story_bundle)]))
        assert provider.calls == 0

    @pytest.mark.parametrize("command", ["generate", "outline"])
    def test_yes_is_the_answer(self, command, tmp_path, monkeypatch, names) -> None:
        inject(monkeypatch, parts_provider())
        argv = (generate_argv if command == "generate" else outline_argv)(tmp_path / "o", names)
        result = cli.invoke(app, [*argv, "--yes"])
        assert result.exit_code in (0, 11), result.output


class TestWhatIsNotAsked:
    @pytest.mark.parametrize("command", ["generate", "outline"])
    def test_a_dry_run(self, command, tmp_path, monkeypatch, names) -> None:
        inject(monkeypatch, parts_provider())
        argv = (generate_argv if command == "generate" else outline_argv)(tmp_path / "o", names)
        result = cli.invoke(app, [*argv, "--dry-run", "--json"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["confirmation"]["required"] is True

    def test_a_resume_within_its_agreement(self, tmp_path, monkeypatch, names) -> None:
        """Stopped at its ceiling, and resumed at a higher one with no
        terminal and no `--yes`: what it buys was agreed when it began."""
        out = tmp_path / "o"
        stopped = generate(
            monkeypatch, parts_provider(), out, names, "--yes", "--max-cost", "0.085"
        )
        assert stopped.exit_code == 9
        resumed = generate(
            monkeypatch, parts_provider(), out, names, "--resume", "--max-cost", "5"
        )
        assert resumed.exit_code in (0, 11), resumed.output


class TestAtATerminal:
    @pytest.mark.parametrize("answer", [True, False])
    @pytest.mark.parametrize("command", ["generate", "outline"])
    def test_it_asks_and_takes_the_answer(
        self, command, answer, tmp_path, monkeypatch, names
    ) -> None:
        provider = parts_provider()
        inject(monkeypatch, provider)
        monkeypatch.setattr("mnp_story.cli._interactive", lambda: True)
        asked = []
        monkeypatch.setattr(typer, "confirm", lambda *a, **k: asked.append(a) or answer)
        argv = (generate_argv if command == "generate" else outline_argv)(tmp_path / "o", names)
        result = cli.invoke(app, argv)
        assert asked, "a person at a terminal is asked"
        assert "About to spend roughly $" in result.output
        if answer:
            assert result.exit_code in (0, 11), result.output
            assert provider.calls
        else:
            assert result.exit_code == 0 and "nothing spent" in result.output
            assert provider.calls == []

    def test_a_cheap_run_is_quoted_in_cents(self, tmp_path, monkeypatch, names) -> None:
        """An outline's $0.58 was "roughly $1"."""
        inject(monkeypatch, parts_provider())
        monkeypatch.setattr("mnp_story.cli._interactive", lambda: True)
        monkeypatch.setattr(typer, "confirm", lambda *a, **k: False)
        result = cli.invoke(app, outline_argv(tmp_path / "o", names))
        assert "About to spend roughly $0.58 over 3 calls" in result.output
