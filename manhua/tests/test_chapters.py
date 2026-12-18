"""Passes 1c and 1d. PRD sections 6.4, 6.5.

Character references cross these passes as names rather than ids, so name
resolution gets the most attention here: too strict and a model writing "Ora"
for "Ora Kessel" costs a regeneration; too loose and a genuinely new name is
silently bound to the wrong character's reference images.
"""

from __future__ import annotations

import pytest
from tests.test_bible import StubProvider, bible_payload

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import StoryGenerationError
from mnp_core.infra.retry import RetryConfig
from mnp_story.chapters import (
    assemble_chapter,
    chapter_tail,
    generate_chapter,
    generate_chapter_outline,
    resolve_character,
)
from mnp_story.models import Arc, ChapterPlan, DraftChapter, StoryBible

NO_WAIT = RetryConfig(max_attempts=2, initial_wait_s=0, max_wait_s=0, jitter_s=0)


@pytest.fixture
def bible() -> StoryBible:
    return StoryBible.model_validate(bible_payload()).finalise()


@pytest.fixture
def arc() -> Arc:
    a = Arc(
        title="The Nested Gate",
        goal="Survive the dungeon",
        antagonist="The statues",
        escalation="A routine clear becomes a trap",
        climax="He accepts the contract",
        payoff="He walks out re-ranked",
        tier_start="E",
        tier_end="C",
        stakes_start=2,
        stakes_end=5,
        chapter_count=2,
    )
    a.arc_id = "arc_1"
    return a


@pytest.fixture
def plan() -> ChapterPlan:
    p = ChapterPlan(
        title="The Nested Gate",
        summary="He goes in weak and comes out owing something.",
        beats=["The gate seals", "He is left behind", "He accepts"],
        cliffhanger="The fragment speaks his name",
        characters_present=["Noh Kiyan"],
        tier_at_chapter="E",
    )
    p.chapter_id, p.arc_id = "ch_01", "arc_1"
    return p


MIN_SCENES = 5  # the contract floor for a chapter (mnp_core.models.script)


def draft(n: int = MIN_SCENES, names=None) -> dict:
    n = max(n, MIN_SCENES)
    return {
        "scenes": [
            {
                "narration": f"The gate behind them turned red for the {i} time.",
                "image_prompt": "a lone figure at a sealing gate, rain, low angle",
                "characters_present": names if names is not None else ["Noh Kiyan"],
                "beat_index": i,
                "emphasis": "hook" if i == 0 else "build",
            }
            for i in range(n)
        ]
    }


class TestNameResolution:
    def test_exact_match(self, bible) -> None:
        assert resolve_character("Noh Kiyan", bible) == "noh_kiyan"

    def test_case_insensitive(self, bible) -> None:
        assert resolve_character("noh kiyan", bible) == "noh_kiyan"

    def test_bare_first_name_when_unambiguous(self, bible) -> None:
        """Models drop surnames constantly; that must not cost a call."""
        assert resolve_character("Noh", bible) == "noh_kiyan"

    def test_typo_within_tolerance(self, bible) -> None:
        assert resolve_character("Noh Kiyann", bible) == "noh_kiyan"

    def test_genuinely_unknown_name_is_not_guessed(self, bible) -> None:
        """Binding a new name to the wrong character poisons its images."""
        assert resolve_character("Marlow Kade", bible) is None

    def test_empty_is_none(self, bible) -> None:
        assert resolve_character("   ", bible) is None


def _cast(protagonist: str, antagonist: str, ally: str) -> StoryBible:
    from tests.test_bible import APPEARANCE, APPEARANCE_2

    def member(name: str, role: str, appearance: str) -> dict:
        return {"name": name, "role": role, "appearance": appearance, "want": "w", "flaw": "f"}

    return StoryBible.model_validate(
        bible_payload(
            characters=[
                member(protagonist, "protagonist", APPEARANCE),
                member(antagonist, "antagonist", APPEARANCE_2),
                member(ally, "ally", APPEARANCE),
            ]
        )
    ).finalise()


def _titled_bible() -> StoryBible:
    """A cast whose antagonist carries a title, and two who share a surname."""
    return _cast("Oren Vail", "Magistrate Selka Durrow", "Tamsin Durrow")


