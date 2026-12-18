"""`--log-level` is a choice: refused as a usage error, published with its choices.

`--log-level bogus` reached `logging.basicConfig` unchecked and ended as
"unexpected ValueError", exit 1, and `schema --json` published the option as
free text, so a form could offer nothing better than a text box.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from mnp_story.cli import LOG_LEVELS, app

runner = CliRunner()


def test_a_bogus_level_is_a_usage_error(story_bundle) -> None:
    result = runner.invoke(
        app, ["validate", str(story_bundle), "--log-level", "bogus", "--dry-run", "--json"]
    )
    assert result.exit_code == 2, result.output
    body = json.loads(result.stdout)
    assert body["error"] == "UsageError"
    assert "--log-level" in body["detail"] and "bogus" in body["detail"]


def test_under_log_json_it_is_a_run_error_record(tmp_path) -> None:
    result = runner.invoke(
        app,
        [
            "outline",
            "-p",
            "a lamplighter who relights dead stars",
            "-o",
            str(tmp_path / "o"),
            "--no-name-gate",
            "--dry-run",
            "--log-json",
            "--log-level",
            "loud",
        ],
    )
    assert result.exit_code == 2, result.output
    records = [json.loads(line) for line in result.stderr.splitlines() if line.strip()]
    assert records[-1]["event"] == "run.error"
    assert records[-1]["exit_code"] == 2


def test_any_case_of_a_known_level_is_taken(story_bundle) -> None:
    result = runner.invoke(
        app, ["validate", str(story_bundle), "--log-level", "info", "--dry-run", "--json"]
    )
    assert result.exit_code in (0, 11), result.output


@pytest.mark.parametrize("command", ["outline", "generate", "validate", "audit"])
def test_schema_publishes_the_choices(command) -> None:
    doc = json.loads(runner.invoke(app, ["schema", "--json"]).stdout)
    params = next(c for c in doc["commands"] if c["name"] == command)["params"]
    level = next(p for p in params if p["name"] == "log_level")
    assert level["type"] == "choice"
    assert level["choices"] == list(LOG_LEVELS)
    assert level["default"] in LOG_LEVELS
