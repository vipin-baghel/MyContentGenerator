"""What the deterministic gates judge, and when a clean report is not a pass.

* `validate` degrades a bare `pass` whenever evidence a structural check needs
  is missing — `outline.json`, the chapter plans — not only when a whole gate
  is skipped (story-bundle-14).
* The cliffhanger gate exempts only the story's last chapter, not each part's
  (story-bundle-15, web-screens-docs-4; PRD 3.4).
* A banned phrase matches on whole words (story-bundle-16).
* The escalation gate checks that plan and prose agree (PRD 6.8 gate 1,
  story-bundle-17).
"""

from __future__ import annotations

import json
import shutil

import pytest
from tests.conftest import make_script
from tests.test_runner import full_provider, make_plan, outline_payload, runner
from tests.test_validate import CLOSES_THE_THREAD

from mnp_story.bundle import write_bundle
from mnp_story.gate_inputs import build_gate_inputs
from mnp_story.gates import (
    GateConfig,
    gate_banned_phrases,
    gate_cliffhangers,
    gate_escalation,
)
from mnp_story.validate import load_sidecars, validate_bundle

LADDER = ("F", "E", "D", "C", "B")

#: Soft gates relaxed so the stub prose passes them: what is under test is
#: whether a clean report reads as `pass`, which needs a clean report.
LENIENT = GateConfig(
    max_ngram_repeats=10_000,
    min_scene_length_cv=0.0,
    duration_tolerance=100.0,
    require_cliffhangers=False,
    protected_names=("Zzyzx Quorvane",),
)


@pytest.fixture
def bundle(tmp_path):
    provider = full_provider(
        outline=[outline_payload(arcs=2)],
        ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
    )
    result = runner(provider).run("premise")
    path = tmp_path / "abundle"
    write_bundle(path, result, make_plan(2), premise="p", generator="g", models={})
    return path


class TestMissingEvidenceIsNeverABarePass:
    def test_a_complete_bundle_can_pass(self, bundle) -> None:
        result = validate_bundle(bundle, write=False, gate_config=LENIENT)
        assert result.not_checked == []
        assert result.verdict == "pass"

    def test_without_its_plans_it_does_not(self, bundle) -> None:
        shutil.rmtree(bundle / ".work")
        result = validate_bundle(bundle, write=False, gate_config=LENIENT)
        assert result.structural_gates_ran, "both structural gates still ran"
        assert any(".work/*.plan.json" in m for m in result.not_checked)
        assert result.verdict == "pass_with_warnings"
        assert result.degraded

    def test_without_its_outline_it_does_not(self, bundle) -> None:
        (bundle / "outline.json").unlink()
        result = validate_bundle(bundle, write=False, gate_config=LENIENT)
        assert any("outline.json" in m for m in result.not_checked)
        assert result.verdict == "pass_with_warnings"

    def test_the_command_says_why(self, bundle) -> None:
        from typer.testing import CliRunner

        from mnp_story.cli import app

        (bundle / "outline.json").unlink()
        out = CliRunner().invoke(app, ["validate", str(bundle), "--dry-run"]).output
        assert "not checked" in out and "outline.json" in out


class TestTheCliffhangerExemptionIsTheStorys:
    def test_a_part_the_story_continues_past_owes_one(self) -> None:
        script = make_script(chapter_overrides={4: {"cliffhanger": None}})
        judged = gate_cliffhangers(script, GateConfig(), story_continues=True)
        assert not judged.passed
        assert judged.offending_chapters == [script.chapters[-1].chapter_id]
        assert judged.stats["last_exempt"] is False

    def test_the_storys_last_chapter_does_not(self) -> None:
        script = make_script(chapter_overrides={4: {"cliffhanger": None}})
        judged = gate_cliffhangers(script, GateConfig())
        assert judged.passed and judged.stats["last_exempt"] is True

    def test_the_inputs_know_where_the_part_sits(self, tmp_path) -> None:
        from tests.test_parts import make_plan as part_plan
        from tests.test_parts import run as run_parts

        from mnp_story.bundle import write_story

        write_story(
            tmp_path / "saga", run_parts(), part_plan(), premise="p", generator="g", models={}
        )
        first = load_sidecars(tmp_path / "saga" / "part_01")
        last = load_sidecars(tmp_path / "saga" / "part_02")
        kwargs = dict(bible=first.bible, outline=first.outline, ledger=first.ledger)
        assert build_gate_inputs(**kwargs, plans=first.plans).story_continues
        assert not build_gate_inputs(
            bible=last.bible, outline=last.outline, ledger=last.ledger, plans=last.plans
        ).story_continues

    def test_validate_fails_a_part_whose_closing_hook_was_deleted(self, tmp_path) -> None:
        from tests.test_parts import make_plan as part_plan
        from tests.test_parts import run as run_parts

        from mnp_story.bundle import write_story

        root = tmp_path / "saga"
        write_story(root, run_parts(), part_plan(), premise="p", generator="g", models={})
        for part in ("part_01", "part_02"):
            data = json.loads((root / part / "script.json").read_text("utf-8"))
            data["chapters"][-1].pop("cliffhanger", None)
            (root / part / "script.json").write_text(json.dumps(data), encoding="utf-8")

        def cliffs(part):
            result = validate_bundle(root / part, write=False)
            return next(g for g in result.gates.results if g.name == "cliffhangers")

        assert not cliffs("part_01").passed, "part one's video must end on a hook"
        assert cliffs("part_02").passed, "the story's last chapter is exempt"

    def test_the_run_gates_an_earlier_part_the_same_way(self) -> None:
        from tests.test_parts import run as run_parts

        result = run_parts()
        early = next(g for g in result.parts[0].gates.results if g.name == "cliffhangers")
        late = next(g for g in result.parts[1].gates.results if g.name == "cliffhangers")
        assert early.stats["last_exempt"] is False
        assert late.stats["last_exempt"] is True


