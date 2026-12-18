"""A range with nothing after its dash is refused, not read as one number.

`--arcs 5-` was silently `5-5`: `int(second or first)` filled the missing end
from the start. Both the flag and a preset's `story.arcs` go through
`config.parse_arc_range`, so both refuse it.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from mnp_core.infra.errors import ConfigError
from mnp_story.cli import app
from mnp_story.config import load_config, parse_arc_range

runner = CliRunner()


@pytest.mark.parametrize("value", ["5-", "5- ", "-5", "5--8"])
def test_a_malformed_range_is_refused(value) -> None:
    with pytest.raises(ValueError, match="arc range"):
        parse_arc_range(value)


@pytest.mark.parametrize(
    ("value", "expected"), [("5-8", (5, 8)), ("6", (6, 6)), (" 5 - 8 ", (5, 8))]
)
def test_a_well_formed_range_still_reads(value, expected) -> None:
    assert parse_arc_range(value) == expected


def test_the_flag_is_a_usage_error() -> None:
    result = runner.invoke(app, ["estimate", "--arcs", "5-", "--json"])
    assert result.exit_code == 2, result.output
    body = json.loads(result.stdout)
    assert body["error"] == "UsageError" and "--arcs" in body["detail"]


def test_a_preset_is_refused(tmp_path) -> None:
    preset = tmp_path / "preset.yaml"
    preset.write_text("story:\n  arcs: 5-\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"story\.arcs"):
        load_config(preset)
