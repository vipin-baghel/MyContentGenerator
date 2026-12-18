"""Gate 7 rewrites above 10%, and a rule a sample floor skipped says so.

PRD 6.8 row 7: no sentence opener above 6%; on failure "Warn; regenerate
above 10%". The gate computed `stats["regenerate"]` and nothing read it: its
findings named no chapter, `chapters_to_regenerate` collects only findings
that do, and the gate rounds stop when there is no target — so a severe skew
was reported and never repaired. Above 10% the dominant opener is now
addressed to the chapters using it most, a bounded few, and each rewrite is
told which word to vary. At 6-10% it stays a warning; under
`--gate-failure warn` nothing is rewritten, as for every soft gate.

And a gate skipped for a small sample read as passed: the repetition ratio
under 5,000 n-grams, the opener share under 200 sentences. CLAUDE.md: a gate
that did not run is not a gate that passed. Each such rule is now listed as
`not_judged` in every rendering of the report — without degrading the
verdict, since a sample floor is the rule working as designed on a short
part, not missing evidence.

Every provider is stubbed; nothing here spends or reaches the network.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from tests.conftest import make_script
from tests.test_cli_json import PREMISE, events, names  # noqa: F401
from tests.test_gate_rounds import NO_WAIT, closes, plan, provider, rewrites, states
from tests.test_runner import PROTECTED, full_provider, make_plan, outline_payload, runner
from typer.testing import CliRunner

from mnp_core.infra.costs import CostTracker
from mnp_story.bundle import gate_payload, write_bundle
from mnp_story.cli import app
from mnp_story.gates import (
    MAX_OPENER_REWRITES,
    GateConfig,
    GateReport,
    gate_repetition,
    gate_sentence_openers,
    run_gates,
)
from mnp_story.runner import RunBudget, StoryRunner

cli = CliRunner()

SCENES = 12
#: The opener these tests plant. Lower-case, as the gate folds it.
THEN = "then"


def narrations(tag: str, then: dict[int, int] | int = 0, *, scenes: int = SCENES) -> list[str]:
    """Three sentences a scene, every opener and word unique to its tag and
    place — so no other gate (repetition, pacing) picks a chapter — except
    that `then[i]` of scene i's sentences open with "Then"."""
    out = []
    for i in range(scenes):
        planted = then if isinstance(then, int) else then.get(i, 0)
        sentences = []
        for k in range(3):
            body = " ".join(f"{tag}{i}x{k}y{j}" for j in range(2 + ((i + k) % 4) * 3))
            opener = "Then" if k < planted else f"{tag.upper()}{i}o{k}"
            sentences.append(f"{opener} {body}.")
        out.append(" ".join(sentences))
    return out


def prose(tag: str, then: dict[int, int] | int = 0) -> dict:
    """A prose payload of `narrations`, in the shape the prose pass returns."""
    return {
        "scenes": [
            {
                "narration": text,
                "image_prompt": "a lone figure at a sealing gate, rain, low angle",
                "characters_present": ["Noh Kiyan"],
                "beat_index": min(i, 2),
                "emphasis": "hook" if i == 0 else "build",
            }
            for i, text in enumerate(narrations(tag, then))
        ]
    }


def script_of(*chapters: list[str]):
    return make_script(
        chapters=len(chapters),
        scenes_per_chapter=SCENES,
        chapter_overrides={i: {"narrations": n} for i, n in enumerate(chapters, start=1)},
    )


#: The floor down to what these small scripts hold: 72 sentences.
SMALL = GateConfig(min_sentences_for_opener_gate=50)


# -- the gate ---------------------------------------------------------------------


