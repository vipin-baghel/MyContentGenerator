"""Assembling the structural gates' evidence.

The gates themselves are tested in test_gates.py against hand-built inputs.
This file tests the join that produces those inputs, which is where the real
defect was: every gate function worked, and the runner handed two of them
nothing, so they never ran and the report looked complete without them.

Two properties matter most here.

* A thread the outline promised and the prose never touched must still be
  checked. It is absent from the ledger, so a ledger-driven join would let
  exactly the worst case pass.
* An absent input must be reported. A structural gate that did not run is not
  a structural gate that passed.
"""

from __future__ import annotations

import pytest
from tests.test_bible import bible_payload
from tests.test_runner import outline_payload

from mnp_story.gate_inputs import build_gate_inputs
from mnp_story.ledger import Ledger
from mnp_story.models import ChapterPlan, Outline, StoryBible, ThreadState


@pytest.fixture
def bible() -> StoryBible:
    return StoryBible.model_validate(bible_payload()).finalise()


@pytest.fixture
def outline() -> Outline:
    return Outline.model_validate(outline_payload(arcs=3)).finalise()


def plans(*pairs: tuple[str, str]) -> list[ChapterPlan]:
    out = []
    for chapter_id, arc_id in pairs:
        plan = ChapterPlan.model_validate(
            {
                "title": f"Chapter {chapter_id}",
                "summary": "Something changes and it costs him.",
                "beats": ["a", "b"],
                "tier_at_chapter": "E",
            }
        )
        plan.chapter_id = chapter_id
        plan.arc_id = arc_id
        out.append(plan)
    return out


def ledger_with(*threads: ThreadState, tiers: dict[str, str] | None = None) -> Ledger:
    return Ledger(
        chapter_tiers=tiers or {"ch_01": "E"},
        threads={t.thread_id or t.label: t for t in threads},
    )


class TestEscalationInputs:
    def test_the_ladder_and_series_are_both_supplied(self, bible, outline) -> None:
        inputs = build_gate_inputs(
            bible=bible, outline=outline, ledger=ledger_with(), plans=plans()
        )
        assert inputs.tier_ladder == tuple(bible.power_system.tiers)
        assert inputs.chapter_tiers == {"ch_01": "E"}
        assert inputs.escalation_will_run

    def test_arcs_are_mapped_from_the_chapter_plans(self, bible, outline) -> None:
        inputs = build_gate_inputs(
            bible=bible,
            outline=outline,
            ledger=ledger_with(),
            plans=plans(("ch_01", "arc_1"), ("ch_02", "arc_1"), ("ch_03", "arc_2")),
        )
        assert inputs.arc_of_chapter == {
            "ch_01": "arc_1",
            "ch_02": "arc_1",
            "ch_03": "arc_2",
        }

    def test_no_bible_means_no_escalation_and_it_is_said_so(self, outline) -> None:
        inputs = build_gate_inputs(
            bible=None, outline=outline, ledger=ledger_with(), plans=None
        )
        assert not inputs.escalation_will_run
        assert any("escalation" in m for m in inputs.missing)

    def test_an_empty_series_is_reported_not_passed(self, bible, outline) -> None:
        inputs = build_gate_inputs(bible=bible, outline=outline, ledger=Ledger(), plans=None)
        assert not inputs.escalation_will_run
        assert any("per-chapter tiers" in m for m in inputs.missing)

    def test_the_final_tier_is_the_last_in_scope_arcs_tier_end(self, bible, outline) -> None:
        """An earlier part answers to its own last arc, not the story's."""
        inputs = build_gate_inputs(
            bible=bible,
            outline=outline,
            ledger=ledger_with(),
            plans=plans(("ch_01", "arc_1"), ("ch_02", "arc_2")),
        )
        assert (inputs.expected_end_tier, inputs.expected_end_arc) == ("D", "arc_2")

    def test_a_whole_story_is_held_to_the_outlines_last_tier_end(self, bible, outline) -> None:
        inputs = build_gate_inputs(bible=bible, outline=outline, ledger=ledger_with())
        assert inputs.expected_end_tier == "C"
        assert inputs.as_kwargs()["expected_end_tier"] == "C"

    def test_the_opening_tier_is_the_first_in_scope_arcs_start(self, bible, outline) -> None:
        """What a one-chapter opening arc is measured from."""
        whole = build_gate_inputs(bible=bible, outline=outline, ledger=ledger_with())
        assert whole.as_kwargs()["opening_tier"] == "F"
        later = build_gate_inputs(
            bible=bible,
            outline=outline,
            ledger=ledger_with(),
            plans=plans(("ch_03", "arc_2"), ("ch_04", "arc_3")),
        )
        assert later.opening_tier == "E"

    def test_no_outline_means_no_final_tier_and_it_is_said_so(self, bible) -> None:
        inputs = build_gate_inputs(bible=bible, outline=None, ledger=ledger_with())
        assert inputs.expected_end_tier == ""
        assert any("final tier" in m for m in inputs.missing)


