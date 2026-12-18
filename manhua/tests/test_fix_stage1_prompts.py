"""Stage 1 prompts and outline validation, held to the PRD.

Each class plants the defect an audit found: a bible prompt that asked for the
ending the blueprint must not script (PRD 6.2, AC9), an outline whose arc count
was never compared with `story.arcs` (6.3), a story whose first scene never saw
the bible's hook (AC14, as the operator decided it), an empty hook (AC9), a plan
tier stepping backwards inside an arc (6.4, AC10), a chapter prompt missing the
arc's goal and the cost of power (6.5), and an outline schema failure reported
as a structure failure (10.1).
"""

from __future__ import annotations

import logging
import re

import pytest
from pydantic import ValidationError
from tests.test_bible import AUDIT_CLEAN, StubProvider, bible_payload, run
from tests.test_chapters import draft
from tests.test_outline import arc as arc_payload
from tests.test_outline import outline_payload, thread

from mnp_core.infra.errors import StoryGenerationError, StoryStructureError
from mnp_core.infra.retry import RetryConfig
from mnp_story.bible import _build_user_prompt
from mnp_story.chapters import (
    _tier_note,
    generate_chapter,
    generate_chapter_outline,
)
from mnp_story.duration import plan_duration
from mnp_story.models import FRESH_BIBLE, Arc, ChapterPlan, Outline, StoryBible
from mnp_story.outline import generate_outline, validate_outline

NO_WAIT = RetryConfig(max_attempts=2, initial_wait_s=0, max_wait_s=0, jitter_s=0)

ENDING = re.compile(r"\bending\b", re.IGNORECASE)


@pytest.fixture
def bible() -> StoryBible:
    return StoryBible.model_validate(bible_payload()).finalise()


@pytest.fixture
def plan():
    return plan_duration(10800)


def _arc(chapters: int = 2) -> Arc:
    a = Arc(
        title="The Nested Gate",
        goal="Pay the debt before the gate closes on the district",
        antagonist="The statues",
        escalation="A routine clear becomes a trap",
        climax="He accepts the contract",
        payoff="He walks out re-ranked",
        tier_start="E",
        tier_end="C",
        stakes_start=2,
        stakes_end=5,
        chapter_count=chapters,
    )
    a.arc_id = "arc_1"
    return a


def _plan(chapter_id: str, tier: str = "E") -> ChapterPlan:
    p = ChapterPlan(
        title="The Nested Gate",
        summary="He goes in weak and comes out owing something.",
        beats=["The gate seals", "He is left behind", "He accepts"],
        cliffhanger="The fragment speaks his name",
        characters_present=["Noh Kiyan"],
        tier_at_chapter=tier,
    )
    p.chapter_id, p.arc_id = chapter_id, "arc_1"
    return p


def _chapter_prompt(bible: StoryBible, plan: ChapterPlan, arc: Arc | None = None) -> str:
    provider = StubProvider(draft(5))
    generate_chapter(
        bible,
        arc or _arc(),
        plan,
        provider=provider,
        model="m",
        scenes_target=5,
        words_target=120,
        retry=NO_WAIT,
    )
    return provider.calls[0]["user"]


def _plans(tiers: list[str]) -> dict:
    return {
        "chapters": [
            {
                "title": f"Chapter {i}",
                "summary": "Something changes and it costs him.",
                "beats": ["a", "b", "c"],
                "cliffhanger": "Someone says his name",
                "characters_present": ["Noh Kiyan"],
                "tier_at_chapter": tier,
            }
            for i, tier in enumerate(tiers)
        ]
    }


def _outline_prompt(bible: StoryBible, first: int) -> str:
    provider = StubProvider(_plans(["E", "C"]))
    generate_chapter_outline(
        bible,
        None,
        _arc(),
        provider=provider,
        model="m",
        first_chapter_index=first,
        words_per_chapter=1800,
        retry=NO_WAIT,
    )
    return provider.calls[0]["user"]


def five_arcs() -> dict:
    """The default outline, re-cut into five arcs: inside the default 5-8."""
    return outline_payload(
        arcs=[
            arc_payload(1, "F", "E"),
            arc_payload(2, "E", "D"),
            arc_payload(3, "D", "C"),
            arc_payload(4, "C", "A"),
            arc_payload(5, "A", "Sovereign"),
        ],
        threads=[thread(close_by=5)],
    )


def _built(payload: dict) -> Outline:
    return Outline.model_validate(payload).finalise()