class TestATitledCastName:
    """A cast name the prose shortens. PRD 8.5 conditions only on the ids.

    A measured run cast its antagonist as a title plus given name and surname.
    The prose called her by the last two, the first-name rule compared her
    given name with the title, and she was dropped from every ch_06 scene —
    nine scenes that name her, her reference portrait in none of them.
    """

    @pytest.mark.parametrize("written", ["Selka Durrow", "Selka", "selka durrow"])
    def test_the_title_may_be_dropped(self, written: str) -> None:
        assert resolve_character(written, _titled_bible()) == "magistrate_selka_durrow"

    def test_a_unique_surname_resolves(self) -> None:
        assert resolve_character("Vail", _titled_bible()) == "oren_vail"

    def test_the_title_and_surname_still_resolve(self) -> None:
        assert resolve_character("Magistrate Durrow", _titled_bible()) == (
            "magistrate_selka_durrow"
        )

    def test_a_shared_surname_is_not_guessed(self) -> None:
        assert resolve_character("Durrow", _titled_bible()) is None

    def test_the_chapters_cast_settles_a_shared_surname(self) -> None:
        bible = _titled_bible()
        assert resolve_character("Durrow", bible, among=["Tamsin Durrow"]) == "tamsin_durrow"

    def test_a_new_relation_is_not_bound_to_the_cast(self) -> None:
        """Sharing a surname is not being the person."""
        assert resolve_character("Brannoc Durrow", _titled_bible()) is None

    def test_a_shared_title_with_a_unique_surname_resolves(self) -> None:
        """With two wardens the first-name rule is ambiguous and the run rule
        cannot step over the given name, so "Warden Dask" was dropped from
        the scenes of the one warden it could mean."""
        bible = _cast("Warden Isel Varne", "Warden Oren Dask", "Tamsin Kell")
        assert resolve_character("Warden Dask", bible) == "warden_oren_dask"
        assert resolve_character("Warden Varne", bible) == "warden_isel_varne"
        assert resolve_character("Warden", bible) is None
        assert resolve_character("Warden Brask", bible) is None

    @pytest.mark.parametrize("written", ["the night clerk", "The guard captain", "the"])
    def test_a_filler_word_binds_nobody(self, written: str) -> None:
        """ "the night clerk" matched a cast "The ..." on its first word."""
        bible = _cast("Isel Varne", "The Hollow King", "Oren Dask")
        assert resolve_character(written, bible) is None
        assert resolve_character("the Hollow King", bible) == "the_hollow_king"
        assert resolve_character("Hollow King", bible) == "the_hollow_king"

    def test_assembly_draws_the_short_form(self, plan) -> None:
        bible = _titled_bible()
        plan.characters_present = ["Oren Vail", "Magistrate Selka Durrow"]
        result = assemble_chapter(
            DraftChapter.model_validate(draft(5, ["Selka Durrow", "Durrow"])), bible, plan, 1
        )
        assert result.chapter.scenes[0].characters_in_scene == ["magistrate_selka_durrow"]
        assert result.unresolved_names == []

    def test_a_partly_matching_plan_name_is_repaired_by_spelling(self, arc) -> None:
        """Not "refer to them by role": that would write a cast member out."""
        bible = _titled_bible()
        plans = TestTheCastIsClosedAtThePlan()._plans(["Durrow"], ["Oren Vail"])
        fixed = TestTheCastIsClosedAtThePlan()._plans(["Tamsin Durrow"], ["Oren Vail"])
        provider = StubProvider(plans, fixed)
        generate_chapter_outline(
            bible,
            None,
            arc,
            provider=provider,
            model="m",
            first_chapter_index=1,
            words_per_chapter=1800,
            retry=NO_WAIT,
        )
        repair = provider.calls[1]["user"]
        assert "Magistrate Selka Durrow and Tamsin Durrow" in repair
        assert "exactly as the blueprint spells them" in repair

    def test_the_blueprint_asks_for_names_without_titles(self) -> None:
        from mnp_story.schemas import json_schema_for

        items = json_schema_for(StoryBible)["properties"]["characters"]["items"]
        assert "no title" in items["properties"]["name"]["description"]


