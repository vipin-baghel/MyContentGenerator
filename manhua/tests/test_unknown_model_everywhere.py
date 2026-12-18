"""What `generate` refuses, `outline` and `audit` refuse too. PRD 3.5, 12.7.

`generate` and `estimate` refused a model id nothing had been run against
unless `--allow-unknown-model`; `outline` and `audit` sent it straight to
the provider, so a typo passed the outline's dry run and was paid for — or
answered, badly and cheaply, by whatever the backend fell back to. And the
exit-11 message said "structural gates failed (unknown)" when a soft gate
had failed the verdict under `--gate-failure fail`.

All offline.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mnp_story.cli import _failure_message, app

cli = CliRunner()
PREMISE = "a glassblower who can trap one sound in every bottle"
TYPO = "claude-sonet-5"


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def _outline(tmp_path, names, *flags):
    return cli.invoke(
        app,
        [
            "outline",
            "-p",
            PREMISE,
            "-o",
            str(tmp_path / "out"),
            "--protected-names",
            names,
            *flags,
            "--dry-run",
            "--json",
        ],
    )


class TestOutline:
    @pytest.mark.parametrize("flag", ["--model", "--audit-model"])
    def test_an_unknown_model_is_refused_for_free(self, tmp_path, names, flag) -> None:
        result = _outline(tmp_path, names, flag, TYPO)
        assert result.exit_code == 2
        body = json.loads(result.stdout)
        assert body["error"] == "ConfigError"
        assert TYPO in body["detail"]
        assert "--allow-unknown-model" in body["detail"]

    def test_it_can_be_allowed_deliberately(self, tmp_path, names) -> None:
        result = _outline(tmp_path, names, "--model", TYPO, "--allow-unknown-model")
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["estimate"]["models"]["bible"] == TYPO

    def test_its_pre_flight_says_the_models_were_checked(self, tmp_path, names) -> None:
        body = json.loads(_outline(tmp_path, names).stdout)
        assert "models" in body["checks"]

    def test_the_paid_outline_is_refused_before_any_call(
        self, monkeypatch, tmp_path, names
    ) -> None:
        from tests.test_parts import provider as parts_provider
        from tests.test_resume_scope import outline

        provider = parts_provider()
        result = outline(monkeypatch, provider, tmp_path / "out", names, "--model", TYPO)
        assert result.exit_code == 2
        assert provider.calls == []


class TestAudit:
    def test_an_unknown_model_is_refused_before_any_call(self, monkeypatch, tmp_path) -> None:
        called = []
        monkeypatch.setattr("mnp_story.cli.audit_bundle", lambda *a, **k: called.append(1))
        result = cli.invoke(app, ["audit", str(tmp_path), "--model", TYPO, "--json"])
        assert result.exit_code == 2
        body = json.loads(result.stdout)
        assert TYPO in body["detail"]
        assert called == []


def _part(number: int, *, structural=(), soft=(), verdict="fail"):
    gate = lambda name: SimpleNamespace(name=name)  # noqa: E731
    gates = SimpleNamespace(
        structural_failures=[gate(n) for n in structural],
        soft_failures=[gate(n) for n in soft],
    )
    return SimpleNamespace(number=number, gates=gates, is_written=True, gate_verdict=verdict)


class TestTheExitElevenMessage:
    def test_a_structural_failure_is_named(self) -> None:
        result = SimpleNamespace(
            parts=[_part(1, structural=["escalation"])], is_multipart=False, gate_stop=None
        )
        message = _failure_message(result, Path("stories/x"), "regenerate")
        assert message.startswith("structural gates failed (escalation)")

    def test_soft_failures_under_fail_are_named_not_unknown(self) -> None:
        result = SimpleNamespace(
            parts=[_part(1, soft=["pacing_variance"])], is_multipart=False, gate_stop=None
        )
        message = _failure_message(result, Path("stories/x"), "fail")
        assert "unknown" not in message
        assert "pacing_variance" in message
        assert "--gate-failure fail" in message
        assert not message.startswith("structural")

    def test_a_multipart_story_names_the_part(self) -> None:
        result = SimpleNamespace(
            parts=[_part(1, verdict="pass"), _part(2, soft=["repetition"])],
            is_multipart=True,
            gate_stop=None,
        )
        message = _failure_message(result, Path("stories/x"), "fail")
        assert "part 2: repetition" in message
