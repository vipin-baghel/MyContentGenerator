"""Compaction is bought only when merging can bring the record back. PRD 6.6.

Every render within the budget shows the whole timeline and every used
set-piece, and `Rendered.tokens` counts them whole. `plan_compaction`
compared that with the budget — but a compaction merges facts and lists, never
those two sections. In a long story they alone kept the record over the
budget, so a compaction was planned before nearly every chapter, each merging
more facts to make room the timeline and set-pieces went on taking.

The trigger and the facts job's sizing now read `Rendered.compactable`: the
two sections counted at the share of the budget a prompt past it shows of them
(`BOUNDED_SHARE`), which is what is left once facts and lists are dealt with.
"""

from __future__ import annotations

from tests.conftest import make_chapter

from mnp_story.compaction import _facts_job, plan_compaction
from mnp_story.ledger import BOUNDED_SHARE, Ledger, fold_update
from mnp_story.models import LedgerUpdate

TIERS = ["F", "E", "D"]


def _update(**kw) -> LedgerUpdate:
    return LedgerUpdate.model_validate({"protagonist_tier": "", **kw})


def _long_story(chapters: int, *, facts_each: int = 1, fact_len: int = 30) -> Ledger:
    """A record whose timeline and set-pieces are long and its facts short."""
    led = Ledger()
    for n in range(1, chapters + 1):
        fold_update(
            led,
            _update(
                established_facts=[
                    f"Rule {i} of chapter {n}: " + "x" * fact_len for i in range(facts_each)
                ],
                elapsed=f"day {n} of the siege, the bell rung at dusk and again at dawn",
                set_pieces=[
                    f"a distinctive set piece {n}-{i} on the flooded quay" for i in range(6)
                ],
            ),
            make_chapter(n, scenes=5, first_scene=1 + (n - 1) * 5),
            tier_ladder=TIERS,
        )
    return led


class TestTheSectionsCompactionCannotMerge:
    BUDGET = 900

    def test_an_overflow_of_timeline_and_set_pieces_alone_plans_no_compaction(self) -> None:
        led = _long_story(20)
        now = led.rendered(token_budget=self.BUDGET, quiet=True)
        assert now.tokens > self.BUDGET, "measured whole, the record is over"
        assert now.compactable <= self.BUDGET, "with the two sections bounded, it fits"
        # Enough old facts for a facts job to be worth a call — had the
        # whole size been the trigger, one would have been planned.
        assert _facts_job(led, {}, now.tokens, self.BUDGET) is not None
        assert plan_compaction(led, {}, budget=self.BUDGET) is None

    def test_the_view_shows_every_fact_and_bounds_the_two_sections(self) -> None:
        led = _long_story(20)
        shown = led.rendered(token_budget=self.BUDGET, quiet=True)
        assert shown.hidden_facts == 0, "every fact fits once the sections are bounded"
        assert shown.hidden_timeline > 0 or shown.hidden_set_pieces > 0
        for n in range(1, 21):
            assert f"Rule 0 of chapter {n}:" in shown.text

    def test_the_compactable_size_counts_each_section_at_its_share(self) -> None:
        led = _long_story(20)
        now = led.rendered(token_budget=self.BUDGET, quiet=True)
        sections = 2 * self.BUDGET * BOUNDED_SHARE
        assert now.compactable < now.tokens
        # Never more than the facts and the rest, plus the two shares.
        bare = _long_story(20)
        bare.timeline.clear()
        bare.used_set_pieces.clear()
        rest = bare.rendered(token_budget=10**6, quiet=True).tokens
        assert now.compactable <= rest + sections + 40  # headings and counts

    def test_a_record_whose_facts_overflow_still_plans_one(self) -> None:
        """The control: facts that do not fit are still merged."""
        led = _long_story(20, facts_each=4, fact_len=90)
        now = led.rendered(token_budget=self.BUDGET, quiet=True)
        assert now.compactable > self.BUDGET
        plan = plan_compaction(led, {}, budget=self.BUDGET)
        assert plan is not None and plan.facts is not None

    def test_the_facts_job_is_sized_on_what_merging_can_reach(self) -> None:
        """It merges for the facts' own overflow, not the sections' too."""
        budget = 2500
        led = _long_story(20, facts_each=4, fact_len=90)
        now = led.rendered(token_budget=budget, quiet=True)
        assert now.compactable > budget
        plan = plan_compaction(led, {}, budget=budget)
        assert plan is not None and plan.facts is not None
        whole = _facts_job(led, {}, now.tokens, budget)
        assert whole is not None
        assert plan.facts.covers < whole.covers

    def test_within_the_budget_the_two_sizes_agree(self) -> None:
        led = _long_story(2)
        now = led.rendered(quiet=True)
        assert not now.bounded
        assert now.compactable == now.tokens
