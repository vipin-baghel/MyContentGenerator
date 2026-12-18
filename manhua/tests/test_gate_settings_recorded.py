"""A bundle records how it was judged, and never claims a check that did not run.

`validate` rebuilt every gate threshold from defaults, so a story that failed
`cast_discipline` under `generate --max-principal 1` was re-stamped `pass` —
which production accepts (story-bundle-18). The bundle now records the gate
settings its verdict was reached under, and `validate` defaults to them.

`--no-originality-audit` was recorded as originality `tropes_only`, a verdict
meaning the audit ran and found only genre furniture, and `--no-name-gate` as
a name gate `pass` (story-bundle-19). Both are recorded as not run now.
"""

from __future__ import annotations

import json

import pytest
from tests.test_runner import full_provider, make_plan, outline_payload, runner
from tests.test_validate import CLOSES_THE_THREAD
from typer.testing import CliRunner

from mnp_core.models.bundle import BundleManifest, GateSettings
from mnp_story.bible import BibleResult
from mnp_story.bundle import gate_settings_for, write_story
from mnp_story.cli import app
from mnp_story.gates import GateConfig
from mnp_story.validate import GateOverrides, validate_bundle

cli = CliRunner()


def _result(**kw):
    provider = full_provider(
        outline=[outline_payload(arcs=2)],
        ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
    )
    return runner(provider, **kw)


def _write(tmp_path, *, settings=None, run_originality=True, gate_config=None, policy=None):
    kw = {}
    if gate_config is not None:
        kw["gate_config"] = gate_config
    if policy is not None:
        kw["gate_policy"] = policy
    result = _result(**kw).run("premise", run_originality=run_originality)
    path = tmp_path / "solo"
    write_story(
        path,
        result,
        make_plan(2),
        premise="p",
        generator="g",
        models={},
        gate_settings=settings,
    )
    return path


def _manifest(path) -> BundleManifest:
    return BundleManifest.model_validate_json((path / "bundle.json").read_text("utf-8"))


class TestTheSettingsAreRecordedAndReproduced:
    def test_a_strict_cast_cap_survives_a_re_validation(self, tmp_path) -> None:
        cfg = GateConfig(max_principal=0)
        path = _write(
            tmp_path,
            gate_config=cfg,
            policy="fail",
            settings=gate_settings_for(cfg, policy="fail"),
        )
        stamped = _manifest(path)
        assert stamped.gate_settings.max_principal == 0
        assert stamped.gate_settings.policy == "fail"
        assert stamped.gates.quality == "fail"

        again = validate_bundle(path)
        assert again.verdict == "fail", "it used to re-stamp this `pass_with_warnings`"
        cast = next(g for g in again.gates.results if g.name == "cast_discipline")
        assert not cast.passed

    def test_a_flag_still_overrides_the_record(self, tmp_path) -> None:
        cfg = GateConfig(max_principal=0)
        path = _write(
            tmp_path, gate_config=cfg, settings=gate_settings_for(cfg, policy="regenerate")
        )
        relaxed = validate_bundle(path, write=False, overrides=GateOverrides(max_principal=9))
        cast = next(g for g in relaxed.gates.results if g.name == "cast_discipline")
        assert cast.passed

    def test_the_command_takes_the_same_overrides(self, tmp_path) -> None:
        cfg = GateConfig(max_principal=0)
        path = _write(
            tmp_path, gate_config=cfg, settings=gate_settings_for(cfg, policy="regenerate")
        )
        payload = json.loads(
            cli.invoke(
                app, ["validate", str(path), "--dry-run", "--json", "--max-principal", "9"]
            ).stdout
        )["bundles"][0]
        assert payload["gate_settings"]["max_principal"] == 9

    def test_validate_records_what_it_used(self, tmp_path) -> None:
        path = _write(tmp_path)
        assert _manifest(path).gate_settings is None, "no settings given, none recorded"
        validate_bundle(path, overrides=GateOverrides(duration_tolerance=0.2))
        assert _manifest(path).gate_settings.duration_tolerance == 0.2
        # ...but a flag is for that validation: the next one goes back to the
        # run's settings (regressions-5, tests/test_validate_flags_do_not_stick.py).
        assert validate_bundle(path, write=False).gate_settings.duration_tolerance == 0.07

    def test_a_custom_phrase_list_is_recorded_by_name_and_content(
        self, tmp_path, monkeypatch
    ) -> None:
        # Never by its path: a bundle carries no absolute path (NFR12). The
        # name and the hash of what it held are what `validate` finds it by
        # (tests/test_fix_bundle_portability.py).
        lists = tmp_path / "lists"
        lists.mkdir()
        (lists / "mine.txt").write_text("the tide remembered\n", encoding="utf-8")
        monkeypatch.chdir(lists)
        settings = gate_settings_for(
            GateConfig(banned_phrases=("the tide remembered",)),
            policy="regenerate",
            banned_phrases_file="mine.txt",
        )
        path = _write(tmp_path, settings=settings)
        recorded = _manifest(path).gate_settings
        assert recorded.banned_phrases_file == "mine.txt"
        assert recorded.banned_phrases_sha256.startswith("sha256:")
        assert recorded.banned_phrases == 1
        again = validate_bundle(path, write=False)
        assert again.gate_settings.banned_phrases == 1, "the run's list, not the packaged"
        assert not any("banned_phrases" in note for note in again.not_checked)

    def test_a_recorded_list_that_is_not_here_is_said(self, tmp_path) -> None:
        settings = GateSettings(
            banned_phrases_file=str(tmp_path / "gone.txt"), banned_phrases=3
        )
        path = _write(tmp_path, settings=settings)
        again = validate_bundle(path, write=False)
        assert any("gone.txt" in note for note in again.not_checked)
        assert again.verdict != "pass"


class TestNothingClaimsACheckThatDidNotRun:
    def test_a_skipped_originality_audit_is_not_checked(self, tmp_path) -> None:
        path = _write(tmp_path, run_originality=False)
        assert _manifest(path).gates.originality == "not_checked"

    def test_an_audit_that_ran_keeps_its_verdict(self, tmp_path) -> None:
        path = _write(tmp_path)
        assert _manifest(path).gates.originality == "tropes_only"

    def test_a_name_gate_with_no_names_is_not_run(self, tmp_path) -> None:
        settings = gate_settings_for(GateConfig(), policy="regenerate")
        assert settings.protected_names == 0
        path = _write(tmp_path, settings=settings)
        report = json.loads((path / "originality_report.json").read_text("utf-8"))
        assert report["name_gate"]["result"] == "not_run"

    def test_the_blueprints_own_report_says_so_too(self) -> None:
        from tests.test_bible import bible_payload

        from mnp_story.models import StoryBible

        bible = StoryBible.model_validate(bible_payload())
        unchecked = BibleResult(bible=bible, originality=None, names_checked=0)
        checked = BibleResult(bible=bible, originality=None, names_checked=4)
        assert unchecked.report()["name_gate"]["result"] == "not_run"
        assert checked.report()["name_gate"]["result"] == "pass"

    @pytest.mark.parametrize("value", ["not_checked", "tropes_only"])
    def test_the_contract_accepts_both(self, value) -> None:
        from mnp_core.models.bundle import BundleGates

        assert BundleGates(originality=value).originality == value
