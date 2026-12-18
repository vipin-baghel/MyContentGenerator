"""generate says which gate did not run, in both renderings.

A report with a gate it could not run — the name gate with no protected-names
list, under `--no-name-gate` — is stamped `pass_with_warnings`, never `pass`
(`GateReport.verdict_under`). `validate` names the reason under
`not_checked`; generate printed only the verdict, so its console and its
`run.finish` event showed a warning with nothing failed and no reason.
"""

from __future__ import annotations

from types import SimpleNamespace

from tests.test_cli_json import PREMISE, _events_off, events, names  # noqa: F401
from typer.testing import CliRunner

from mnp_story.cli import app
from mnp_story.gates import NAME_GATE_NOT_RUN, GateReport

runner = CliRunner()


def finished(not_run: tuple[str, ...]):
    """Just enough of a StoryResult: one written part and its gate report."""
    report = GateReport(results=[], not_run=not_run)
    part = SimpleNamespace(
        number=1,
        is_written=True,
        gates=report,
        gate_verdict=report.verdict,
        total_words=3600,
    )
    return SimpleNamespace(
        bible=SimpleNamespace(title="The Test Title"),
        outline=SimpleNamespace(arcs=[1, 2]),
        chapters=[1, 2],
        total_words=3600,
        parts=[part],
        pending_parts=[],
        is_multipart=False,
        gate_verdict=report.verdict,
        contradictions_fixed=0,
        regenerations=0,
        warnings=[],
        skipped_repairs=[],
        skipped_this_run=[],
        force_cleanup=None,
        ledger=SimpleNamespace(appearances={}),
        cast_demotions=[],
        cast_promotions=[],
        gate_stop=None,
        compactions=0,
        compactions_total=0,
        reconciliation=None,
    )


def generate(tmp_path, names, monkeypatch, result):  # noqa: F811
    from mnp_story.runner import StoryRunner

    monkeypatch.setattr(StoryRunner, "run", lambda self, *a, **k: result)
    monkeypatch.setattr("mnp_story.cli.write_story", lambda *a, **k: [object()])
    return runner.invoke(
        app,
        [
            "generate",
            "-p",
            PREMISE,
            "-o",
            str(tmp_path / "out"),
            "--protected-names",
            names,
            "--yes",
            "--log-json",
        ],
    )


class TestAGateThatDidNotRun:
    def test_it_is_in_run_finish(self, tmp_path, names, monkeypatch) -> None:  # noqa: F811
        result = generate(tmp_path, names, monkeypatch, finished((NAME_GATE_NOT_RUN,)))
        assert result.exit_code == 0, result.output
        [finish] = events(result, "run.finish")
        assert finish["verdict"] == "pass_with_warnings"
        assert finish["not_checked"] == [NAME_GATE_NOT_RUN]

    def test_it_is_on_screen(self, tmp_path, names, monkeypatch) -> None:  # noqa: F811
        result = generate(tmp_path, names, monkeypatch, finished((NAME_GATE_NOT_RUN,)))
        text = " ".join(result.stdout.split())
        assert "not checked" in text
        assert "no protected-names list was loaded" in text

    def test_a_complete_report_names_nothing(self, tmp_path, names, monkeypatch) -> None:  # noqa: F811
        result = generate(tmp_path, names, monkeypatch, finished(()))
        assert result.exit_code == 0, result.output
        [finish] = events(result, "run.finish")
        assert finish["verdict"] == "pass"
        assert finish["not_checked"] == []
        assert "not checked" not in result.stdout
