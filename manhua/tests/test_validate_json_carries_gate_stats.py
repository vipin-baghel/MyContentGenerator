"""`validate --json` carries each gate's figures, as validation_report.json does.

The report on disk had every gate's `stats` — the repetition count, the
projected runtime, the pacing spread — and the payload a supervising program
reads dropped them, so it had the verdict without the numbers behind it.
"""

from __future__ import annotations

import json

from typer.testing import CliRunner

from mnp_story.cli import app

runner = CliRunner()


def test_each_gate_carries_the_reports_stats(story_bundle) -> None:
    result = runner.invoke(app, ["validate", str(story_bundle), "--json"])
    assert result.exit_code in (0, 11), result.output
    gates = json.loads(result.stdout)["bundles"][0]["gates"]
    report = json.loads((story_bundle / "validation_report.json").read_text("utf-8"))
    on_disk = {g["name"]: g["stats"] for g in report["gates"]}
    assert {g["name"]: g["stats"] for g in gates} == on_disk
    assert any(stats for stats in on_disk.values()), "the fixture's gates report figures"


def test_private_figures_stay_private(story_bundle) -> None:
    result = runner.invoke(app, ["validate", str(story_bundle), "--dry-run", "--json"])
    gates = json.loads(result.stdout)["bundles"][0]["gates"]
    assert not any(key.startswith("_") for g in gates for key in g["stats"])