def _narrated(text: str):
    script = make_script()
    payload = script.model_dump(mode="json")
    payload["chapters"][0]["scenes"][2]["narration"] = text
    return type(script).model_validate(payload)


class TestBannedPhrasesMatchWholeWords:
    CFG = GateConfig(banned_phrases=("it was at that moment", "sent shivers down"))

    @pytest.mark.parametrize(
        "text",
        [
            "The bandit was at that moment counting the coins in the lamplight.",
            "The absent shivers downriver meant nothing to the ferryman tonight.",
        ],
    )
    def test_a_phrase_inside_longer_words_is_not_a_hit(self, text) -> None:
        assert gate_banned_phrases(_narrated(text), self.CFG).passed

    def test_the_phrase_itself_still_is(self) -> None:
        judged = gate_banned_phrases(
            _narrated("It was at that moment the gate fell and the city went dark."),
            self.CFG,
        )
        assert not judged.passed
        assert judged.stats["hits"] == 1


class TestPlanAndProseAgree:
    def _gate(self, recorded: str, planned: str, **kw):
        script = make_script(chapters=4)
        ids = [c.chapter_id for c in script.chapters]
        tiers = dict(zip(ids, recorded, strict=True))
        crossings = {}
        previous = "F"
        for cid, tier in zip(ids, planned, strict=True):
            crossings[cid] = (previous, tier)
            previous = tier
        return gate_escalation(
            script,
            GateConfig(),
            tier_ladder=LADDER,
            chapter_tiers=tiers,
            planned_crossings=crossings,
            **kw,
        )

    def test_a_planned_crossing_the_prose_never_made_fails(self) -> None:
        """The finding's case: plan crosses E to D in ch_02; prose waits until ch_03."""
        judged = self._gate("EEDD", "EDDD", expected_end_tier="D")
        assert not judged.passed
        assert judged.offending_chapters == ["ch_02"]
        assert "the plan crosses from E to D" in str(judged.findings[0])

    def test_agreement_passes(self) -> None:
        assert self._gate("EDDC", "EDDC").passed

    def test_a_crossing_a_chapter_early_is_the_proses_call(self) -> None:
        judged = self._gate("EDDD", "EEDD")
        assert judged.passed, judged.findings

    def test_a_partial_climb_is_the_proses_call(self) -> None:
        """The plan jumps two rungs, the prose one: it rose, so it agrees."""
        judged = self._gate("EDDD", "ECCC")
        assert judged.passed, judged.findings

    def test_without_plans_the_check_is_not_claimed(self) -> None:
        script = make_script(chapters=4)
        judged = gate_escalation(
            script,
            GateConfig(),
            tier_ladder=LADDER,
            chapter_tiers={"ch_01": "E", "ch_02": "D", "ch_03": "D", "ch_04": "C"},
        )
        assert judged.stats["plan_checked"] is False

    def test_the_inputs_carry_the_plans(self, bundle) -> None:
        found = load_sidecars(bundle)
        inputs = build_gate_inputs(
            bible=found.bible, outline=found.outline, ledger=found.ledger, plans=found.plans
        )
        first = inputs.planned_crossings["ch_01"]
        assert first[0] == found.outline.arcs[0].tier_start
        assert inputs.as_kwargs()["planned_crossings"] == inputs.planned_crossings

    def test_validate_fails_a_bundle_whose_prose_missed_its_crossing(self, bundle) -> None:
        data = json.loads((bundle / "continuity.json").read_text("utf-8"))
        data["chapter_tiers"]["ch_02"] = data["chapter_tiers"]["ch_01"]
        (bundle / "continuity.json").write_text(json.dumps(data), encoding="utf-8")
        result = validate_bundle(bundle, write=False)
        escalation = next(g for g in result.gates.results if g.name == "escalation")
        assert any("the plan crosses" in str(f) for f in escalation.findings)
