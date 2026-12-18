"""Pass 1b. PRD section 6.3.

With no scripted ending in the bible, this pass carries the trajectory. Its
validation is therefore the thing standing between a broken escalation ladder
and a six-hour render of a story where nothing escalates — so each rule gets a
test that plants exactly that defect.
"""

from __future__ import annotations

import pytest
from tests.test_bible import TIERS, StubProvider, bible_payload

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import StoryStructureError
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.results import LLMResult, Usage
from mnp_story.duration import plan_duration
from mnp_story.models import Outline, StoryBible
from mnp_story.outline import generate_outline, validate_outline

NO_WAIT = RetryConfig(max_attempts=2, initial_wait_s=0, max_wait_s=0, jitter_s=0)


@pytest.fixture
def bible() -> StoryBible:
    return StoryBible.model_validate(bible_payload()).finalise()


@pytest.fixture
def plan():
    return plan_duration(10800)


def arc(i: int, start: str, end: str, *, chapters: int = 3, s0: int = 2, s1: int = 4) -> dict:
    return {
        "title": f"Arc {i}",
        "goal": "Survive the thing that kills the party",
        "antagonist": "The statues of the sunken reliquary",
        "escalation": "A routine clear becomes a sealed death trap",
        "climax": "He accepts the contract as the last survivor",
        "payoff": "He walks out alive and re-ranked",
        "tier_start": start,
        "tier_end": end,
        "stakes_start": s0,
        "stakes_end": s1,
        "chapter_count": chapters,
    }


def thread(label: str = "what_the_ledger_wants", opened: int = 1, close_by: int = 4) -> dict:
    return {
        "label": label,
        "question": "What does the ledger actually want from him?",
        "importance": "major",
        "opened_in_arc": opened,
        "must_close_by_arc": close_by,
    }


def outline_payload(arcs=None, threads=None) -> dict:
    return {
        "arcs": arcs
        or [
            arc(1, "F", "E", chapters=4),
            arc(2, "E", "C", chapters=4),
            arc(3, "C", "A", chapters=4),
            arc(4, "A", "Sovereign", chapters=3),
        ],
        "thread_registry": threads if threads is not None else [thread()],
    }


def built(payload: dict) -> Outline:
    return Outline.model_validate(payload).finalise()


class TestFinalise:
    def test_arc_ids_are_assigned_by_position(self) -> None:
        assert built(outline_payload()).arc_ids == ["arc_1", "arc_2", "arc_3", "arc_4"]

    def test_thread_ids_are_slugified_from_labels(self) -> None:
        threads = [thread("What the Ledger Wants!"), thread("who built it", 2, 4)]
        ids = [t.thread_id for t in built(outline_payload(threads=threads)).thread_registry]
        assert ids == ["what_the_ledger_wants", "who_built_it"]

    def test_duplicate_labels_get_distinct_ids(self) -> None:
        threads = [thread("the debt"), thread("the debt", 2, 4)]
        ids = [t.thread_id for t in built(outline_payload(threads=threads)).thread_registry]
        assert ids == ["the_debt", "the_debt_2"]

    def test_model_is_not_asked_for_arc_ids(self) -> None:
        from mnp_story.schemas import json_schema_for

        items = json_schema_for(Outline)["properties"]["arcs"]["items"]
        assert "arc_id" not in items.get("required", [])

    def test_two_arcs_minimum(self) -> None:
        with pytest.raises(Exception, match="at least two arcs"):
            built(outline_payload(arcs=[arc(1, "F", "E")]))