# ---------------------------------------------------------------------------
# 1. The bible never asks for an ending
# ---------------------------------------------------------------------------


class TestTheBibleAsksForNoEnding:
    """PRD 6.2 and AC9: the blueprint deliberately scripts no ending, and the
    system prompt says "Do not plan the ending". The user prompt's last line
    said "Decide the ending first", on every attempt, reroll and repair."""

    @pytest.mark.parametrize(
        ("banned", "avoid"),
        [([], []), (["Kael Ashborne"], []), ([], ["the vault heist of a known work"])],
        ids=["first", "reroll_for_names", "reroll_for_resemblance"],
    )
    def test_no_attempt_asks_for_one(self, banned, avoid) -> None:
        user = _build_user_prompt(
            "a low-rank hunter gains a multiplier system",
            language="English",
            banned=banned,
            avoid=avoid,
        )
        assert not ENDING.search(user), user
        assert "undecided" in user

    def test_nor_does_the_repair(self) -> None:
        provider = StubProvider(bible_payload(characters=[]), bible_payload(), AUDIT_CLEAN)
        run(provider)
        bible_calls = provider.calls[:2]
        assert "FAILED VALIDATION" in bible_calls[1]["user"]
        for call in bible_calls:
            assert not ENDING.search(call["user"]), call["user"]


# ---------------------------------------------------------------------------
# 2. The arc count is held to story.arcs
# ---------------------------------------------------------------------------


class TestTheArcCountIsValidated:
    """PRD 6.3: "Arc count within story.arcs." The range reached only the
    prompt, so a 2-arc outline asked for as 5-8 passed on its first attempt."""

    def test_too_few_arcs_are_a_problem(self, bible, plan) -> None:
        problems = validate_outline(_built(outline_payload()), bible, plan, arcs_range=(5, 8))
        assert any("has 4 arcs" in p and "between 5 and 8" in p for p in problems)

    def test_too_many_arcs_are_a_problem(self, bible, plan) -> None:
        problems = validate_outline(_built(five_arcs()), bible, plan, arcs_range=(2, 4))
        assert any("has 5 arcs" in p for p in problems)

    def test_an_exact_count_is_named_as_one(self, bible, plan) -> None:
        problems = validate_outline(_built(outline_payload()), bible, plan, arcs_range=(3, 3))
        assert any("exactly 3" in p for p in problems)

    def test_a_count_inside_the_range_passes(self, bible, plan) -> None:
        assert validate_outline(_built(five_arcs()), bible, plan, arcs_range=(5, 8)) == []
        assert validate_outline(_built(outline_payload()), bible, plan, arcs_range=(4, 4)) == []

    def test_a_short_outline_is_repaired(self, bible, plan) -> None:
        provider = StubProvider(outline_payload(), five_arcs())
        result = generate_outline(bible, plan, provider=provider, model="m", retry=NO_WAIT)
        assert result.attempts == 2
        assert len(result.outline.arcs) == 5
        repair = provider.calls[1]["user"]
        assert "STRUCTURAL PROBLEMS" in repair
        assert "has 4 arcs" in repair

    def test_a_count_still_wrong_after_repair_is_a_structure_failure(self, bible, plan) -> None:
        provider = StubProvider(outline_payload(), outline_payload())
        with pytest.raises(StoryStructureError, match="has 4 arcs") as caught:
            generate_outline(
                bible,
                plan,
                provider=provider,
                model="m",
                retry=NO_WAIT,
                arcs_range=(5, 8),
            )
        assert caught.value.exit_code == 11

    def test_the_requested_range_is_what_is_judged(self, bible, plan) -> None:
        provider = StubProvider(outline_payload())
        result = generate_outline(
            bible,
            plan,
            provider=provider,
            model="m",
            retry=NO_WAIT,
            arcs_range=(3, 4),
        )
        assert result.attempts == 1

    def test_a_checkpointed_outline_is_not_judged_again(self, tmp_path, monkeypatch) -> None:
        """A run already in flight is not stranded: an outline an earlier build
        accepted outside its range resumes from the checkpoint, unjudged."""
        from tests.test_runner import (
            ScriptedProvider,
            chapter_plans,
            full_provider,
            runner,
        )
        from tests.test_runner import outline_payload as runner_outline

        from mnp_core.infra.errors import ProviderServerError
        from mnp_story import outline as outline_module

        class ProseFails(ScriptedProvider):
            def complete_json(self, **kw):
                if self._classify(kw["system"], kw["schema"]) == "prose":
                    raise ProviderServerError("provider fell over")
                return super().complete_json(**kw)

        def payloads() -> dict:
            return {
                "outline": [runner_outline(arcs=2, chapters_per_arc=2)],
                "chapter_outline": [chapter_plans(2)],
            }

        # The build before this rule: the arc count was never compared.
        original = outline_module.validate_outline
        monkeypatch.setattr(
            outline_module,
            "validate_outline",
            lambda o, b, p, arcs_range=None: original(o, b, p),
        )
        path = tmp_path / ".work" / "story_state.json"
        first = full_provider(**payloads())
        first.__class__ = ProseFails
        with pytest.raises(ProviderServerError):
            runner(first, arcs=4, arcs_range=(3, 3), state_path=path).run("premise")
        assert first.count("outline") == 1
        monkeypatch.setattr(outline_module, "validate_outline", original)

        again = full_provider(**payloads())
        result = runner(again, arcs=4, arcs_range=(3, 3), state_path=path, resume=True).run(
            "premise"
        )
        assert again.count("outline") == 0
        assert len(result.chapters) == 4