class TestAssembly:
    def test_scene_ids_are_allocated_sequentially(self, bible, plan) -> None:
        result = assemble_chapter(DraftChapter.model_validate(draft(5)), bible, plan, 7)
        assert [s.scene_id for s in result.chapter.scenes] == [
            "0007",
            "0008",
            "0009",
            "0010",
            "0011",
        ]
        assert result.next_scene_number == 12

    def test_ids_continue_across_chapters(self, bible, plan) -> None:
        first = assemble_chapter(DraftChapter.model_validate(draft(5)), bible, plan, 1)
        second = assemble_chapter(
            DraftChapter.model_validate(draft(5)), bible, plan, first.next_scene_number
        )
        assert second.chapter.scenes[0].scene_id == "0006"
        assert second.next_scene_number == 11

    def test_names_become_ids(self, bible, plan) -> None:
        result = assemble_chapter(
            DraftChapter.model_validate(draft(5, ["Seo Danbi"])), bible, plan, 1
        )
        assert result.chapter.scenes[0].characters_in_scene == ["seo_danbi"]

    def test_unknown_names_are_dropped_and_reported(self, bible, plan) -> None:
        """A dropped name is recoverable; a wrong one is invisible."""
        result = assemble_chapter(
            DraftChapter.model_validate(draft(5, ["Noh Kiyan", "Nobody At All"])),
            bible,
            plan,
            1,
        )
        assert result.chapter.scenes[0].characters_in_scene == ["noh_kiyan"]
        assert result.unresolved_names == ["Nobody At All"]

    def test_duplicate_names_collapse(self, bible, plan) -> None:
        result = assemble_chapter(
            DraftChapter.model_validate(draft(5, ["Noh Kiyan", "Noh"])), bible, plan, 1
        )
        assert result.chapter.scenes[0].characters_in_scene == ["noh_kiyan"]

    def test_a_crowd_frame_is_truncated_not_rejected(self, bible, plan) -> None:
        """Five names in a frame failed a hidden cap of four on the draft —
        a full chapter repair — for a list assembly truncates to four anyway."""
        from tests.test_bible import APPEARANCE

        names = ["Noh Kiyan", "Seo Danbi", "Ari Moon", "Bo Kang", "Cy Lune"]
        payload = bible_payload()
        payload["characters"] += [
            {
                "name": n,
                "role": "supporting",
                "appearance": APPEARANCE,
                "want": "w",
                "flaw": "f",
            }
            for n in names[2:]
        ]
        crowd = StoryBible.model_validate(payload).finalise()
        result = assemble_chapter(DraftChapter.model_validate(draft(5, names)), crowd, plan, 1)
        assert len(result.chapter.scenes[0].characters_in_scene) == 4

    def test_empty_cast_is_allowed(self, bible, plan) -> None:
        """Scenery shots must not be constrained by a character latent."""
        result = assemble_chapter(DraftChapter.model_validate(draft(5, [])), bible, plan, 1)
        assert result.chapter.scenes[0].characters_in_scene == []

    def test_chapter_metadata_comes_from_the_plan(self, bible, plan) -> None:
        chapter = assemble_chapter(
            DraftChapter.model_validate(draft(5)), bible, plan, 1
        ).chapter
        assert chapter.chapter_id == "ch_01"
        assert chapter.arc_id == "arc_1"
        assert chapter.cliffhanger == "The fragment speaks his name"

    def test_produces_a_valid_contract_chapter(self, bible, plan) -> None:
        from mnp_core.models.script import Chapter

        result = assemble_chapter(DraftChapter.model_validate(draft(5)), bible, plan, 1)
        assert isinstance(result.chapter, Chapter)
        Chapter.model_validate(result.chapter.model_dump())


