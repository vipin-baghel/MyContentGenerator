"""How strict the gates are. PRD 6.8, `quality.on_gate_failure`.

Three policies:

* `regenerate` — rewrite offending chapters within budget, then warn.
* `warn` — report and continue, spending nothing on repairs.
* `fail` — any gate failure aborts, soft ones included: no repair is bought,
  the failing part is bundled and stamped `fail`, and no later part is
  written (`tests/test_fix_fail_policy.py`).

`regenerate` and `warn` differ in whether money is spent trying to fix a
blemish, not in what the blemish means once it survives. Only `fail` changes
the verdict — and, like `warn`, it spends nothing on repairs.

Structural gates ignore all of it. A story whose protagonist de-levels is not
shippable under any policy — that is what makes them structural, and a policy
knob that could switch them off would be a way to ship a broken story on
purpose.
"""

from __future__ import annotations

import json

import pytest
from tests.test_runner import full_provider, make_plan, outline_payload, runner
from typer.testing import CliRunner

from mnp_story.bundle import write_bundle
from mnp_story.cli import app
from mnp_story.gates import GATE_POLICIES, GateReport, GateResult, Severity

cli = CliRunner()


def report(*, soft: bool = False, structural: bool = False) -> GateReport:
    results = []
    if soft:
        results.append(GateResult("pacing_variance", Severity.SOFT, False))
    if structural:
        results.append(GateResult("thread_closure", Severity.STRUCTURAL, False))
    if not results:
        results.append(GateResult("repetition", Severity.SOFT, True))
    return GateReport(results=results)


class TestTheVerdict:
    @pytest.mark.parametrize("policy", GATE_POLICIES)
    def test_a_clean_report_passes_under_every_policy(self, policy: str) -> None:
        assert report().verdict_under(policy) == "pass"

    @pytest.mark.parametrize("policy", GATE_POLICIES)
    def test_a_structural_failure_fails_under_every_policy(self, policy: str) -> None:
        """The knob must not be a way to ship a broken story on purpose."""
        assert report(structural=True).verdict_under(policy) == "fail"

    @pytest.mark.parametrize("policy", ["regenerate", "warn"])
    def test_a_soft_failure_only_warns(self, policy: str) -> None:
        assert report(soft=True).verdict_under(policy) == "pass_with_warnings"

    def test_fail_promotes_a_soft_failure(self) -> None:
        assert report(soft=True).verdict_under("fail") == "fail"

    def test_the_default_property_is_the_default_policy(self) -> None:
        for kind in ({"soft": True}, {"structural": True}, {}):
            r = report(**kind)
            assert r.verdict == r.verdict_under("regenerate")


class TestTheRunner:
    def _run(self, policy: str, **kw):
        """A structurally clean story, so only the soft gates are in play.

        Leaving the registry thread open would fail every run on
        `thread_closure` regardless of policy, which tests nothing about the
        policy.
        """
        from tests.test_validate import CLOSES_THE_THREAD

        from mnp_story.runner import RunBudget

        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
        )
        result = runner(
            provider,
            budget=RunBudget(max_total_regenerations=4, max_gate_rounds=2),
            gate_policy=policy,
            **kw,
        ).run("premise")
        return provider, result

    def test_warn_spends_nothing_on_repairs(self) -> None:
        """An operator who asked for warnings did not ask to pay for them."""
        _, warned = self._run("warn")
        _, repaired = self._run("regenerate")
        assert warned.regenerations == 0
        assert repaired.regenerations > warned.regenerations, (
            "the stub prose is uniform enough that repairs would otherwise run"
        )

    def test_warn_still_reports_the_failures(self) -> None:
        """Not spending on a blemish is not the same as hiding it."""
        _, result = self._run("warn")
        assert any(
            not g.passed for p in result.parts for g in (p.gates.results if p.gates else [])
        )

    def test_fail_makes_a_soft_failure_unshippable(self) -> None:
        _, lenient = self._run("regenerate")
        _, strict = self._run("fail")
        assert lenient.gate_verdict == "pass_with_warnings"
        assert strict.gate_verdict == "fail"

    def test_fail_spends_nothing_on_repairs_either(self) -> None:
        """Any gate failure aborts (PRD 6.8): a run that bought rewrites
        first was not one that aborted."""
        _, strict = self._run("fail")
        assert strict.regenerations == 0

    def test_the_policy_reaches_the_bundle(self, tmp_path) -> None:
        """`mnp-produce` reads one word from the manifest; it has to be right."""
        from mnp_core.models.bundle import load_bundle

        _, result = self._run("fail")
        write_bundle(
            tmp_path / "bundle",
            result,
            make_plan(2),
            premise="p",
            generator="g",
            models={},
        )
        manifest, _ = load_bundle(tmp_path / "bundle")
        assert manifest.gates.quality == "fail"