# ---------------------------------------------------------------------------
# 3. The story opens on the bible's hook
# ---------------------------------------------------------------------------


class TestTheStoryOpensOnItsHook:
    """AC14, as the operator decided it: the hook's quality matters more than
    a word limit, so the opening scene keeps the 25-50 band and is asked to
    open on the bible's hook. Nothing showed the hook to either chapter pass."""

    def test_the_first_chapter_is_given_the_hook(self, bible) -> None:
        user = _chapter_prompt(bible, _plan("ch_01"))
        assert bible.hook in user
        assert "THE STORY'S OPENING SCENE" in user
        assert "Open scene 1 on the blueprint's hook" in user
        assert "No throat-clearing" in user

    def test_it_sets_no_word_limit_below_the_scene_band(self, bible) -> None:
        user = _chapter_prompt(bible, _plan("ch_01"))
        opening = user.split("THE STORY'S OPENING SCENE", 1)[1].split("\n\n", 2)[-1]
        assert "under 25" not in opening
        assert "normal scene length" in user

    @pytest.mark.parametrize("chapter_id", ["ch_02", "ch_06", "ch_11"])
    def test_no_other_chapter_is(self, bible, chapter_id) -> None:
        """ch_06 stands for a later part's first chapter: ids run story-wide,
        and a part after the first continues the story, it does not open it."""
        user = _chapter_prompt(bible, _plan(chapter_id))
        assert bible.hook not in user
        assert "OPENING SCENE" not in user

    def test_the_first_arcs_plans_are_told_to_open_on_it(self, bible) -> None:
        user = _outline_prompt(bible, first=1)
        assert bible.hook in user
        assert "first chapter's first beat" in user

    def test_a_later_arcs_plans_are_not(self, bible) -> None:
        user = _outline_prompt(bible, first=6)
        assert bible.hook not in user
        assert "OPENING" not in user


# ---------------------------------------------------------------------------
# 4. The hook is populated
# ---------------------------------------------------------------------------


class TestTheHookIsPopulated:
    """AC9: an empty or blank hook validated, with nothing to open on."""

    @pytest.mark.parametrize("hook", ["", "   ", "\n\t"])
    def test_a_blank_hook_is_refused(self, hook) -> None:
        with pytest.raises(ValidationError, match="hook"):
            StoryBible.model_validate(bible_payload(hook=hook), context=FRESH_BIBLE)

    def test_a_blank_hook_is_repaired_where_it_is_created(self) -> None:
        provider = StubProvider(bible_payload(hook=" "), bible_payload(), AUDIT_CLEAN)
        result = run(provider)
        assert result.bible.hook == bible_payload()["hook"]
        assert "hook" in provider.calls[1]["user"].split("FAILED VALIDATION", 1)[1]

    def test_twice_blank_is_a_generation_failure(self) -> None:
        provider = StubProvider(bible_payload(hook=""), bible_payload(hook=""))
        with pytest.raises(StoryGenerationError, match="hook"):
            run(provider)


# ---------------------------------------------------------------------------
# 5. Plan tiers never step back inside an arc
# ---------------------------------------------------------------------------


