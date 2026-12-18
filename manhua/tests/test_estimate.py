"""Projecting what a run will cost, before it runs.

A three-part story is roughly eighty dollars and most of a day. Finding that
out from the invoice is not a workflow.

The property that matters most is not precision — it is that the numbers come
from a run that went *wrong* in the ordinary ways. An earlier table was
measured on two untroubled chapters, ran 2-3x low, and turned a $77 story into
a $34 promise. An estimate that assumes nothing goes wrong is a best case
wearing an estimate's clothes.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from mnp_story.cli import app
from mnp_story.duration import plan_duration
from mnp_story.estimate import (
    BACKEND_FACTORS,
    BASIS,
    DERIVED_SECONDS,
    DERIVED_USD,
    MEASURED_EFFORT,
    MEASURED_MODEL,
    MEASURED_SECONDS,
    MEASURED_USD,
    compactions_between,
    estimate_outline,
    estimate_run,
    is_measured,
)

cli = CliRunner()


class TestTheModel:
    def test_it_counts_one_call_per_chapter_pass(self) -> None:
        plan = plan_duration(10800)  # 15 chapters
        run = estimate_run(plan, arcs=6)
        by_pass = {line.pass_name: line.calls for line in run.lines}
        assert by_pass["chapter"] == by_pass["ledger"] == by_pass["audit"] == 15
        assert by_pass["chapter_outline"] == 6
        assert by_pass["bible"] == by_pass["outline"] == 1

    def test_prose_dominates(self) -> None:
        """If it ever stops dominating, the model has drifted from reality."""
        run = estimate_run(plan_duration(10800), arcs=6)
        prose = next(x for x in run.lines if x.pass_name == "chapter")
        assert prose.usd > run.usd * 0.6

    def test_the_measured_runs_are_reproduced(self) -> None:
        """The runs the tables came from: 1h x 2, five arcs, Opus 5.5 at high.
        $19.53 and $22.25, each over 49 calls; the tables are their average.
        Wall clock is the first run's 111.9 minutes (the second took about as
        long). Those runs predate compaction, which a story of their length
        now buys once (PRD 6.6): priced on its own line, derived, not in the
        measured figures."""
        run = estimate_run(plan_duration(3600, parts=2), arcs=5)
        measured = [x for x in run.lines if x.basis == "measured"]
        assert sum(x.usd for x in measured) == pytest.approx((19.53 + 22.25) / 2, abs=0.5)
        assert sum(x.seconds for x in measured) / 60 == pytest.approx(111.9, rel=0.05)
        (compaction,) = [x for x in run.lines if x.basis != "measured"]
        assert (compaction.pass_name, compaction.calls) == ("compaction", 1)
        assert compaction.basis == "derived"

    def test_the_three_hour_figure_scales_from_it(self) -> None:
        """About $31 for 15 chapters, scaled from the ten-chapter runs."""
        run = estimate_run(plan_duration(10800), arcs=6)
        assert 29 <= run.usd <= 33

    def test_parts_scale_it(self) -> None:
        one = estimate_run(plan_duration(10800, parts=1), arcs=6)
        three = estimate_run(plan_duration(10800, parts=3), arcs=8)
        assert 2.7 < three.usd / one.usd < 3.2, "close to linear, not exactly"

    def test_skipping_the_audit_removes_its_cost(self) -> None:
        plan = plan_duration(10800)
        with_audit = estimate_run(plan, arcs=6, run_audit=True)
        without = estimate_run(plan, arcs=6, run_audit=False)
        assert without.usd < with_audit.usd
        assert all(x.pass_name != "audit" for x in without.lines)

    def test_a_backend_factor_applies_to_cost_and_time(self) -> None:
        plan = plan_duration(10800)
        cli_run = estimate_run(plan, arcs=6, backend="claude_cli")
        api_run = estimate_run(plan, arcs=6, backend="anthropic")
        assert api_run.usd < cli_run.usd
        assert api_run.seconds < cli_run.seconds

    def test_an_unknown_backend_falls_back_to_measured(self) -> None:
        """Better to quote the number we have than to invent one."""
        plan = plan_duration(10800)
        assert estimate_run(plan, arcs=6, backend="nope").usd == pytest.approx(
            estimate_run(plan, arcs=6, backend="claude_cli").usd
        )

    def test_only_claude_cli_claims_to_be_measured(self) -> None:
        """The anthropic factor is token arithmetic and has to say so."""
        plan = plan_duration(10800)
        assert estimate_run(plan, arcs=6).measured
        assert not estimate_run(plan, arcs=6, backend="anthropic").measured


class TestTheMeasuredConfiguration:
    """Effort alone moved one chapter call from 3.6 to 15 minutes, so a table
    measured on one configuration is not a measurement of another."""

    def test_the_defaults_are_what_was_measured(self) -> None:
        """Change a default and this fails until the tables are re-measured."""
        from mnp_story.providers.llm.base import KNOWN_MODELS
        from mnp_story.runner import DEFAULT_EFFORT, DEFAULT_MODEL, DEFAULT_MODELS

        assert DEFAULT_MODEL == MEASURED_MODEL
        assert DEFAULT_EFFORT == MEASURED_EFFORT
        assert set(DEFAULT_MODELS.values()) == {MEASURED_MODEL}
        assert MEASURED_MODEL in KNOWN_MODELS

    def test_the_defaults_count_as_measured(self) -> None:
        assert is_measured("claude_cli")
        assert is_measured("claude_cli", {"chapter": MEASURED_MODEL}, MEASURED_EFFORT)

    @pytest.mark.parametrize(
        ("models", "effort"),
        [({"chapter": "claude-sonnet-5"}, None), (None, "medium"), (None, "xhigh")],
        ids=["other model", "lower effort", "higher effort"],
    )
    def test_anything_else_does_not(self, models, effort) -> None:
        run = estimate_run(plan_duration(3600), arcs=5, models=models, effort=effort)
        assert not run.measured


class TestScopingToParts:
    def test_through_part_narrows_only_the_prose(self) -> None:
        """The blueprint and every chapter plan still cover the whole story."""
        plan = plan_duration(10800, parts=3)
        whole = estimate_run(plan, arcs=9)
        first = estimate_run(plan, arcs=9, through_part=1)

        def calls(run, name):
            return next(x.calls for x in run.lines if x.pass_name == name)

        assert calls(first, "chapter") == 15
        assert calls(whole, "chapter") == 45
        assert calls(first, "chapter_outline") == calls(whole, "chapter_outline")

    def test_buying_one_part_costs_about_a_third(self) -> None:
        plan = plan_duration(10800, parts=3)
        whole = estimate_run(plan, arcs=9)
        first = estimate_run(plan, arcs=9, through_part=1)
        assert 0.3 < first.usd / whole.usd < 0.42

    def test_through_part_is_ignored_for_a_single_part_story(self) -> None:
        plan = plan_duration(10800)
        assert estimate_run(plan, arcs=6, through_part=1).usd == pytest.approx(
            estimate_run(plan, arcs=6).usd
        )


class TestOutlineEstimate:
    def test_it_is_three_calls(self) -> None:
        assert estimate_outline().calls == 3

    def test_it_is_cheap_enough_to_reroll(self) -> None:
        """The whole review-gate argument rests on this being small."""
        assert estimate_outline().usd < 1.0

    def test_dropping_the_originality_audit_drops_a_call(self) -> None:
        assert estimate_outline(run_originality=False).calls == 2


class TestDryRun:
    """A pre-flight, not just arithmetic: every cheap guard runs first."""

    PREMISE = "a soldier who inherits the memories of everyone he kills"

    def _run(self, tmp_path, *extra):
        names = tmp_path / "names.txt"
        names.write_text("title: Some Published Series\n", encoding="utf-8")
        return cli.invoke(
            app,
            [
                "generate",
                "-p",
                self.PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                str(names),
                "--dry-run",
                *extra,
            ],
        )

    def test_it_spends_nothing_and_writes_nothing(self, tmp_path) -> None:
        result = self._run(tmp_path)
        assert result.exit_code == 0, result.output
        assert "DRY RUN" in result.output
        assert not (tmp_path / "out").exists()

    def test_it_shows_the_bill(self, tmp_path) -> None:
        result = self._run(tmp_path, "--duration", "3h")
        assert "total" in result.output
        assert "$" in result.output

    def test_it_names_what_would_be_written(self, tmp_path) -> None:
        assert "writes" in self._run(tmp_path).output

    def test_it_catches_an_unusable_premise_for_free(self, tmp_path) -> None:
        """The premise guard normally lives inside the paid bible pass."""
        names = tmp_path / "names.txt"
        names.write_text("title: Some Published Series\n", encoding="utf-8")
        result = cli.invoke(
            app,
            [
                "generate",
                "-p",
                "a recap of a popular published series",
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                str(names),
                "--dry-run",
            ],
        )
        assert result.exit_code == 2
        assert "adapt an existing work" in result.output

    def test_it_warns_when_the_projection_exceeds_the_ceiling(self, tmp_path) -> None:
        result = self._run(tmp_path, "--duration", "3h", "--max-cost", "5")
        assert "OVER" in result.output

    def test_it_is_quiet_when_the_ceiling_is_comfortable(self, tmp_path) -> None:
        result = self._run(tmp_path, "--duration", "3h", "--max-cost", "500")
        assert "under" in result.output

    def test_a_multipart_dry_run_names_the_part_layout(self, tmp_path) -> None:
        result = self._run(tmp_path, "--duration", "3h", "--parts", "3")
        # Each part folder by name, never the `part_NN` placeholder it printed.
        joined = "".join(result.output.split())
        assert all(f"part_0{n}/" in joined for n in (1, 2, 3)) and "part_NN" not in joined
        assert "story.json" in result.output

    def test_it_states_the_repair_budget_the_figures_assume(self, tmp_path) -> None:
        """Forty-five chapters priced in twenty-seven regenerations and the
        run was allowed six, so the quote described repairs nobody made."""
        text = " ".join(self._run(tmp_path, "--duration", "3h", "--parts", "3").output.split())
        assert "up to 25 chapter regenerations" in text
        assert "price in about 25" in text

    def test_a_set_repair_budget_is_the_one_quoted(self, tmp_path) -> None:
        text = " ".join(
            self._run(tmp_path, "--duration", "3h", "--max-regenerations", "4").output.split()
        )
        assert "up to 4 chapter regenerations" in text
        assert "price in about 9" in text

    def test_the_defaults_carry_no_caveat(self, tmp_path) -> None:
        assert "rough guide" not in self._run(tmp_path).output

    def test_another_model_is_flagged_as_unmeasured(self, tmp_path) -> None:
        result = self._run(tmp_path, "--model", "claude-sonnet-5")
        assert result.exit_code == 0, result.output
        assert "rough guide" in result.output

    def test_another_effort_is_flagged_as_unmeasured(self, tmp_path) -> None:
        assert "rough guide" in self._run(tmp_path, "--effort", "medium").output

    def test_a_refused_backend_is_refused_rather_than_priced(
        self, tmp_path, refused_backend
    ) -> None:
        """The old `anthropic` printed an $8 projection for a run that would
        die on its first request, and the refusal is about the backend, not
        the default effort."""
        result = self._run(tmp_path, "--provider", "anthropic")
        assert result.exit_code == 2, result.output
        assert "refused for this test" in result.output
        assert "--effort applies" not in result.output
        assert "total" not in result.output, "no price for an unusable backend"

    def test_the_anthropic_backend_is_priced_and_flagged_as_derived(self, tmp_path) -> None:
        result = self._run(tmp_path, "--provider", "anthropic")
        assert result.exit_code == 0, result.output
        assert "rough guide" in result.output
        assert "derived from token arithmetic" in " ".join(result.output.split())

    def test_the_originality_audit_flag_reaches_the_price(self, tmp_path) -> None:
        """The dry run took --no-originality-audit and priced the call anyway."""
        result = self._run(tmp_path, "--no-originality-audit")
        assert result.exit_code == 0, result.output
        assert "originality" not in result.output.split("total")[0]

    def test_through_part_says_what_it_is_buying(self, tmp_path) -> None:
        result = self._run(tmp_path, "--duration", "3h", "--parts", "3", "--through-part", "1")
        assert "part 1 of 3" in result.output


class TestEstimateCommandAgrees:
    def test_the_free_command_quotes_the_same_model(self) -> None:
        """Two numbers for one story is worse than no number."""
        result = cli.invoke(app, ["estimate", "--duration", "3h"])
        assert result.exit_code == 0
        expected = estimate_run(plan_duration(10800), arcs=6).usd
        assert f"${expected:.0f}" in result.output

    def test_it_reports_time_as_well_as_money(self) -> None:
        assert "est. time" in cli.invoke(app, ["estimate"]).output

    def test_it_names_the_configuration_it_was_measured_on(self) -> None:
        output = cli.invoke(app, ["estimate"]).output
        assert MEASURED_MODEL in output
        assert f"effort {MEASURED_EFFORT}" in output


def test_every_pass_has_both_a_cost_and_a_time() -> None:
    """A pass in one table and not the other silently estimates as free."""
    assert set(MEASURED_USD) == set(MEASURED_SECONDS)
    assert set(DERIVED_USD) == set(DERIVED_SECONDS) == set(BASIS)
    assert not set(DERIVED_USD) & set(MEASURED_USD), "a pass is measured or it is not"


class TestTheUnmeasuredPasses:
    """Compaction (PRD 6.6) and the reconciliation audit (PRD 6.9) have not
    been through a measured run, so their lines say how they were priced."""

    @pytest.mark.parametrize(
        ("chapters", "expected"),
        [(5, 0), (9, 0), (10, 1), (15, 3), (20, 6), (30, 11), (45, 18)],
    )
    def test_compactions_follow_the_measured_crossing(self, chapters, expected) -> None:
        """The live run crossed the budget at about chapter nine of ten; each
        compaction brings the record back to 70% of it, about three chapters'
        growth. Its protagonist's `knows` passed the forty a prompt shows in
        chapter eight, and a list compacted down to its newest sixteen and
        eight merged passes forty again about four chapters later: a call of
        its own wherever the facts are not due too."""
        assert compactions_between(0, chapters) == expected

    def test_the_facts_and_the_lists_share_a_call_when_both_are_due(self) -> None:
        # Facts after chapters 9, 12, 15, 18; lists after 9, 13, 17.
        assert compactions_between(0, 10) == 1, "both due after chapter nine: one call"
        assert compactions_between(0, 19) == 6

    def test_a_resume_counts_only_the_stretch_it_writes(self) -> None:
        assert compactions_between(9, 15) == compactions_between(0, 15)
        assert compactions_between(15, 30) == compactions_between(0, 30) - compactions_between(
            0, 15
        )
        assert compactions_between(30, 30) == 0

    def test_the_three_hour_figure_carries_three_compactions(self) -> None:
        run = estimate_run(plan_duration(10800), arcs=6)
        line = next(x for x in run.lines if x.pass_name == "compaction")
        assert line.calls == 3 and line.basis == "derived"
        assert line.usd == pytest.approx(3 * DERIVED_USD["compaction"])

    def test_a_short_story_buys_none(self) -> None:
        run = estimate_run(plan_duration(3600), arcs=5)
        assert all(x.pass_name != "compaction" for x in run.lines)

    def test_the_web_can_tell_them_apart(self) -> None:
        payload = json.loads(
            cli.invoke(
                app, ["estimate", "--duration", "3h", "--chapter-workers", "2", "--json"]
            ).stdout
        )
        lines = {x["pass"]: x for x in payload["estimate"]["high"]["lines"]}
        assert lines["compaction"]["basis"] == "derived"
        assert lines["reconcile"]["basis"] == "approximated"
        assert lines["chapter"]["basis"] == "measured"
        assert payload["estimate"]["scope"]["chapter_workers"] == 2

    def test_a_person_is_told_too(self) -> None:
        text = " ".join(
            cli.invoke(
                app, ["estimate", "--duration", "3h", "--chapter-workers", "2"]
            ).output.split()
        )
        assert "unmeasured" in text and "derived from token arithmetic" in text
        assert "approximated by the measured audit call" in text

    def test_the_dry_run_prices_the_reconciliation_it_would_run(self, tmp_path) -> None:
        names = tmp_path / "names.txt"
        names.write_text("title: Some Published Series\n", encoding="utf-8")
        result = cli.invoke(
            app,
            [
                "generate",
                "-p",
                TestDryRun.PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                str(names),
                "--dry-run",
                "--json",
                "--duration",
                "3h",
                "--chapter-workers",
                "2",
            ],
        )
        assert result.exit_code == 0, result.output
        lines = {x["pass"]: x for x in json.loads(result.stdout)["estimate"]["high"]["lines"]}
        assert lines["reconcile"]["calls"] == 7, "eight arcs at the high end"


def test_the_measured_backend_is_the_identity() -> None:
    assert BACKEND_FACTORS["claude_cli"] == (1.0, 1.0)
