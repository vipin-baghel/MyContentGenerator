"""`--arcs` is held to the rule `story.arcs` in a preset is.

The config file's range was typed and refused when it ran downward or from
zero; the same value typed as a flag was split on its own and quietly clamped
(`8-5` became `5-5`), so one setting meant two things depending on where it
was written. Both go through `config.parse_arc_range` now.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from mnp_story.config import parse_arc_range

runner = CliRunner()
PREMISE = "a soldier who inherits the memories of everyone he kills"
BAD = ["8-5", "0-3", "five", "-2"]


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


class TestTheParser:
    @pytest.mark.parametrize(
        ("value", "expected"), [("5-8", (5, 8)), ("6", (6, 6)), (" 4-4 ", (4, 4))]
    )
    def test_a_range_is_read(self, value, expected) -> None:
        assert parse_arc_range(value) == expected

    @pytest.mark.parametrize("value", BAD)
    def test_what_a_file_refuses_is_refused(self, value) -> None:
        with pytest.raises(ValueError):
            parse_arc_range(value)


class TestEveryCommandRefusesIt:
    @pytest.mark.parametrize("value", BAD)
    def test_estimate(self, value) -> None:
        from mnp_story.cli import app

        result = runner.invoke(app, ["estimate", f"--arcs={value}", "--json"])
        assert result.exit_code == 2, result.output
        assert json.loads(result.stdout)["error"] == "UsageError"

    @pytest.mark.parametrize("value", BAD)
    def test_generate_dry_run(self, tmp_path, names, value) -> None:
        from mnp_story.cli import app

        result = runner.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "g"),
                "--protected-names",
                names,
                f"--arcs={value}",
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 2, result.output
        assert json.loads(result.stdout)["error"] == "UsageError"
        assert not (tmp_path / "g").exists()

    @pytest.mark.parametrize("value", BAD)
    def test_outline_dry_run(self, tmp_path, names, value) -> None:
        from mnp_story.cli import app

        result = runner.invoke(
            app,
            [
                "outline",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "o"),
                "--protected-names",
                names,
                f"--arcs={value}",
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 2, result.output
        assert json.loads(result.stdout)["error"] == "UsageError"

    def test_an_upward_range_still_prices(self) -> None:
        from mnp_story.cli import app

        result = runner.invoke(app, ["estimate", "--arcs", "5-8", "--json"])
        assert result.exit_code == 0, result.output
