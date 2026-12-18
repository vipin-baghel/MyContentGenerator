"""A `validate` flag holds for that validation only (regressions-5).

`validate` defaulted to the settings the bundle was last *stamped* under and
re-recorded what it used, so one `validate --strict` — a CI job, say —
recorded policy `fail`, and every later plain `validate` stamped a soft
blemish `fail` too: the Library read "Not shippable" and `mnp-produce` would
refuse the story until someone thought to pass `--gate-failure regenerate`.
The defaults are now the settings the *run* gated under, which the run
records in `quality_report.json` and a plain `validate` never rewrites.
"""

from __future__ import annotations

import json

from tests.test_gate_settings_recorded import _manifest, _write
from typer.testing import CliRunner

from mnp_story.bundle import gate_settings_for
from mnp_story.cli import app
from mnp_story.gates import GateConfig
from mnp_story.validate import GateOverrides, validate_bundle

cli = CliRunner()


def blemished(tmp_path):
    """A bundle with one soft finding, gated under the default policy."""
    cfg = GateConfig(max_principal=0)
    path = _write(
        tmp_path, gate_config=cfg, settings=gate_settings_for(cfg, policy="regenerate")
    )
    assert _manifest(path).gates.quality == "pass_with_warnings"
    return path


def verdict(path, *flags) -> str:
    result = cli.invoke(app, ["validate", str(path), "--json", *flags])
    assert result.exit_code in (0, 11), result.output
    return json.loads(result.stdout)["verdict"]


def test_strict_then_plain_returns_to_the_runs_verdict(tmp_path) -> None:
    path = blemished(tmp_path)
    assert verdict(path, "--strict") == "fail"
    assert _manifest(path).gate_settings.policy == "fail", "the stamp says what it used"
    assert verdict(path) == "pass_with_warnings"
    assert _manifest(path).gates.quality == "pass_with_warnings"
    assert _manifest(path).gate_settings.policy == "regenerate"


def test_a_threshold_flag_does_not_stick_either(tmp_path) -> None:
    def cast(result):
        return next(g for g in result.gates.results if g.name == "cast_discipline")

    path = blemished(tmp_path)
    relaxed = validate_bundle(path, overrides=GateOverrides(max_principal=9))
    assert cast(relaxed).passed
    again = validate_bundle(path)
    assert not cast(again).passed, "back to the run's cap of 0"
    assert again.gate_settings.max_principal == 0


def test_a_bundle_from_before_the_record_goes_back_to_the_defaults(tmp_path) -> None:
    """Its report has no settings: the run gated under the built-in ones, and a
    `--strict` stamp since is not the run's."""
    path = blemished(tmp_path)
    report_path = path / "quality_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    del report["gate_settings"]
    report_path.write_text(json.dumps(report), encoding="utf-8")
    validate_bundle(path, overrides=GateOverrides(policy="fail"))
    assert _manifest(path).gate_settings.policy == "fail"
    again = validate_bundle(path, write=False)
    assert again.gate_settings.policy == "regenerate"
    assert again.gate_settings.max_principal == 5


def test_a_run_under_fail_is_still_reproduced(tmp_path) -> None:
    """The run's own policy is the default, whatever it was."""
    cfg = GateConfig(max_principal=0)
    path = _write(
        tmp_path, gate_config=cfg, policy="fail", settings=gate_settings_for(cfg, policy="fail")
    )
    assert verdict(path, "--gate-failure", "regenerate") == "pass_with_warnings"
    assert verdict(path) == "fail"
