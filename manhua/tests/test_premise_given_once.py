"""`--premise` and `--premise-file` together are refused, not resolved.

The file used to win silently: a premise typed to replace a file's was never
the one written, and nothing said so. Refused as a usage error (exit 2) before
anything runs, in the form `--json` and `--log-json` promise.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from mnp_story.cli import app

runner = CliRunner()
PREMISE = "a lamplighter who can relight dead stars, one memory at a time"


class NeverCalled:
    name = "stub"

    def complete_json(self, **kw):
        raise AssertionError("a refused run made a paid call")


@pytest.fixture(autouse=True)
def provider(monkeypatch):
    monkeypatch.setattr("mnp_story.cli.get_provider", lambda name, **kw: NeverCalled())


@pytest.fixture
def premise_file(tmp_path):
    path = tmp_path / "premise.txt"
    path.write_text("a ferryman who carries the drowned across a river\n", encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("command", ["outline", "generate"])
def test_both_at_once_is_a_usage_error(tmp_path, premise_file, command) -> None:
    result = runner.invoke(
        app,
        [
            command,
            "-p",
            PREMISE,
            "--premise-file",
            premise_file,
            "-o",
            str(tmp_path / "o"),
            "--no-name-gate",
            "--dry-run",
            "--json",
        ],
    )
    assert result.exit_code == 2, result.output
    body = json.loads(result.stdout)
    assert body["error"] == "UsageError"
    assert "--premise" in body["detail"] and "--premise-file" in body["detail"]
    assert not (tmp_path / "o").exists()


def test_either_alone_still_runs(tmp_path, premise_file) -> None:
    for given in (["-p", PREMISE], ["--premise-file", premise_file]):
        result = runner.invoke(
            app,
            [
                "outline",
                *given,
                "-o",
                str(tmp_path / "o"),
                "--no-name-gate",
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output