class TestTheCastBlock:
    """Where invented names come from, and how the prompt stops them.

    A live run invented three walk-on names across two chapters. They were
    dropped, correctly — the pipeline has no reference portrait for someone
    who is not in the blueprint — but dropping them leaves the narration
    naming a person the images never draw.
    """

    def _block(self, bible, plan) -> str:
        from mnp_story.chapters import _cast_block

        return _cast_block(bible, plan)

    def test_the_chapters_own_cast_comes_with_cues(self, bible, plan) -> None:
        block = self._block(bible, plan)
        assert "Noh Kiyan — cue:" in block

    def test_the_rest_of_the_cast_is_reachable_by_name(self, bible, plan) -> None:
        """The plan narrows the cast; a model short of a name invents one.

        Listing the others by name costs a few tokens and removes the
        reason to make one up.
        """
        block = self._block(bible, plan)
        assert "Elsewhere in the cast" in block
        assert "Seo Danbi" in block

    def test_only_the_chapters_cast_gets_a_cue(self, bible, plan) -> None:
        """Cues are for the scene; a full second cast list crowds it out."""
        assert self._block(bible, plan).count("cue:") == 1

    def test_inventing_a_name_is_forbidden_in_words(self, bible, plan) -> None:
        block = self._block(bible, plan)
        assert "only named characters" in block
        assert "referred to by role" in block

    def test_an_empty_plan_cast_falls_back_to_everyone(self, bible) -> None:
        """An outline that names nobody must not produce an empty cast."""
        p = ChapterPlan(
            title="Quiet",
            summary="Nothing is named and nobody is listed.",
            beats=["a", "b", "c"],
            cliffhanger="A door",
            characters_present=[],
            tier_at_chapter="E",
        )
        p.chapter_id, p.arc_id = "ch_01", "arc_1"
        block = self._block(bible, p)
        assert block.count("cue:") == len(bible.characters)
        assert "Elsewhere in the cast" not in block


class TestChapterGeneration:
    def _run(self, provider, bible, arc, plan, **kw):
        return generate_chapter(
            bible,
            arc,
            plan,
            provider=provider,
            model="m",
            scenes_target=kw.pop("scenes_target", 5),
            words_target=kw.pop("words_target", 120),
            retry=NO_WAIT,
            **kw,
        )

    def test_happy_path(self, bible, arc, plan) -> None:
        result = self._run(StubProvider(draft(5)), bible, arc, plan)
        assert len(result.chapter.scenes) == 5

    def test_prompt_carries_beats_cliffhanger_and_voice(self, bible, arc, plan) -> None:
        provider = StubProvider(draft(5))
        self._run(provider, bible, arc, plan)
        user = provider.calls[0]["user"]
        assert "The gate seals" in user
        assert plan.cliffhanger in user
        assert bible.narration_voice in user

    def test_prompt_uses_cues_not_full_appearance(self, bible, arc, plan) -> None:
        """Sixty words of appearance per character would crowd out the shot."""
        provider = StubProvider(draft(5))
        self._run(provider, bible, arc, plan)
        user = provider.calls[0]["user"]
        assert bible.protagonist.identity_cue in user
        assert bible.protagonist.appearance not in user

    def test_ledger_and_tail_are_included(self, bible, arc, plan) -> None:
        provider = StubProvider(draft(5))
        self._run(
            provider,
            bible,
            arc,
            plan,
            ledger_text="He is alive and owes a debt.",
            previous_tail="The door closed behind him.",
        )
        user = provider.calls[0]["user"]
        assert "He is alive and owes a debt." in user
        assert "The door closed behind him." in user
        assert "No recap" in user

    def test_banned_phrases_are_fed_forward(self, bible, arc, plan) -> None:
        provider = StubProvider(draft(5))
        self._run(provider, bible, arc, plan, banned_phrases=["the air grew heavy"])
        assert "the air grew heavy" in provider.calls[0]["user"]

    def test_empty_chapter_is_rejected_after_a_repair_attempt(self, bible, arc, plan) -> None:
        """Every pass gets one repair round-trip; two failures is terminal."""
        provider = StubProvider({"scenes": []}, {"scenes": []})
        with pytest.raises(StoryGenerationError, match="after 2 attempts"):
            self._run(provider, bible, arc, plan)
        assert len(provider.calls) == 2

    def test_a_rejected_draft_is_repaired(self, bible, arc, plan) -> None:
        provider = StubProvider({"scenes": []}, draft(5))
        result = self._run(provider, bible, arc, plan)
        assert len(result.chapter.scenes) == 5
        assert "REJECTED" in provider.calls[1]["user"]

    def test_costs_are_attributed(self, bible, arc, plan) -> None:
        costs = CostTracker()
        self._run(StubProvider(draft(5)), bible, arc, plan, costs=costs)
        assert costs.by_stage["chapter"] > 0


