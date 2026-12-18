"""`validate` prints plan drift as USAGE shows it: seconds to a tenth.

Float arithmetic printed `3609.2000000000003 -> 3610.8`. Only the console is
rounded; `--json` keeps the values as they were compared.
"""

from __future__ import annotations

import json
import re

from typer.testing import CliRunner

from mnp_story.cli import _drift_value, app

runner = CliRunner()


def test_a_float_is_shown_to_a_tenth() -> None:
    assert _drift_value(3609.2000000000003) == "3609.2"
    assert _drift_value(3610.8) == "3610.8"
    assert _drift_value(9024) == "9024"


def test_the_console_shows_no_float_noise(story_bundle) -> None:
    script = story_bundle / "script.json"
    data = json.loads(script.read_text("utf-8"))
    data["plan"]["estimated_narration_s"] += 0.1 + 0.2  # 0.30000000000000004
    data["plan"]["estimated_final_s"] += 0.1 + 0.2
    script.write_text(json.dumps(data, indent=2), encoding="utf-8")

    out = runner.invoke(
        app, ["validate", str(story_bundle), "--dry-run"], env={"COLUMNS": "200"}
    ).output
    drift = [line for line in out.splitlines() if line.strip().startswith("plan")]
    assert any("estimated_narration_s" in line for line in drift), out
    for line in drift:
        assert not re.search(r"\d+\.\d{2,}", line), line
