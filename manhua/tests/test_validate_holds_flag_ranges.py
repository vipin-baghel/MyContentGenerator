"""`validate` holds its gate overrides to the ranges `generate` holds them to.

PRD 3.5: a flag is held to the same range as its key. `validate
--max-principal 0` and `--duration-tolerance 0` or `1` were taken — and a
tolerance of 0 fails every bundle's duration gate while one of 1 passes any —
where `generate` refused the same values. Checked against the same
declarations (`config.check_values`), never a copy of the bounds.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from mnp_story.cli import app

runner = CliRunner()


def _snapshot(path) -> dict:
    return {p: p.read_bytes() for p in path.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--max-principal", "0"),
        ("--duration-tolerance", "0"),
        ("--duration-tolerance", "1"),
        ("--duration-tolerance", "-0.1"),
    ],
)
def test_out_of_range_is_refused_before_anything_is_written(story_bundle, flag, value) -> None:
    before = _snapshot(story_bundle)
    result = runner.invoke(app, ["validate", str(story_bundle), flag, value, "--json"])
    assert result.exit_code == 2, result.output
    body = json.loads(result.stdout)
    assert body["error"] == "ConfigError"
    assert flag in body["detail"]
    assert _snapshot(story_bundle) == before


def test_generate_refuses_the_same_value() -> None:
    """The rule is `generate`'s, applied here, not a second one."""
    result = runner.invoke(
        app,
        ["generate", "-p", "a premise", "--max-principal", "0", "--dry-run", "--json"],
    )
    assert result.exit_code == 2, result.output
    assert "--max-principal" in json.loads(result.stdout)["detail"]


def test_in_range_values_still_validate(story_bundle) -> None:
    result = runner.invoke(
        app,
        [
            "validate",
            str(story_bundle),
            "--max-principal",
            "3",
            "--duration-tolerance",
            "0.2",
            "--dry-run",
            "--json",
        ],
    )
    assert result.exit_code in (0, 11), result.output
    assert json.loads(result.stdout)["bundles"]