class TestChapterOutline:
    def _plans(self, n: int = 2, tier: str = "E") -> dict:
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
                for i in range(n)
            ]
        }

    def _run(self, provider, bible, arc, **kw):
        return generate_chapter_outline(
            bible,
            None,
            arc,
            provider=provider,
            model="m",
            first_chapter_index=kw.pop("first", 1),
            words_per_chapter=1800,
            retry=NO_WAIT,
            **kw,
        )

    def test_chapter_ids_are_assigned_by_position(self, bible, arc) -> None:
        plans = self._run(StubProvider(self._plans(2)), bible, arc, first=3)
        assert [c.chapter_id for c in plans.chapters] == ["ch_03", "ch_04"]
        assert all(c.arc_id == "arc_1" for c in plans.chapters)

    def test_off_ladder_tier_is_clamped_not_fatal(self, bible, arc) -> None:
        """A wrong label would fail the escalation gate long after the prose
        is paid for; correcting it costs nothing."""
        plans = self._run(StubProvider(self._plans(2, tier="Godhood")), bible, arc)
        assert plans.chapters[0].tier_at_chapter == "E"

    def test_tier_above_the_arc_is_clamped(self, bible, arc) -> None:
        plans = self._run(StubProvider(self._plans(2, tier="Sovereign")), bible, arc)
        assert plans.chapters[0].tier_at_chapter == "C"

    def test_tier_inside_the_arc_is_left_alone(self, bible, arc) -> None:
        plans = self._run(StubProvider(self._plans(2, tier="D")), bible, arc)
        assert plans.chapters[0].tier_at_chapter == "D"

    def test_the_arcs_last_chapter_is_planned_at_its_end_tier(self, bible, arc) -> None:
        """The gate holds the arc to `tier_end`. A last chapter planned a rung
        short was told it did not cross, followed that, and failed the gate
        structurally after the prose was paid for."""
        plans = self._run(StubProvider(self._plans(2, tier="D")), bible, arc)
        assert [c.tier_at_chapter for c in plans.chapters] == ["D", "C"]

    def test_a_missing_cliffhanger_is_repaired_here_not_later(self, bible, arc) -> None:
        """`Chapter.cliffhanger` is copied from this plan, never written by prose.

        A plan that omits one produces a chapter the cliffhanger gate fails
        and that no chapter regeneration can fix — two measured runs each
        spent three rewrites, $1.62, discovering that. Caught here, one more
        chapter-outline call costs $0.06.
        """
        missing = self._plans(2)
        missing["chapters"][1]["cliffhanger"] = ""
        provider = StubProvider(missing, self._plans(2))

        plans = self._run(provider, bible, arc)
        assert len(provider.calls) == 2, "the plan was regenerated, not accepted"
        assert all(c.cliffhanger.strip() for c in plans.chapters)

    def test_the_stories_last_chapter_may_end_without_one(self, bible, arc) -> None:
        final = self._plans(2)
        final["chapters"][-1]["cliffhanger"] = ""
        provider = StubProvider(final)

        plans = self._run(provider, bible, arc, is_final_arc=True)
        assert len(provider.calls) == 1, "nothing to repair"
        assert not plans.chapters[-1].cliffhanger.strip()

    def test_the_prose_is_told_which_rung_it_crosses(self, bible, arc) -> None:
        """The plan has always known this and never passed it on.

        A measured run planned its final chapter at the story's last tier,
        wrote it with a model that had not been told, and the escalation gate
        then failed the arc — after the prose was paid for, for a fact nobody
        had shared with the writer.
        """
        from mnp_story.chapters import _tier_note

        plan = ChapterPlan.model_validate(
            {
                "title": "The Last Name He Needs",
                "summary": "He crosses, and it costs him.",
                "beats": ["a", "b", "c"],
                "tier_at_chapter": "D",
            }
        )
        crossing = _tier_note(plan, bible, previous_tier="E")
        assert "crosses from E to D" in crossing
        assert "Show the crossing on the page" in crossing
        assert " < ".join(bible.power_system.tiers) in crossing
        # Every measured crossing that named its rung was read correctly;
        # both that did not were recorded one rung low.
        assert "Name the new rung, D" in crossing

    def test_a_chapter_that_holds_its_tier_is_told_so(self, bible, arc) -> None:
        """Otherwise every chapter reads as a level-up."""
        from mnp_story.chapters import _tier_note

        plan = ChapterPlan.model_validate(
            {
                "title": "Holding",
                "summary": "Nothing changes rank.",
                "beats": ["a", "b", "c"],
                "tier_at_chapter": "E",
            }
        )
        note = _tier_note(plan, bible, previous_tier="E")
        assert "does not cross" in note
        assert "crosses from" not in note

    def test_no_tier_means_no_note(self, bible, arc) -> None:
        from mnp_story.chapters import _tier_note

        plan = ChapterPlan.model_validate(
            {
                "title": "Untiered",
                "summary": "s" * 20,
                "beats": ["a", "b", "c"],
                "tier_at_chapter": "",
            }
        )
        assert _tier_note(plan, bible, previous_tier="E") == ""

    def test_prompt_states_the_arc_and_chapter_count(self, bible, arc) -> None:
        provider = StubProvider(self._plans(2))
        self._run(provider, bible, arc)
        user = provider.calls[0]["user"]
        assert arc.climax in user
        assert f"{arc.chapter_count} chapters" in user

    def test_final_arc_is_told_it_needs_no_last_cliffhanger(self, bible, arc) -> None:
        provider = StubProvider(self._plans(2))
        self._run(provider, bible, arc, is_final_arc=True)
        assert "final arc" in provider.calls[0]["user"]

    def test_other_arcs_are_told_their_last_chapter_still_needs_one(self, bible, arc) -> None:
        """Silence here read as "the arc's last chapter is exempt": a live run
        left the climax chapter of a middle arc blank twice and died."""
        provider = StubProvider(self._plans(2))
        self._run(provider, bible, arc)
        user = provider.calls[0]["user"]
        assert "its last one too" in user
        assert "final arc" not in user

    def test_the_field_says_whose_last_chapter_is_exempt(self) -> None:
        """The description travels with the field; the system prompt does not.
        "Every chapter but the last", read inside a one-arc call, means the arc."""
        from mnp_story.schemas import json_schema_for

        schema = json_schema_for(ChapterPlan)
        described = schema["properties"]["cliffhanger"]["description"]
        assert "whole story" in described
        assert "last chapter of an arc" in described

    def test_empty_outline_is_rejected(self, bible, arc) -> None:
        provider = StubProvider({"chapters": []}, {"chapters": []})
        with pytest.raises(StoryGenerationError, match="after 2 attempts"):
            self._run(provider, bible, arc)

    def test_wrong_chapter_count_is_repaired(self, bible, arc) -> None:
        """The arc was allocated a chapter budget; the outline must honour it."""
        provider = StubProvider(self._plans(1), self._plans(2))
        plans = self._run(provider, bible, arc)
        assert len(plans.chapters) == 2
        assert "exactly 2" in provider.calls[1]["user"]