class TestTheGateAddressesASevereSkew:
    def test_above_ten_percent_the_heaviest_chapter_is_named(self) -> None:
        # 24 of 72 sentences: 33%.
        result = gate_sentence_openers(script_of(narrations("a", 2), narrations("b")), SMALL)
        assert not result.passed
        assert result.stats["regenerate"] is True
        assert result.offending_chapters == ["ch_01"]
        assert GateReport([result]).chapters_to_regenerate() == ["ch_01"]

    def test_the_rewrite_is_told_which_opener_to_vary(self) -> None:
        result = gate_sentence_openers(script_of(narrations("a", 2), narrations("b")), SMALL)
        report = GateReport([result])
        told = report.instructions_for("ch_01")
        assert any(f"Open far fewer sentences with '{THEN}'" in t for t in told)
        assert any("24 of this chapter's 36 sentences" in t for t in told)
        # A chapter not addressed still hears the part-wide finding.
        assert report.instructions_for("ch_02") == [
            f"sentence_openers: 33.3% of sentences open with '{THEN}' (24 of 72)"
        ]

    def test_the_addressed_finding_reads_as_the_gates_other_findings(self) -> None:
        """A report reads the chapter's own share in the gate's usual words
        (which the web module's translation already matches)."""
        result = gate_sentence_openers(script_of(narrations("a", 2), narrations("b")), SMALL)
        [payload] = gate_payload(GateReport([result]))
        assert payload["findings"] == [
            f"33.3% of sentences open with '{THEN}' (24 of 72)",
            f"[ch_01] 66.7% of sentences open with '{THEN}' (24 of 36)",
        ]

    def test_only_as_many_chapters_as_bring_it_to_the_line(self) -> None:
        # ch_01 holds 24, ch_02 2: rewriting ch_01 alone takes it under 10%.
        result = gate_sentence_openers(
            script_of(narrations("a", 2), narrations("b", {0: 1, 1: 1})), SMALL
        )
        assert result.offending_chapters == ["ch_01"]

    def test_never_more_than_the_bound(self) -> None:
        chapters = [narrations(tag, 3) for tag in "abcdef"]
        result = gate_sentence_openers(script_of(*chapters), SMALL)
        assert result.stats["regenerate"] is True
        assert len(result.offending_chapters) == MAX_OPENER_REWRITES == 3
        # Ties in document order.
        assert result.offending_chapters == ["ch_01", "ch_02", "ch_03"]

    def test_most_uses_first(self) -> None:
        result = gate_sentence_openers(
            script_of(
                narrations("a", {0: 1}),
                narrations("b", 3),
                narrations("c", 1),
                narrations("d", 2),
            ),
            SMALL,
        )
        assert result.offending_chapters[:2] == ["ch_02", "ch_04"]

    def test_a_chapter_already_within_the_share_is_not_bought(self) -> None:
        """One use in 36 sentences is under 6%: rewriting it saves nothing."""
        result = gate_sentence_openers(
            script_of(
                *[narrations(tag, {0: 3, 1: 3, 2: 3}) for tag in "ab"], narrations("c", {0: 1})
            ),
            SMALL,
        )
        assert "ch_03" not in result.offending_chapters


class TestAModestSkewStaysAWarning:
    def test_at_seven_percent_no_chapter_is_named(self) -> None:
        # 5 of 72: 6.9%, over the 6% limit and under the 10% line.
        result = gate_sentence_openers(
            script_of(narrations("a", {0: 1, 1: 1, 2: 1}), narrations("b", {0: 1, 1: 1})),
            SMALL,
        )
        assert not result.passed
        assert result.stats["regenerate"] is False
        assert result.offending_chapters == []
        assert GateReport([result]).chapters_to_regenerate() == []


# -- the gate rounds --------------------------------------------------------------


def _runner(prov, **kw) -> StoryRunner:
    return StoryRunner(
        provider=prov,
        plan=plan(),
        costs=CostTracker(),
        retry=NO_WAIT,
        budget=RunBudget(max_total_regenerations=6, max_gate_rounds=1),
        # Duration off: stub chapters are a tenth of their planned length.
        gate_config=GateConfig(duration_tolerance=1000.0, min_sentences_for_opener_gate=50),
        protected=PROTECTED,
        arcs_range=(2, 2),
        **kw,
    )