class TestPlanTiersNeverStepBack:
    """PRD 6.4 / AC10: tier_at_chapter is non-decreasing. Clamping kept a
    step back inside the arc, and the tier note told the prose to cross down."""

    def _tiers(self, bible, tiers: list[str]) -> list[str]:
        plans = generate_chapter_outline(
            bible,
            None,
            _arc(len(tiers)),
            provider=StubProvider(_plans(tiers)),
            model="m",
            first_chapter_index=1,
            words_per_chapter=1800,
            retry=NO_WAIT,
        )
        return [c.tier_at_chapter for c in plans.chapters]

    def test_a_step_back_is_raised_to_the_plan_before(self, bible, caplog) -> None:
        with caplog.at_level(logging.WARNING, logger="mnp_story.chapters"):
            assert self._tiers(bible, ["D", "E", "D", "C"]) == ["D", "D", "D", "C"]
        assert any("steps back" in r.getMessage() for r in caplog.records)

    def test_a_clamped_tier_cannot_step_back_either(self, bible) -> None:
        # "Godhood" is off the ladder and falls to the arc's start, E.
        assert self._tiers(bible, ["D", "Godhood", "C"]) == ["D", "D", "C"]

    def test_a_rising_plan_is_left_alone(self, bible, caplog) -> None:
        with caplog.at_level(logging.WARNING, logger="mnp_story.chapters"):
            assert self._tiers(bible, ["E", "D", "C"]) == ["E", "D", "C"]
        assert not any("steps back" in r.getMessage() for r in caplog.records)

    def test_no_tier_note_tells_the_prose_to_cross_down(self, bible) -> None:
        tiers = self._tiers(bible, ["D", "E", "D", "C"])
        ladder = bible.power_system.tiers
        previous = "E"  # the arc's start
        for chapter_id, tier in zip(["ch_01", "ch_02", "ch_03", "ch_04"], tiers, strict=True):
            note = _tier_note(_plan(chapter_id, tier), bible, previous)
            if "crosses from" in note:
                assert ladder.index(tier) > ladder.index(previous), note
            previous = tier


# ---------------------------------------------------------------------------
# 6. The chapter prompt carries the arc's goal and the cost of power
# ---------------------------------------------------------------------------


class TestTheChapterPromptsComponents:
    """PRD 6.5's prompt table: the arc's local goal and the power system's
    cost. The prose was sent the arc's climax and the ladder only."""

    def test_the_arcs_goal_is_sent(self, bible) -> None:
        arc = _arc()
        user = _chapter_prompt(bible, _plan("ch_02"), arc)
        assert f"Goal of the arc: {arc.goal}" in user

    def test_the_cost_of_power_is_sent(self, bible) -> None:
        user = _chapter_prompt(bible, _plan("ch_02"))
        assert f"Cost of power: {bible.power_system.cost_of_power}" in user


# ---------------------------------------------------------------------------
# 7. An outline still schema-invalid after its repair is a generation failure
# ---------------------------------------------------------------------------


class TestAnOutlineSchemaFailureIsAGenerationFailure:
    """PRD 10.1: schema-invalid after repair is StoryGenerationError (exit 5);
    a parsed outline breaking a structural rule stays StoryStructureError."""

    def test_schema_invalid_twice_is_exit_5(self, bible, plan) -> None:
        provider = StubProvider({"arcs": []}, {"arcs": []})
        with pytest.raises(StoryGenerationError, match="schema validation") as caught:
            generate_outline(bible, plan, provider=provider, model="m", retry=NO_WAIT)
        assert caught.value.exit_code == 5
        assert not isinstance(caught.value, StoryStructureError)

    def test_a_structural_repair_that_returns_bad_schema_is_exit_5(self, bible, plan) -> None:
        broken = five_arcs()
        broken["arcs"][0]["tier_end"] = broken["arcs"][0]["tier_start"]
        provider = StubProvider(broken, {"arcs": []})
        with pytest.raises(StoryGenerationError):
            generate_outline(bible, plan, provider=provider, model="m", retry=NO_WAIT)

    def test_bad_schema_then_a_structural_fault_is_exit_11(self, bible, plan) -> None:
        broken = five_arcs()
        broken["arcs"][0]["tier_end"] = broken["arcs"][0]["tier_start"]
        provider = StubProvider({"arcs": []}, broken)
        with pytest.raises(StoryStructureError, match="at least one tier") as caught:
            generate_outline(bible, plan, provider=provider, model="m", retry=NO_WAIT)
        assert caught.value.exit_code == 11