class TestThreadObligations:
    """What each arc owes, derived from the registry and told to 1c and 1d.

    Neither pass was told. A question due in arc 3 closed in arc 6, two
    others never closed, and the prose had been asked not to resolve "a
    thread the outline assigns to a later arc" without seeing the assignment.
    """

    def _outline(self):
        from tests.test_runner import outline_payload

        from mnp_story.models import Outline

        return Outline.model_validate(outline_payload(arcs=2)).finalise()

    def test_threads_due_in_uses_the_gate_mapping(self) -> None:
        outline = self._outline()
        assert [t.thread_id for t in outline.threads_due_in("arc_2")] == ["what_it_wants"]
        assert outline.threads_due_in("arc_1") == []
        assert [t.thread_id for t in outline.threads_opening_in("arc_1")] == ["what_it_wants"]

    def test_a_deadline_past_the_last_arc_clamps_to_it(self) -> None:
        outline = self._outline()
        outline.thread_registry[0].must_close_by_arc = 9
        assert outline.threads_due_in("arc_2") == outline.thread_registry

    def test_the_chapter_outline_is_told_what_the_arc_must_answer(self, bible) -> None:
        outline = self._outline()
        provider = StubProvider(TestChapterOutline()._plans(1))
        generate_chapter_outline(
            bible,
            outline,
            outline.arcs[1],
            provider=provider,
            model="m",
            first_chapter_index=2,
            words_per_chapter=1800,
            retry=NO_WAIT,
        )
        user = provider.calls[0]["user"]
        assert "must answer" in user
        assert "What does the system actually want?" in user

    def _prompt(self, bible, arc, plan, **kw) -> str:
        provider = StubProvider(draft(5))
        generate_chapter(
            bible,
            arc,
            plan,
            provider=provider,
            model="m",
            scenes_target=5,
            words_target=120,
            retry=NO_WAIT,
            **kw,
        )
        return provider.calls[0]["user"]

    def test_the_last_chapter_of_an_arc_is_told_to_answer_what_is_owed(
        self, bible, arc, plan
    ) -> None:
        owed = self._outline().thread_registry
        last = self._prompt(bible, arc, plan, threads_owed=owed, chapters_left_in_arc=1)
        assert "OWED BY THE END OF THIS ARC" in last
        assert "What does the system actually want?" in last
        assert "in this chapter" in last

        earlier = self._prompt(bible, arc, plan, threads_owed=owed, chapters_left_in_arc=2)
        assert "OWED BY THE END OF THIS ARC" in earlier
        assert "last chapter." not in earlier

        assert "OWED BY THE END OF THIS ARC" not in self._prompt(bible, arc, plan)