def _provider(ch_01: list[dict]):
    return provider(
        prose={"ch_01": ch_01, "ch_02": [prose("b")]},
        ledger={"ch_01": [states()], "ch_02": [closes("what it wants", "0014")]},
    )


class TestTheGateRoundsActOnIt:
    def test_above_ten_percent_the_chapter_is_rewritten(self) -> None:
        prov = _provider([prose("a", 2), prose("r")])
        result = _runner(prov).run("premise")
        (prompt,) = rewrites(prov, "ch_01")
        assert f"Open far fewer sentences with '{THEN}'" in prompt
        assert not rewrites(prov, "ch_02")
        assert result.regenerations == 1
        assert result.chapters[0].scenes[0].narration.startswith("R0o0")
        [gate] = [g for g in result.parts[0].gates.results if g.name == "sentence_openers"]
        assert gate.passed

    def test_at_seven_percent_nothing_is_rewritten(self) -> None:
        prov = _provider([prose("a", {0: 1, 1: 1, 2: 1, 3: 1, 4: 1})])
        result = _runner(prov).run("premise")
        assert prov.count("prose") == 2, "no rewrite bought"
        assert result.regenerations == 0
        [gate] = [g for g in result.parts[0].gates.results if g.name == "sentence_openers"]
        assert not gate.passed, "still reported"
        assert result.gate_verdict == "pass_with_warnings"

    def test_warn_rewrites_nothing_whatever_the_skew(self) -> None:
        prov = _provider([prose("a", 2)])
        result = _runner(prov, gate_policy="warn").run("premise")
        assert prov.count("prose") == 2
        assert result.regenerations == 0
        assert result.gate_verdict == "pass_with_warnings"


# -- a rule a sample floor skipped ------------------------------------------------


class TestASkippedRuleIsSaid:
    def test_the_opener_share_under_its_floor(self) -> None:
        script = script_of(narrations("a"), narrations("b"))
        result = gate_sentence_openers(script, GateConfig())
        assert result.passed and result.stats["skipped"] == "sample too small"
        [why] = result.not_judged
        assert "not judged" in why and "sample is too small" in why
        assert "72 sentences" in why and "200" in why

    def test_the_repetition_ratio_under_its_floor(self) -> None:
        result = gate_repetition(script_of(narrations("a"), narrations("b")), GateConfig())
        assert result.passed and result.stats["ratio_applied"] is False
        [why] = result.not_judged
        assert "repetition ratio" in why and "sample is too small" in why
        assert "5,000" in why

    def test_a_judged_rule_lists_nothing(self) -> None:
        cfg = GateConfig(min_ngrams_for_ratio=10, min_sentences_for_opener_gate=10)
        script = script_of(narrations("a"), narrations("b"))
        assert gate_repetition(script, cfg).not_judged == ()
        assert gate_sentence_openers(script, cfg).not_judged == ()

    def test_it_never_degrades_the_verdict(self) -> None:
        """Every short part would read `pass_with_warnings` if it did."""
        script = script_of(narrations("a"), narrations("b"))
        report = GateReport(
            [gate_repetition(script, GateConfig()), gate_sentence_openers(script, GateConfig())]
        )
        assert [line.split(":")[0] for line in report.not_judged] == [
            "repetition",
            "sentence_openers",
        ]
        assert report.not_run == ()
        for policy in ("regenerate", "warn", "fail"):
            assert report.verdict_under(policy) == "pass"

    def test_it_is_in_the_reports_payload(self) -> None:
        script = script_of(narrations("a"), narrations("b"))
        result = gate_sentence_openers(script, GateConfig())
        [payload] = gate_payload(GateReport([result]))
        assert payload["passed"] is True
        assert payload["not_judged"] == list(result.not_judged)


def _short_bundle(tmp_path):
    from tests.test_validate import CLOSES_THE_THREAD

    prov = full_provider(
        outline=[outline_payload(arcs=2)],
        ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
    )
    result = runner(prov).run("premise")
    path = tmp_path / "bundle"
    write_bundle(path, result, make_plan(2), premise="p", generator="g", models={})
    return path