class TestValidation:
    def test_clean_outline_has_no_problems(self, bible, plan) -> None:
        assert validate_outline(built(outline_payload()), bible, plan) == []

    def test_tier_off_the_ladder_is_caught(self, bible, plan) -> None:
        arcs = [arc(1, "F", "Godhood"), arc(2, "Godhood", "Sovereign")]
        problems = validate_outline(built(outline_payload(arcs=arcs)), bible, plan)
        assert any("not one of the power system tiers" in p for p in problems)

    def test_tier_regression_is_caught(self, bible, plan) -> None:
        arcs = [arc(1, "F", "C"), arc(2, "C", "E"), arc(3, "E", "Sovereign")]
        problems = validate_outline(built(outline_payload(arcs=arcs)), bible, plan)
        assert any("goes backwards" in p for p in problems)

    def test_flat_arc_is_caught(self, bible, plan) -> None:
        """An arc that ends on the tier it opened is an arc where nothing happened."""
        arcs = [arc(1, "F", "F"), arc(2, "F", "Sovereign")]
        problems = validate_outline(built(outline_payload(arcs=arcs)), bible, plan)
        assert any("must gain at least one tier" in p for p in problems)

    def test_broken_handoff_is_caught(self, bible, plan) -> None:
        arcs = [arc(1, "F", "E"), arc(2, "B", "Sovereign")]
        problems = validate_outline(built(outline_payload(arcs=arcs)), bible, plan)
        assert any("must begin where the previous one finished" in p for p in problems)

    def test_no_overall_escalation_is_caught(self, bible, plan) -> None:
        arcs = [arc(1, "C", "D"), arc(2, "D", "C")]
        problems = validate_outline(built(outline_payload(arcs=arcs)), bible, plan)
        assert any("no overall escalation" in p for p in problems)

    def test_flat_stakes_are_caught_by_the_model(self) -> None:
        """Stakes are a separate axis from power and must also rise."""
        with pytest.raises(Exception, match="stakes_end"):
            built(outline_payload(arcs=[arc(1, "F", "E", s0=5, s1=5), arc(2, "E", "S")]))

    def test_empty_thread_registry_is_caught(self, bible, plan) -> None:
        problems = validate_outline(built(outline_payload(threads=[])), bible, plan)
        assert any("thread_registry is empty" in p for p in problems)

    def test_thread_closing_before_it_opens_is_caught(self, bible, plan) -> None:
        threads = [thread("late", opened=3, close_by=1)]
        problems = validate_outline(built(outline_payload(threads=threads)), bible, plan)
        assert any("does not open until" in p for p in problems)

    def test_thread_referencing_a_missing_arc_is_caught(self, bible, plan) -> None:
        threads = [thread("far", opened=1, close_by=11)]
        problems = validate_outline(built(outline_payload(threads=threads)), bible, plan)
        assert any("beyond the" in p for p in problems)

    def test_chapter_total_far_off_target_is_caught(self, bible, plan) -> None:
        arcs = [arc(1, "F", "E", chapters=1), arc(2, "E", "Sovereign", chapters=1)]
        problems = validate_outline(built(outline_payload(arcs=arcs)), bible, plan)
        assert any("chapter_count sums to" in p for p in problems)

    def test_chapter_total_near_target_is_accepted(self, bible, plan) -> None:
        """Arcs are story units, not arithmetic ones; near enough is enough."""
        arcs = [arc(1, "F", "E", chapters=7), arc(2, "E", "Sovereign", chapters=7)]
        problems = validate_outline(built(outline_payload(arcs=arcs)), bible, plan)
        assert not any("chapter_count" in p for p in problems)

    def test_problems_are_phrased_for_a_model_to_act_on(self, bible, plan) -> None:
        arcs = [arc(1, "F", "Godhood"), arc(2, "Godhood", "Sovereign")]
        problems = validate_outline(built(outline_payload(arcs=arcs)), bible, plan)
        assert all((p and p[0].islower()) or p[0].isalpha() for p in problems)
        assert any("Use one of those strings exactly" in p for p in problems)


class TestGeneration:
    def _run(self, provider, bible, plan, **kw):
        # The fixtures hold two to four arcs; the arc count is held to the
        # requested range (`test_fix_stage1_prompts`), so ask for theirs.
        kw.setdefault("arcs_range", (2, 4))
        return generate_outline(
            bible, plan, provider=provider, model="test-model", retry=NO_WAIT, **kw
        )

    def test_happy_path(self, bible, plan) -> None:
        result = self._run(StubProvider(outline_payload()), bible, plan)
        assert result.attempts == 1
        assert result.outline.arc_ids[0] == "arc_1"

    def test_prompt_carries_the_exact_tier_strings(self, bible, plan) -> None:
        provider = StubProvider(outline_payload())
        self._run(provider, bible, plan)
        user = provider.calls[0]["user"]
        assert " < ".join(TIERS) in user
        assert bible.hook in user

    def test_antagonists_stay_inside_the_cast(self, bible, plan) -> None:
        """ "A different antagonist each arc" invented a person per arc for a
        cast of four, and no later pass could draw any of them."""
        provider = StubProvider(outline_payload())
        self._run(provider, bible, plan)
        system = " ".join(provider.calls[0]["system"].split())
        assert "describe them by role" in system
        assert "cast is fixed by the blueprint" in system

    def test_prompt_states_the_chapter_target(self, bible, plan) -> None:
        provider = StubProvider(outline_payload())
        self._run(provider, bible, plan)
        assert str(plan.chapter_count) in provider.calls[0]["user"]

    def test_structural_failure_triggers_one_repair(self, bible, plan) -> None:
        broken = outline_payload(arcs=[arc(1, "F", "F"), arc(2, "F", "Sovereign")])
        provider = StubProvider(broken, outline_payload())
        result = self._run(provider, bible, plan)

        assert result.attempts == 2
        repair = provider.calls[1]["user"]
        assert "STRUCTURAL PROBLEMS" in repair
        assert "must gain at least one tier" in repair

    def test_two_failures_abort_before_any_chapter_is_written(self, bible, plan) -> None:
        """One LLM call to catch it here; the whole run to catch it later."""
        broken = outline_payload(arcs=[arc(1, "F", "F"), arc(2, "F", "Sovereign")])
        provider = StubProvider(broken, dict(broken))
        with pytest.raises(StoryStructureError, match="at least one tier"):
            self._run(provider, bible, plan)

    def test_schema_violation_also_repairs(self, bible, plan) -> None:
        provider = StubProvider({"arcs": []}, outline_payload())
        assert self._run(provider, bible, plan).attempts == 2

    def test_costs_are_attributed(self, bible, plan) -> None:
        costs = CostTracker()
        broken = outline_payload(arcs=[arc(1, "F", "F"), arc(2, "F", "Sovereign")])
        self._run(StubProvider(broken, outline_payload()), bible, plan, costs=costs)
        assert costs.by_stage["outline"] > 0
        assert costs.by_stage["outline_repair"] > 0


def test_stub_provider_contract() -> None:
    """Guards the shared stub: a silent signature drift would fake passes."""
    provider = StubProvider({"ok": True})
    result = provider.complete_json(system="s", user="u", schema={}, model="m")
    assert isinstance(result, LLMResult)
    assert isinstance(result.usage, Usage)