class TestTheCastIsClosedAtThePlan:
    """PRD 6.4: `characters_present` resolves against the bible.

    Never checked, so a person the arc outline invented flowed through the
    chapter plan into the prose and was dropped at assembly — named in 30 of
    192 scenes of one run, drawn in none of them, with no reference portrait
    for production to use.
    """

    def _plans(self, *casts: list[str]) -> dict:
        return {
            "chapters": [
                {
                    "title": f"Chapter {i}",
                    "summary": "Something changes and it costs him.",
                    "beats": ["a", "b", "c"],
                    "cliffhanger": "Someone says his name",
                    "characters_present": cast,
                    "tier_at_chapter": "E",
                }
                for i, cast in enumerate(casts)
            ]
        }

    def _run(self, provider, bible, arc):
        return generate_chapter_outline(
            bible,
            None,
            arc,
            provider=provider,
            model="m",
            first_chapter_index=1,
            words_per_chapter=1800,
            retry=NO_WAIT,
        )

    def test_an_uncast_name_is_repaired_where_it_is_created(self, bible, arc) -> None:
        invented = self._plans(["Noh Kiyan", "Marlow Kade"], ["Noh Kiyan"])
        provider = StubProvider(invented, self._plans(["Noh Kiyan"], ["Noh Kiyan"]))
        plans = self._run(provider, bible, arc)
        assert len(provider.calls) == 2
        repair = provider.calls[1]["user"]
        assert "Marlow Kade" in repair and "by role" in repair
        assert all("Marlow Kade" not in c.characters_present for c in plans.chapters)

    def test_an_uncast_name_that_survives_repair_is_fatal(self, bible, arc) -> None:
        invented = self._plans(["Marlow Kade"], ["Noh Kiyan"])
        provider = StubProvider(invented, dict(invented))
        with pytest.raises(StoryGenerationError, match="after 2 attempts"):
            self._run(provider, bible, arc)

    def test_an_empty_cast_list_is_repaired(self, bible, arc) -> None:
        """An empty list hid the name its summary used from this very check."""
        provider = StubProvider(
            self._plans([], ["Noh Kiyan"]), self._plans(["Noh Kiyan"], ["Noh Kiyan"])
        )
        self._run(provider, bible, arc)
        assert len(provider.calls) == 2

    def test_a_near_miss_is_accepted_and_canonicalised(self, bible, arc) -> None:
        """A first name is the same person, and the prose prompt matches exactly."""
        provider = StubProvider(self._plans(["Noh"], ["noh kiyan", "Seo Danbi"]))
        plans = self._run(provider, bible, arc)
        assert len(provider.calls) == 1
        assert plans.chapters[0].characters_present == ["Noh Kiyan"]
        assert plans.chapters[1].characters_present == ["Noh Kiyan", "Seo Danbi"]

    def test_the_prompt_says_the_cast_is_closed(self, bible, arc) -> None:
        provider = StubProvider(self._plans(["Noh Kiyan"], ["Noh Kiyan"]))
        self._run(provider, bible, arc)
        user = provider.calls[0]["user"]
        assert "only named characters" in user
        assert "antagonist" in user and "by role" in user


def test_chapter_tail_returns_the_last_scenes(bible, plan) -> None:
    chapter = assemble_chapter(DraftChapter.model_validate(draft(5)), bible, plan, 1).chapter
    tail = chapter_tail(chapter, scenes=2)
    assert chapter.scenes[-1].narration in tail
    assert chapter.scenes[0].narration not in tail