class TestEveryRenderingSaysIt:
    def test_quality_report_json(self, tmp_path) -> None:
        bundle = _short_bundle(tmp_path)
        report = json.loads((bundle / "quality_report.json").read_text(encoding="utf-8"))
        by_name = {g["name"]: g for g in report["gates"]}
        assert "sample is too small" in by_name["repetition"]["not_judged"][0]
        assert "sample is too small" in by_name["sentence_openers"]["not_judged"][0]

    def test_validate_json_and_its_report(self, tmp_path) -> None:
        bundle = _short_bundle(tmp_path)
        out = cli.invoke(app, ["validate", str(bundle), "--json"])
        [payload] = json.loads(out.stdout)["bundles"]
        by_name = {g["name"]: g for g in payload["gates"]}
        assert by_name["sentence_openers"]["not_judged"]
        assert by_name["repetition"]["not_judged"]
        # It is not a reason the verdict was degraded.
        assert not any("sample" in r for r in payload["not_checked"])
        written = json.loads((bundle / "validation_report.json").read_text(encoding="utf-8"))
        assert {g["name"]: g["not_judged"] for g in written["gates"]}["repetition"]

    def test_validate_console(self, tmp_path) -> None:
        bundle = _short_bundle(tmp_path)
        out = cli.invoke(app, ["validate", str(bundle), "--dry-run"])
        text = " ".join(out.stdout.split())
        assert "not judged repetition: the repetition ratio" in text
        assert "not judged sentence_openers:" in text

    def test_show_gates(self, tmp_path) -> None:
        bundle = _short_bundle(tmp_path)
        shown = cli.invoke(app, ["show", str(bundle), "--what", "gates", "--json"])
        [stamp] = json.loads(shown.stdout)["gates"]
        assert {g["name"]: g for g in stamp["gates"]}["repetition"]["not_judged"]
        text = " ".join(
            cli.invoke(app, ["show", str(bundle), "--what", "gates"]).stdout.split()
        )
        assert "not judged the repetition ratio" in text


def _finished(report: GateReport):
    """Just enough of a StoryResult for generate's two renderings."""
    part = SimpleNamespace(
        number=1, is_written=True, gates=report, gate_verdict=report.verdict, total_words=3600
    )
    return SimpleNamespace(
        bible=SimpleNamespace(title="The Test Title"),
        outline=SimpleNamespace(arcs=[1, 2]),
        chapters=[1, 2],
        total_words=3600,
        parts=[part],
        pending_parts=[],
        is_multipart=False,
        gate_verdict=report.verdict,
        contradictions_fixed=0,
        regenerations=0,
        warnings=[],
        skipped_repairs=[],
        skipped_this_run=[],
        force_cleanup=None,
        ledger=SimpleNamespace(appearances={}),
        cast_demotions=[],
        cast_promotions=[],
        gate_stop=None,
        compactions=0,
        compactions_total=0,
        reconciliation=None,
    )


class TestGenerateSaysIt:
    def _generate(self, tmp_path, names, monkeypatch):  # noqa: F811
        report = run_gates(script_of(narrations("a"), narrations("b")), GateConfig())
        monkeypatch.setattr(StoryRunner, "run", lambda self, *a, **k: _finished(report))
        monkeypatch.setattr("mnp_story.cli.write_story", lambda *a, **k: [object()])
        return report, cli.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--yes",
                "--log-json",
            ],
        )

    def test_in_run_finish_and_on_screen(self, tmp_path, names, monkeypatch) -> None:  # noqa: F811
        report, result = self._generate(tmp_path, names, monkeypatch)
        assert result.exit_code == 0, result.output
        [finish] = events(result, "run.finish")
        assert finish["not_judged"] == report.not_judged
        assert not any("sample" in r for r in finish["not_checked"])
        text = " ".join(result.stdout.split())
        assert "not judged repetition:" in text
        assert "not judged sentence_openers:" in text