class TestThreadInputs:
    def test_a_promised_thread_nobody_touched_is_still_checked(self, bible, outline) -> None:
        """The case a ledger-driven join would miss entirely."""
        inputs = build_gate_inputs(bible=bible, outline=outline, ledger=Ledger(), plans=None)
        assert [t["thread_id"] for t in inputs.threads] == ["what_it_wants"]
        assert inputs.threads[0]["status"] == "open"

    def test_ledger_state_overlays_the_registry_entry(self, bible, outline) -> None:
        ledger = ledger_with(
            ThreadState(
                thread_id="what_it_wants",
                label="what it wants",
                status="closed",
                resolved_in_chapter="ch_03",
                resolved_by_scene_id="0031",
            )
        )
        inputs = build_gate_inputs(
            bible=bible, outline=outline, ledger=ledger, plans=plans(("ch_03", "arc_2"))
        )
        row = inputs.threads[0]
        assert row["status"] == "closed"
        assert row["resolved_by_scene_id"] == "0031"

    def test_a_thread_matches_on_its_label_when_ids_differ(self, bible, outline) -> None:
        """Registry ids are derived; extracted ids are whatever the model said."""
        ledger = ledger_with(
            ThreadState(thread_id="thread_1", label="what it wants", status="open")
        )
        inputs = build_gate_inputs(bible=bible, outline=outline, ledger=ledger, plans=None)
        assert len(inputs.threads) == 1, "matched, not duplicated"

    def test_a_thread_only_the_prose_raised_is_kept(self, bible, outline) -> None:
        ledger = ledger_with(ThreadState(thread_id="who_pays", label="who pays", status="open"))
        ids = {
            t["thread_id"]
            for t in build_gate_inputs(
                bible=bible, outline=outline, ledger=ledger, plans=None
            ).threads
        }
        assert ids == {"what_it_wants", "who_pays"}

    def test_registry_threads_are_marked_as_promised(self, bible, outline) -> None:
        """The registry is the contract; what the prose invented is not.

        A run failed a part for leaving open a question the extraction pass
        raised in chapter nine — never promised to anyone, and ordinary
        storytelling for a blueprint with no scripted ending.
        """
        ledger = ledger_with(ThreadState(thread_id="who_pays", label="who pays", status="open"))
        rows = {
            t["thread_id"]: t["registered"]
            for t in build_gate_inputs(
                bible=bible, outline=outline, ledger=ledger, plans=None
            ).threads
        }
        assert rows == {"what_it_wants": True, "who_pays": False}

    def test_with_no_registry_everything_counts_as_promised(self, bible) -> None:
        """A bundle missing `outline.json` gets the conservative reading."""
        ledger = ledger_with(ThreadState(thread_id="who_pays", label="who pays", status="open"))
        rows = build_gate_inputs(bible=bible, outline=None, ledger=ledger, plans=None).threads
        assert all(t["registered"] for t in rows)

    def test_the_deadline_comes_from_the_registry(self, bible, outline) -> None:
        """`must_close_by_arc` is a 1-based position; the gate wants an arc id."""
        inputs = build_gate_inputs(bible=bible, outline=outline, ledger=Ledger(), plans=None)
        assert inputs.threads[0]["must_close_by_arc"] == "arc_3"

    def test_the_resolving_arc_is_derived_from_the_chapter(self, bible, outline) -> None:
        ledger = ledger_with(
            ThreadState(
                thread_id="what_it_wants",
                label="what it wants",
                status="closed",
                resolved_in_chapter="ch_03",
                resolved_by_scene_id="0031",
            )
        )
        inputs = build_gate_inputs(
            bible=bible, outline=outline, ledger=ledger, plans=plans(("ch_03", "arc_2"))
        )
        assert inputs.threads[0]["resolved_in_arc"] == "arc_2"

    def test_without_plans_the_deadline_check_is_skipped_not_guessed(
        self, bible, outline
    ) -> None:
        ledger = ledger_with(
            ThreadState(
                thread_id="what_it_wants",
                label="what it wants",
                status="closed",
                resolved_in_chapter="ch_03",
                resolved_by_scene_id="0031",
            )
        )
        inputs = build_gate_inputs(bible=bible, outline=outline, ledger=ledger, plans=None)
        assert inputs.threads[0]["resolved_in_arc"] == ""


class TestArcOrder:
    def test_arc_order_is_document_order(self, bible, outline) -> None:
        inputs = build_gate_inputs(bible=bible, outline=outline, ledger=Ledger(), plans=None)
        assert inputs.arc_order == ("arc_1", "arc_2", "arc_3")


class TestKwargs:
    def test_as_kwargs_matches_run_gates(self, bible, outline) -> None:
        """A rename in `run_gates` must not silently stop feeding a gate."""
        import inspect

        from mnp_story.gates import run_gates

        accepted = set(inspect.signature(run_gates).parameters)
        inputs = build_gate_inputs(
            bible=bible, outline=outline, ledger=ledger_with(), plans=plans()
        )
        assert set(inputs.as_kwargs()) <= accepted

    def test_every_evidence_parameter_of_run_gates_is_fed(self, bible, outline) -> None:
        """The other direction, which is the one that failed.

        `expected_end_tier` was a `run_gates` parameter that no caller ever
        supplied, so the final-tier check never ran outside its own unit
        test, and every report looked complete without it.
        """
        import inspect

        from mnp_story.gates import run_gates

        evidence = set(inspect.signature(run_gates).parameters) - {
            "script",
            "cfg",
            "story_scene_ids",
        }
        inputs = build_gate_inputs(
            bible=bible, outline=outline, ledger=ledger_with(), plans=plans()
        )
        assert evidence <= set(inputs.as_kwargs())