class TestTheFlags:
    def test_generate_rejects_an_unknown_policy(self, tmp_path) -> None:
        result = cli.invoke(
            app,
            [
                "generate",
                "-p",
                "a courier of borrowed time",
                "-o",
                str(tmp_path / "x"),
                "--gate-failure",
                "nonsense",
            ],
        )
        assert result.exit_code == 2
        assert "regenerate, warn, fail" in result.output

    @pytest.mark.parametrize("policy", GATE_POLICIES)
    def test_every_documented_policy_is_accepted(self, policy, tmp_path) -> None:
        names = tmp_path / "n.txt"
        names.write_text("title: Some Published Series\n", encoding="utf-8")
        result = cli.invoke(
            app,
            [
                "generate",
                "-p",
                "a courier of borrowed time",
                "-o",
                str(tmp_path / "x"),
                "--protected-names",
                str(names),
                "--gate-failure",
                policy,
                "--dry-run",
            ],
        )
        assert result.exit_code == 0, result.output

    def test_validate_offers_strict(self) -> None:
        assert "--strict" in cli.invoke(app, ["validate", "--help"]).output

    def test_generate_offers_gate_failure(self) -> None:
        assert "--gate-failure" in cli.invoke(app, ["generate", "--help"]).output


class TestValidateStrict:
    """The CI switch: a warning nobody reads is still a regression."""

    @pytest.fixture
    def bundle(self, tmp_path):
        from tests.test_validate import CLOSES_THE_THREAD

        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
        )
        result = runner(provider).run("premise")
        path = tmp_path / "bundle"
        write_bundle(
            path,
            result,
            make_plan(2),
            premise="p",
            generator="g",
            models={},
        )
        return path

    def test_lenient_by_default(self, bundle) -> None:
        from mnp_story.validate import validate_bundle

        assert validate_bundle(bundle, write=False).verdict == "pass_with_warnings"

    def test_strict_turns_the_same_report_into_a_failure(self, bundle) -> None:
        from mnp_story.validate import validate_bundle

        outcome = validate_bundle(bundle, write=False, gate_policy="fail")
        assert outcome.verdict == "fail"

    def test_the_command_exits_non_zero_under_strict(self, bundle) -> None:
        lenient = cli.invoke(app, ["validate", str(bundle), "--dry-run"])
        strict = cli.invoke(app, ["validate", str(bundle), "--dry-run", "--strict"])
        assert lenient.exit_code == 0
        assert strict.exit_code == 11

    def test_the_message_names_the_gate_that_actually_failed(self, bundle) -> None:
        """It read "structural gates failed ()" — wrong twice over.

        Under --strict the failure is a soft gate, so calling it structural
        sends the operator looking for the wrong thing, and the reason list
        was empty because it only ever listed structural failures.
        """
        out = cli.invoke(app, ["validate", str(bundle), "--dry-run", "--strict"]).output
        assert "--strict" in out
        assert "sentence_openers" in out or "pacing_variance" in out
        assert "failed in part" not in out.replace("failed in bundle", "")

    def test_strict_records_the_harsher_verdict(self, bundle) -> None:
        cli.invoke(app, ["validate", str(bundle), "--strict"])
        report = json.loads((bundle / "validation_report.json").read_text(encoding="utf-8"))
        assert report["verdict"] == "fail"
