"""Pass 1e. PRD section 6.6.

The ledger is the story's memory, so its merge rules are the difference
between "chapter 12 knows what chapter 3 established" and a dead character
walking back on screen.

Corrections, not failures: an extraction pass getting a detail wrong must not
stop a seven-hour run, but it must not silently corrupt the memory either.
Every rejection is returned so it can be logged and reported.
"""

from __future__ import annotations

import pytest
from tests.test_bible import StubProvider, bible_payload

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.script import Chapter, Scene
from mnp_story.ledger import LEDGER_TOKEN_BUDGET, Ledger, update_ledger
from mnp_story.models import MAX_STATE_ITEMS, LedgerUpdate, StoryBible

NO_WAIT = RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0)
TIERS = ["F", "E", "D", "C", "B", "A", "S", "Sovereign"]


@pytest.fixture
def bible() -> StoryBible:
    return StoryBible.model_validate(bible_payload()).finalise()


MIN_SCENES = 5  # the contract floor (mnp_core.models.script.Chapter)


def chapter(chapter_id: str = "ch_01", first: int = 1, narrations=None) -> Chapter:
    texts = (
        list(narrations)
        if narrations
        else [
            "The gate behind them turned red and the sound of it was a pressure.",
            "He counted the exits twice and found the same answer both times.",
            "Rain came sideways off the causeway and nobody moved to shelter.",
            "The debt was called in before the hour turned over.",
            "She signed the ledger without reading what it cost her.",
        ]
    )
    while len(texts) < MIN_SCENES:
        texts.append(f"Filler line number {len(texts)} that nobody repeats.")
    return Chapter(
        chapter_id=chapter_id,
        title="A Chapter",
        scenes=[
            Scene(
                scene_id=f"{first + i:04d}",
                narration=text,
                image_prompt="a figure at a sealing gate, rain, low angle",
            )
            for i, text in enumerate(texts)
        ],
    )


def update(**kw) -> LedgerUpdate:
    base = {"protagonist_tier": "E"}
    base.update(kw)
    return LedgerUpdate.model_validate(base)


class TestTier:
    def test_tier_is_recorded(self, bible) -> None:
        led = Ledger()
        led.apply(update(protagonist_tier="D"), chapter(), tier_ladder=TIERS)
        assert led.protagonist_tier == "D"

    def test_tier_may_not_regress(self, bible) -> None:
        """The escalation gate reads this series; a dip would be a false fail."""
        led = Ledger(protagonist_tier="C")
        problems = led.apply(update(protagonist_tier="E"), chapter(), tier_ladder=TIERS)
        assert led.protagonist_tier == "C"
        assert any("regress" in p for p in problems)

    def test_tier_off_the_ladder_is_rejected(self, bible) -> None:
        led = Ledger(protagonist_tier="D")
        problems = led.apply(update(protagonist_tier="Godhood"), chapter(), tier_ladder=TIERS)
        assert led.protagonist_tier == "D"
        assert any("not on the ladder" in p for p in problems)

    def test_staying_level_is_allowed(self, bible) -> None:
        led = Ledger(protagonist_tier="D")
        assert led.apply(update(protagonist_tier="D"), chapter(), tier_ladder=TIERS) == []


class TestTierSeries:
    """`chapter_tiers` is what the escalation gate actually reads.

    The gate takes a per-chapter series, not the single current tier, so the
    ledger has to keep one entry per chapter as it goes. It had none, which is
    why the gate was skipped in every run.
    """

    def test_one_entry_per_chapter_in_write_order(self, bible) -> None:
        led = Ledger()
        led.apply(update(protagonist_tier="E"), chapter("ch_01"), tier_ladder=TIERS)
        led.apply(update(protagonist_tier="D"), chapter("ch_02", first=6), tier_ladder=TIERS)
        assert led.chapter_tiers == {"ch_01": "E", "ch_02": "D"}

    def test_a_refused_regression_records_the_tier_still_held(self, bible) -> None:
        led = Ledger(protagonist_tier="C")
        led.apply(update(protagonist_tier="E"), chapter("ch_04"), tier_ladder=TIERS)
        assert led.chapter_tiers == {"ch_04": "C"}, "not the value that was refused"

    def test_an_unstated_tier_leaves_a_gap_not_a_blank(self, bible) -> None:
        """A gap reads as 'no ledger tier recorded'; '' reads as off-ladder.

        Only the first describes what happened, and the difference shows up in
        the gate's findings rather than in this dict.
        """
        led = Ledger()
        led.apply(update(protagonist_tier=""), chapter("ch_01"), tier_ladder=TIERS)
        assert led.chapter_tiers == {}

    def test_the_series_survives_a_round_trip(self, bible) -> None:
        """`validate` re-runs the gate from continuity.json, so it must persist."""
        led = Ledger()
        led.apply(update(protagonist_tier="E"), chapter("ch_01"), tier_ladder=TIERS)
        again = Ledger.model_validate_json(led.model_dump_json())
        assert again.chapter_tiers == {"ch_01": "E"}


class TestDeath:
    def _dies(self) -> LedgerUpdate:
        return update(deaths=["Seo Danbi"])

    def test_death_is_recorded_with_its_chapter(self) -> None:
        led = Ledger()
        led.apply(self._dies(), chapter("ch_02"), tier_ladder=TIERS)
        assert led.deaths == {"Seo Danbi": "ch_02"}
        assert led.is_dead("Seo Danbi")

    def test_a_dead_character_cannot_be_updated(self) -> None:
        """The failure this exists to prevent: someone acting after they died."""
        led = Ledger()
        led.apply(self._dies(), chapter("ch_02"), tier_ladder=TIERS)
        problems = led.apply(
            update(
                character_states=[
                    {"name": "Seo Danbi", "alive": True, "location": "the causeway"}
                ]
            ),
            chapter("ch_03", first=6),
            tier_ladder=TIERS,
        )
        assert any("died in ch_02" in p for p in problems)
        assert "Seo Danbi" not in led.character_states

    def test_death_marks_an_existing_state_dead(self) -> None:
        led = Ledger()
        led.apply(
            update(character_states=[{"name": "Seo Danbi", "alive": True}]),
            chapter("ch_01"),
            tier_ladder=TIERS,
        )
        led.apply(self._dies(), chapter("ch_02", first=6), tier_ladder=TIERS)
        assert led.character_states["Seo Danbi"].alive is False


class TestThreads:
    def _thread(self, **kw) -> dict:
        base = {"label": "what the ledger wants", "status": "open"}
        base.update(kw)
        return base

    def test_open_thread_is_tracked(self) -> None:
        led = Ledger()
        led.apply(update(threads=[self._thread()]), chapter(), tier_ladder=TIERS)
        assert [t.label for t in led.open_threads()] == ["what the ledger wants"]

    def test_closing_requires_a_resolving_scene(self) -> None:
        """Declaring a mystery solved is not solving it on the page."""
        led = Ledger()
        problems = led.apply(
            update(threads=[self._thread(status="closed")]), chapter(), tier_ladder=TIERS
        )
        assert any("no resolving scene" in p for p in problems)
        assert led.threads["what_the_ledger_wants"].status == "open"

    def test_resolving_scene_must_exist_in_this_chapter(self) -> None:
        led = Ledger()
        problems = led.apply(
            update(threads=[self._thread(status="closed", resolved_by_scene_id="9999")]),
            chapter(),
            tier_ladder=TIERS,
        )
        assert any("not in ch_01" in p for p in problems)
        assert led.threads["what_the_ledger_wants"].status == "open"

    def test_valid_closure_is_accepted_and_stamped(self) -> None:
        led = Ledger()
        problems = led.apply(
            update(threads=[self._thread(status="closed", resolved_by_scene_id="0003")]),
            chapter(),
            tier_ladder=TIERS,
        )
        assert problems == []
        thread = led.threads["what_the_ledger_wants"]
        assert thread.status == "closed"
        assert thread.resolved_in_chapter == "ch_01"
        assert led.open_threads() == []

    def test_a_closed_thread_does_not_reopen(self) -> None:
        led = Ledger()
        led.apply(
            update(threads=[self._thread(status="closed", resolved_by_scene_id="0003")]),
            chapter(),
            tier_ladder=TIERS,
        )
        led.apply(
            update(threads=[self._thread(status="open")]),
            chapter("ch_02", first=6),
            tier_ladder=TIERS,
        )
        assert led.threads["what_the_ledger_wants"].status == "closed"


class TestThreadIdentity:
    """One thread is one entry, however the extraction pass names it.

    A measured five-chapter run recorded eleven threads for a story with four.
    The extraction pass returned `thread_id` for one chapter and only `label`
    for the next, `apply` keyed each by whatever it got, and the same thread
    ended up open under `cost_of_close` and closed under `The full cost of
    close killing`. The closure gate then failed a story that had answered its
    question, and the bundle was marked unshippable for it.
    """

    def _close(self, **kw) -> dict:
        base = {
            "label": "The full cost of close killing",
            "status": "closed",
            "resolved_by_scene_id": "0007",  # lives in ch_02, where it closes
        }
        base.update(kw)
        return base

    def test_an_id_and_its_label_are_one_thread(self) -> None:
        led = Ledger()
        led.apply(
            update(
                threads=[
                    {"thread_id": "cost_of_close", "label": "The full cost of close killing"}
                ]
            ),
            chapter(),
            tier_ladder=TIERS,
        )
        led.apply(
            update(threads=[self._close()]),  # no thread_id this time
            chapter("ch_02", first=6),
            tier_ladder=TIERS,
        )
        assert list(led.threads) == ["cost_of_close"], "one entry, not two"
        assert led.threads["cost_of_close"].status == "closed"

    def test_the_registry_wording_survives_paraphrase(self) -> None:
        """The outline named the question; extraction rephrases it every time."""
        led = Ledger()
        led.seed_threads([_registry_entry()])
        led.apply(
            update(
                threads=[
                    {
                        "thread_id": "whose_memories_are_his",
                        "label": "whether any memory is still his",
                    }
                ]
            ),
            chapter(),
            tier_ladder=TIERS,
        )
        assert led.threads["whose_memories_are_his"].label == "whose memories are his"

    def test_closure_lands_on_the_registered_thread(self) -> None:
        led = Ledger()
        led.seed_threads([_registry_entry()])
        led.apply(
            update(
                threads=[
                    {
                        "label": "whose memories are his",
                        "status": "closed",
                        "resolved_by_scene_id": "0004",
                    }
                ]
            ),
            chapter(),
            tier_ladder=TIERS,
        )
        assert led.threads["whose_memories_are_his"].status == "closed"
        assert led.open_threads() == []


class TestSeeding:
    """The outline's questions are open before chapter one is written.

    Without seeding, the ledger starts empty, the extraction pass is shown no
    open questions on the first chapter, and it invents labels from the prose.
    Those never line up with the registry, so the closure gate reports every
    registered thread as untouched while the invented duplicates sit beside it.
    """

    def test_registry_entries_start_open(self) -> None:
        led = Ledger()
        led.seed_threads([_registry_entry()])
        assert [t.thread_id for t in led.open_threads()] == ["whose_memories_are_his"]

    def test_seeding_is_idempotent(self) -> None:
        """Resume calls it again; it must not duplicate or reopen."""
        led = Ledger()
        led.seed_threads([_registry_entry()])
        led.apply(
            update(
                threads=[
                    {
                        "thread_id": "whose_memories_are_his",
                        "label": "whose memories are his",
                        "status": "closed",
                        "resolved_by_scene_id": "0002",
                    }
                ]
            ),
            chapter(),
            tier_ladder=TIERS,
        )
        led.seed_threads([_registry_entry()])
        assert len(led.threads) == 1
        assert led.threads["whose_memories_are_his"].status == "closed"

    def test_a_paraphrase_still_matches_after_the_label_is_restored(self) -> None:
        """The residual gap once the registry's wording wins the label slot.

        Chapter one calls the thread by its id and paraphrases the label;
        `apply` keeps the registry wording for the prompt, which discards the
        paraphrase. Chapter two then supplies only that paraphrase, and without
        a remembered alias it opens a second entry for the same thread — the
        exact duplication this whole class exists to prevent.
        """
        led = Ledger()
        led.seed_threads([_registry_entry()])
        led.apply(
            update(
                threads=[
                    {
                        "thread_id": "whose_memories_are_his",
                        "label": "the full cost of close killing",
                    }
                ]
            ),
            chapter(),
            tier_ladder=TIERS,
        )
        led.apply(
            update(
                threads=[
                    {
                        "label": "the full cost of close killing",
                        "status": "closed",
                        "resolved_by_scene_id": "0007",
                    }
                ]
            ),
            chapter("ch_02", first=6),
            tier_ladder=TIERS,
        )
        assert len(led.threads) == 1
        assert led.threads["whose_memories_are_his"].status == "closed"

    def test_aliases_survive_a_round_trip(self) -> None:
        """Resume reloads the ledger from disk; the aliases have to come too."""
        led = Ledger()
        led.seed_threads([_registry_entry()])
        led.apply(
            update(
                threads=[
                    {"thread_id": "whose_memories_are_his", "label": "a different wording"}
                ]
            ),
            chapter(),
            tier_ladder=TIERS,
        )
        again = Ledger.model_validate_json(led.model_dump_json())
        again.apply(
            update(
                threads=[
                    {
                        "label": "a different wording",
                        "status": "closed",
                        "resolved_by_scene_id": "0007",
                    }
                ]
            ),
            chapter("ch_02", first=6),
            tier_ladder=TIERS,
        )
        assert len(again.threads) == 1

    def test_the_question_reaches_the_prompt(self) -> None:
        """Chapter one should be written against what the story owes, not silence."""
        led = Ledger()
        led.seed_threads([_registry_entry()])
        led.apply(update(), chapter(), tier_ladder=TIERS)
        assert "Can he still say which memories are his own?" in led.render()


class TestSceneIdCitation:
    """The prompt shows `[0068]`, so the model answers `[0068]`.

    Rejecting the format we ourselves displayed forced three threads back open
    in one measured run, which was enough on its own to fail the structural
    closure gate.
    """

    @pytest.mark.parametrize("cited", ["0003", "[0003]", " 0003 ", "scene 0003"])
    def test_accepted_forms(self, cited: str) -> None:
        led = Ledger()
        problems = led.apply(
            update(
                threads=[
                    {"label": "a question", "status": "closed", "resolved_by_scene_id": cited}
                ]
            ),
            chapter(),
            tier_ladder=TIERS,
        )
        assert problems == [], cited
        assert led.threads["a_question"].status == "closed"

    def test_the_stored_id_is_normalised(self) -> None:
        """The gate matches it against script scene ids, which carry no brackets."""
        led = Ledger()
        led.apply(
            update(
                threads=[
                    {
                        "label": "a question",
                        "status": "closed",
                        "resolved_by_scene_id": "[0003]",
                    }
                ]
            ),
            chapter(),
            tier_ladder=TIERS,
        )
        assert led.threads["a_question"].resolved_by_scene_id == "0003"

    def test_a_genuinely_absent_scene_is_still_refused(self) -> None:
        """Normalising the format must not loosen the check itself."""
        led = Ledger()
        problems = led.apply(
            update(
                threads=[
                    {
                        "label": "a question",
                        "status": "closed",
                        "resolved_by_scene_id": "[9999]",
                    }
                ]
            ),
            chapter(),
            tier_ladder=TIERS,
        )
        assert any("not in ch_01" in p for p in problems)
        assert led.threads["a_question"].status == "open"


def _registry_entry():
    from mnp_story.models import ThreadRegistryEntry

    entry = ThreadRegistryEntry.model_validate(
        {
            "label": "whose memories are his",
            "question": "Can he still say which memories are his own?",
            "importance": "major",
            "opened_in_arc": 1,
            "must_close_by_arc": 2,
        }
    )
    entry.thread_id = "whose_memories_are_his"
    return entry


class TestTierReconciliation:
    """What the prose says versus what the plan intended.

    Extraction carries this signal badly, and the ledger's "never regress"
    rule amplifies one bad reading into a permanently pinned series. A
    measured five-chapter run recorded the same tier five times because
    chapter one was misread four rungs high.
    """

    def _agreed(self, extracted: str, planned: str) -> str:
        from mnp_story.ledger import _agreed_tier

        return _agreed_tier(extracted, planned, TIERS, "ch_01")

    def test_the_prose_wins_when_it_is_plausible(self) -> None:
        """The gate must check what was written, not the plan against itself."""
        assert self._agreed("E", "F") == "E"
        assert self._agreed("D", "D") == "D"

    def test_a_wild_reading_defers_to_the_plan(self) -> None:
        assert self._agreed("Sovereign", "F") == "F"

    def test_a_blank_reading_falls_back_to_the_plan(self) -> None:
        """Narration rarely names a tier out loud."""
        assert self._agreed("", "C") == "C"

    def test_an_off_ladder_reading_is_left_for_apply_to_reject(self) -> None:
        """One rule per place: this function reconciles, `apply` validates."""
        assert self._agreed("Godhood", "F") == "Godhood"

    def test_no_plan_means_the_prose_stands(self) -> None:
        assert self._agreed("D", "") == "D"

    def test_one_rung_of_drift_is_honest_not_a_misread(self) -> None:
        """Prose may show a climb a chapter early or late."""
        from mnp_story.ledger import MAX_TIER_DRIFT

        assert MAX_TIER_DRIFT == 1
        assert self._agreed(TIERS[3], TIERS[2]) == TIERS[3]
        assert self._agreed(TIERS[4], TIERS[2]) == TIERS[2]


class TestPhraseCounting:
    def test_repeats_are_counted_locally(self) -> None:
        """Counted, never asked for: a model approximates, code is exact."""
        repeated = "the air grew heavy and cold"
        led = Ledger()
        led.apply(update(), chapter(narrations=[repeated] * 5), tier_ladder=TIERS)
        assert led.phrase_usage["the air grew heavy and"] == 5

    def test_overused_phrases_feed_the_ban_list(self) -> None:
        led = Ledger()
        led.apply(
            update(),
            chapter(narrations=["a chill ran down his spine"] * 3),
            tier_ladder=TIERS,
        )
        assert "a chill ran down his" in led.overused_phrases()

    def test_a_single_use_is_not_banned(self) -> None:
        led = Ledger()
        led.apply(update(), chapter(), tier_ladder=TIERS)
        assert led.overused_phrases(threshold=2) == []

    def test_counts_accumulate_across_chapters(self) -> None:
        led = Ledger()
        for i, cid in enumerate(("ch_01", "ch_02")):
            led.apply(
                update(),
                chapter(cid, first=1 + i * 5, narrations=["the same five words here"] * 2),
                tier_ladder=TIERS,
            )
        assert led.phrase_usage["the same five words here"] == 4


class TestRendering:
    def test_empty_ledger_renders_nothing(self) -> None:
        assert Ledger().render() == ""

    def test_render_states_the_essentials(self) -> None:
        led = Ledger()
        led.apply(
            update(
                protagonist_tier="D",
                character_states=[
                    {
                        "name": "Noh Kiyan",
                        "tier": "D",
                        "location": "the causeway",
                        "injuries": ["cracked ribs"],
                    }
                ],
                established_facts=["Gates cannot be exited until the boss dies"],
                threads=[{"label": "what the ledger wants", "status": "open"}],
                deaths=["Seo Danbi"],
            ),
            chapter(),
            tier_ladder=TIERS,
        )
        text = led.render()
        assert "Through ch_01" in text
        assert "cracked ribs" in text
        assert "Gates cannot be exited" in text
        assert "what the ledger wants" in text
        assert "Seo Danbi" in text

    def test_dead_characters_are_flagged_loudly(self) -> None:
        led = Ledger()
        led.apply(
            update(
                character_states=[{"name": "Seo Danbi", "alive": False}],
                deaths=["Seo Danbi"],
            ),
            chapter(),
            tier_ladder=TIERS,
        )
        assert "may not appear or act" in led.render()


def _chapters_of_facts(chapters: int, per_chapter: int = 8) -> Ledger:
    """A record shaped like a measured one: ~8 facts a chapter, ~190 chars each."""
    led = Ledger()
    for n in range(1, chapters + 1):
        led.apply(
            update(
                established_facts=[
                    f"Fact {i} of chapter {n}: the lamp-houses on the eastern quay "
                    "stay dark once snuffed, and the guild records every one of them "
                    "in a ledger that nobody below the rank of warden may open."
                    for i in range(per_chapter)
                ]
            ),
            chapter(f"ch_{n:02d}", first=1 + (n - 1) * MIN_SCENES),
            tier_ladder=TIERS,
        )
    return led


class TestTheRecordIsRenderedWhole:
    """Every fact reaches the prompt while the record fits its budget.

    `render` used to show the newest 25 facts whatever the size. A measured
    ten-chapter record held 76, about 4,200 tokens in full against a budget
    of 6,000, and its last chapters were written and audited against 1,800:
    chapter nine re-snuffed two streets that went dark in chapter three.
    """

    def test_a_measured_size_record_is_shown_in_full(self) -> None:
        led = _chapters_of_facts(10)
        assert len(led.established_facts) == 80
        assert led.approx_tokens() < LEDGER_TOKEN_BUDGET
        text = led.render()
        assert "Fact 0 of chapter 1:" in text, "the old window cut at the newest 25"
        assert text.count("\n- Fact ") == 80

    def test_over_the_budget_the_newest_that_fit_are_shown(self, caplog) -> None:
        led = _chapters_of_facts(4)
        with caplog.at_level("WARNING"):
            text = led.render(token_budget=500)
        assert "Fact 7 of chapter 4:" in text
        assert "Fact 0 of chapter 1:" not in text
        assert len(text) // 4 <= 500
        assert "over the 500-token prompt budget" in caplog.text

    def test_the_prompt_says_what_it_is_not_showing(self) -> None:
        """An audit that thinks it sees the whole record reports gaps as absences."""
        text = _chapters_of_facts(4).render(token_budget=500)
        assert "earlier facts, ch_01 to" in text
        assert "may still be established" in text

    def test_rendering_never_deletes_anything(self) -> None:
        led = _chapters_of_facts(4)
        led.render(token_budget=100)
        assert len(led.established_facts) == 32

    def test_folding_never_prunes_the_record(self, bible) -> None:
        """`fold_update` compacted to 20 facts past the budget; PRD 6.6 says never."""
        from mnp_story.ledger import fold_update

        led = _chapters_of_facts(40)
        assert led.approx_tokens() > LEDGER_TOKEN_BUDGET
        fold_update(
            led, update(established_facts=["one more"]), chapter("ch_41"), tier_ladder=TIERS
        )
        assert len(led.established_facts) == 40 * 8 + 1

    def test_the_size_is_the_whole_records(self) -> None:
        """Measured on what `render` capped, the budget check could never fire."""
        led = _chapters_of_facts(40)
        assert led.approx_tokens() > LEDGER_TOKEN_BUDGET
        assert len(led.render()) // 4 <= LEDGER_TOKEN_BUDGET


class TestCharacterStateCarriesForward:
    """A character's record is merged, never replaced (PRD 6.6: never pruned).

    Replaced, it held only what the latest chapter mentioned. A measured
    protagonist reached chapter ten without any of the five permanent
    injuries of chapters one to five, and ch_07-ch_09 each paid a ledger
    repair against a hidden cap of 6.
    """

    def _state(self, led: Ledger, cid: str, n: int, **state) -> list[str]:
        return led.apply(
            update(character_states=[{"name": "Noh Kiyan", **state}]),
            chapter(cid, first=1 + (n - 1) * MIN_SCENES),
            tier_ladder=TIERS,
        )

    def test_an_unmentioned_injury_survives_the_next_chapter(self) -> None:
        led = Ledger()
        self._state(led, "ch_01", 1, injuries=["Two dead fingers on the left hand"])
        self._state(led, "ch_02", 2, location="the flooded pier", injuries=[])
        state = led.character_states["Noh Kiyan"]
        assert state.injuries == ["Two dead fingers on the left hand"]
        assert state.location == "the flooded pier"

    def test_what_a_chapter_adds_is_appended(self) -> None:
        led = Ledger()
        self._state(led, "ch_01", 1, injuries=["cracked ribs"], knows=["the gate lies"])
        self._state(led, "ch_02", 2, injuries=["burned palm"], abilities=["sees mana"])
        state = led.character_states["Noh Kiyan"]
        assert state.injuries == ["cracked ribs", "burned palm"]
        assert state.knows == ["the gate lies"]
        assert state.abilities == ["sees mana"]

    def test_only_no_longer_takes_something_away(self) -> None:
        led = Ledger()
        self._state(led, "ch_01", 1, injuries=["cracked ribs", "burned palm"])
        problems = self._state(led, "ch_02", 2, no_longer=["Cracked ribs."])
        assert led.character_states["Noh Kiyan"].injuries == ["burned palm"]
        assert problems == []

    def test_a_clearing_that_matches_nothing_is_reported(self) -> None:
        """A paraphrased removal would leave the item recorded, silently."""
        led = Ledger()
        self._state(led, "ch_01", 1, injuries=["cracked ribs"])
        problems = self._state(led, "ch_02", 2, no_longer=["his ribs"])
        assert led.character_states["Noh Kiyan"].injuries == ["cracked ribs"]
        assert any("matches nothing recorded" in p for p in problems)

    def test_a_restated_item_is_not_recorded_twice(self) -> None:
        led = Ledger()
        self._state(led, "ch_01", 1, injuries=["cracked ribs"])
        self._state(led, "ch_02", 2, injuries=["Cracked  ribs", "a new scar"])
        assert led.character_states["Noh Kiyan"].injuries == ["cracked ribs", "a new scar"]

    def test_a_blank_scalar_keeps_the_last_known(self) -> None:
        led = Ledger()
        self._state(led, "ch_01", 1, tier="E", location="the causeway")
        self._state(led, "ch_02", 2)
        state = led.character_states["Noh Kiyan"]
        assert (state.tier, state.location) == ("E", "the causeway")

    def test_a_forty_five_chapter_story_fits_and_reloads(self) -> None:
        """A mark a chapter, every chapter: the story this premise describes.

        The record keeps all forty-five: the cap of forty is the prompt's now
        (PRD 6.6). It used to drop the oldest from the record, and a
        permanent mark from chapter one was gone by chapter forty-one."""
        led = Ledger()
        problems: list[str] = []
        for n in range(1, 46):
            problems += self._state(led, f"ch_{n:02d}", n, injuries=[f"the mark of flame {n}"])
        injuries = led.character_states["Noh Kiyan"].injuries
        assert len(injuries) == 45
        assert injuries[0] == "the mark of flame 1"
        assert not any("dropped the oldest" in p for p in problems)
        # With nothing compacted, the prompt shows the newest forty and says so.
        text = led.render()
        assert "the mark of flame 45" in text and "the mark of flame 5," not in text
        assert f"[{45 - MAX_STATE_ITEMS} earlier not shown]" in text
        # The record is reloaded on resume and by `validate`.
        assert Ledger.model_validate_json(led.model_dump_json()) == led

    def test_past_the_records_own_bound_the_oldest_go_said(self) -> None:
        """The fallback bound on the record itself, far past what a prompt shows."""
        from mnp_story.ledger import CharacterState, is_capacity_notice, merge_state
        from mnp_story.models import MAX_RECORD_ITEMS

        full = CharacterState(
            name="Noh Kiyan", injuries=[f"scar {i}" for i in range(MAX_RECORD_ITEMS)]
        )
        merged, problems = merge_state(
            full, CharacterState(name="Noh Kiyan", injuries=["one more scar"])
        )
        injuries = merged.injuries
        assert len(injuries) == MAX_RECORD_ITEMS
        assert injuries[-1] == "one more scar" and "scar 0" not in injuries
        assert any(is_capacity_notice(p) for p in problems), "said, not silent"

    def test_a_chapter_can_add_more_than_the_old_cap(self) -> None:
        """Seven injuries failed a cap of six in three measured chapters."""
        parsed = LedgerUpdate.model_validate(
            {
                "protagonist_tier": "E",
                "character_states": [
                    {"name": "Noh Kiyan", "injuries": [f"wound {i}" for i in range(8)]}
                ],
            }
        )
        assert len(parsed.character_states[0].injuries) == 8

    def test_the_bound_says_how_many_to_give(self) -> None:
        from mnp_story.models import STATE_ITEMS_ASKED, CharacterUpdate

        for name in ("injuries", "abilities", "knows", "no_longer"):
            assert f"At most {STATE_ITEMS_ASKED}" in (
                CharacterUpdate.model_fields[name].description or ""
            ), name

    def test_extraction_is_shown_the_recorded_state(self, bible) -> None:
        led = Ledger(through_chapter="ch_01")
        self._state(
            led,
            "ch_01",
            1,
            location="the causeway",
            injuries=["Two dead fingers on the left hand"],
        )
        provider = StubProvider({"protagonist_tier": ""})
        update_ledger(
            led, chapter("ch_02", first=6), bible, provider=provider, model="m", retry=NO_WAIT
        )
        user = provider.calls[0]["user"]
        assert "RECORDED STATE" in user
        assert "injury: Two dead fingers on the left hand" in user
        assert "no_longer" in provider.calls[0]["system"]

    def test_the_injury_survives_an_extraction_that_omits_it(self, bible) -> None:
        """End to end through the paid path, with a model that says nothing."""
        led = Ledger()
        self._state(led, "ch_01", 1, injuries=["Two dead fingers on the left hand"])
        provider = StubProvider(
            {
                "protagonist_tier": "",
                "character_states": [{"name": "Noh Kiyan", "location": "the pier"}],
            }
        )
        update_ledger(
            led, chapter("ch_02", first=6), bible, provider=provider, model="m", retry=NO_WAIT
        )
        assert led.character_states["Noh Kiyan"].injuries == [
            "Two dead fingers on the left hand"
        ]

    def test_a_short_form_joins_the_cast_record(self, bible) -> None:
        """Keyed by the name extraction wrote, "Noh" would be a second record."""
        led = Ledger()
        self._state(led, "ch_01", 1, injuries=["cracked ribs"])
        provider = StubProvider(
            {
                "protagonist_tier": "",
                "character_states": [{"name": "Noh", "injuries": ["burned palm"]}],
            }
        )
        update_ledger(
            led, chapter("ch_02", first=6), bible, provider=provider, model="m", retry=NO_WAIT
        )
        assert list(led.character_states) == ["Noh Kiyan"]
        assert led.character_states["Noh Kiyan"].injuries == ["cracked ribs", "burned palm"]

    def test_a_death_under_a_short_form_is_the_cast_members(self, bible) -> None:
        """Filed under "Noh", the death reached nobody: Noh Kiyan stayed alive
        in the record, and a later chapter's state for him was accepted."""
        led = Ledger()
        self._state(led, "ch_01", 1, injuries=["cracked ribs"])
        provider = StubProvider({"protagonist_tier": "", "deaths": ["Noh"]})
        update_ledger(
            led, chapter("ch_02", first=6), bible, provider=provider, model="m", retry=NO_WAIT
        )
        assert led.deaths == {"Noh Kiyan": "ch_02"}
        assert led.character_states["Noh Kiyan"].alive is False
        problems = self._state(led, "ch_03", 3, location="the pier")
        assert any("died in ch_02" in p for p in problems)


class TestAnUncastDeathKillsNobodyInTheCast:
    """Folded through the tolerant resolver, an uncast person who died was
    recorded as a cast member, who was then dead to every later chapter:
    barred from its prompt, and each appearance audited as a contradiction."""

    @pytest.fixture
    def cast(self):
        from tests.test_chapters import _cast

        return _cast("Isel Varne", "The Hollow King", "Oren Dask")

    @pytest.mark.parametrize("written", ["the night clerk", "Oren Brask"])
    def test_as_a_death(self, cast, written: str) -> None:
        led = Ledger()
        provider = StubProvider({"protagonist_tier": "", "deaths": [written]})
        update_ledger(led, chapter(), cast, provider=provider, model="m", retry=NO_WAIT)
        assert led.deaths == {written: "ch_01"}

    @pytest.mark.parametrize("written", ["the night clerk", "Oren Brask"])
    def test_as_a_state(self, cast, written: str) -> None:
        led = Ledger()
        provider = StubProvider(
            {"protagonist_tier": "", "character_states": [{"name": written, "alive": False}]}
        )
        update_ledger(led, chapter(), cast, provider=provider, model="m", retry=NO_WAIT)
        assert list(led.deaths) == [written]
        assert not [c.name for c in cast.characters if led.is_dead(c.name)]

    def test_a_short_form_still_finds_its_cast_member(self, cast) -> None:
        led = Ledger()
        provider = StubProvider({"protagonist_tier": "", "deaths": ["Hollow King"]})
        update_ledger(led, chapter(), cast, provider=provider, model="m", retry=NO_WAIT)
        assert list(led.deaths) == ["The Hollow King"]

    def test_the_page_settles_a_shared_surname_but_never_a_death(self) -> None:
        """Two Durrows in the cast, one on the page. A living "Durrow" is
        hers; a dead one could be a relation nobody cast, so it stays as
        written rather than killing her."""
        from tests.test_chapters import _titled_bible

        bible = _titled_bible()
        base = chapter()
        on_page = base.model_copy(
            update={
                "scenes": [
                    s.model_copy(update={"characters_in_scene": ["tamsin_durrow"]})
                    for s in base.scenes
                ]
            }
        )

        def fold(**state) -> Ledger:
            led = Ledger()
            provider = StubProvider(
                {"protagonist_tier": "", "character_states": [{"name": "Durrow", **state}]}
            )
            update_ledger(led, on_page, bible, provider=provider, model="m", retry=NO_WAIT)
            return led

        assert list(fold(location="the archive").character_states) == ["Tamsin Durrow"]
        dead = fold(alive=False)
        assert list(dead.deaths) == ["Durrow"]
        assert not dead.is_dead("Tamsin Durrow")

    def test_dead_stays_dead_when_records_merge(self) -> None:
        from mnp_story.ledger import merge_state
        from mnp_story.models import CharacterState

        dead = CharacterState(name="Seo Danbi", alive=False, injuries=["a"])
        merged, _ = merge_state(dead, CharacterState(name="Seo Danbi", injuries=["b"]))
        assert merged.alive is False
        assert merged.injuries == ["a", "b"]


class TestUpdateLedger:
    def test_extracts_merges_and_returns_corrections(self, bible) -> None:
        provider = StubProvider(
            {
                "protagonist_tier": "D",
                "established_facts": ["Gates reopen larger when cleared early"],
                "character_states": [{"name": "Noh Kiyan", "tier": "D"}],
                "threads": [{"label": "what it wants", "status": "open"}],
                "deaths": [],
                "elapsed": "four hours",
                "set_pieces": ["sealed in with a dying party"],
            }
        )
        led = Ledger()
        problems = update_ledger(
            led, chapter(), bible, provider=provider, model="m", retry=NO_WAIT
        )
        assert problems == []
        assert led.protagonist_tier == "D"
        assert led.through_chapter == "ch_01"
        assert "sealed in with a dying party" in led.used_set_pieces

    def test_prompt_carries_the_prose_and_open_questions(self, bible) -> None:
        provider = StubProvider({"protagonist_tier": "E"})
        led = Ledger()
        led.threads["earlier"] = LedgerUpdate.model_validate(
            {"protagonist_tier": "E", "threads": [{"label": "earlier"}]}
        ).threads[0]
        update_ledger(led, chapter(), bible, provider=provider, model="m", retry=NO_WAIT)
        user = provider.calls[0]["user"]
        assert "[0001]" in user, "scene ids must be visible for thread evidence"
        assert "earlier" in user
        assert " < ".join(bible.power_system.tiers) in user

    def test_costs_are_attributed(self, bible) -> None:
        costs = CostTracker()
        update_ledger(
            Ledger(),
            chapter(),
            bible,
            provider=StubProvider({"protagonist_tier": "E"}),
            model="m",
            costs=costs,
            retry=NO_WAIT,
        )
        assert costs.by_stage["ledger"] > 0

    def _disputed(self, **kw):
        from mnp_story.audit import Contradiction

        base = {
            "severity": "major",
            "scene_id": "0002",
            "claim": "claiming a rival is the one thing the harbour guild could never forgive",
            "conflicts_with": "rule 4",
        }
        base.update(kw)
        return [Contradiction.model_validate(base)]

    def test_unresolved_contradictions_are_shown_to_extraction(self, bible) -> None:
        """An accepted-with-unresolved chapter was extracted like a clean one."""
        provider = StubProvider({"protagonist_tier": ""})
        update_ledger(
            Ledger(),
            chapter(),
            bible,
            provider=provider,
            model="m",
            retry=NO_WAIT,
            disputed=self._disputed(),
        )
        user = provider.calls[0]["user"]
        assert "REJECTED BY THE CONTINUITY AUDIT" in user
        assert "could never forgive" in user

    def test_a_fact_restating_a_rejected_claim_is_not_recorded(self, bible) -> None:
        provider = StubProvider(
            {
                "protagonist_tier": "",
                "established_facts": [
                    "Claiming a rival is the one thing the harbour guild could never forgive",
                    "The causeway floods at dusk",
                ],
            }
        )
        led = Ledger()
        problems = update_ledger(
            led,
            chapter(),
            bible,
            provider=provider,
            model="m",
            retry=NO_WAIT,
            disputed=self._disputed(),
        )
        facts = [f.fact for f in led.established_facts]
        assert facts == ["The causeway floods at dusk"]
        assert any("dropped fact" in p and "[0002]" in p for p in problems)

    def test_a_fact_matching_only_the_conflicting_rule_is_kept(self, bible) -> None:
        """`conflicts_with` quotes the rule; restating the rule is correct."""
        rule = "A lamplighter may claim the flame of a rival ranked equal or higher"
        provider = StubProvider(
            {"protagonist_tier": "", "established_facts": [f"{rule}, and only then."]}
        )
        led = Ledger()
        update_ledger(
            led,
            chapter(),
            bible,
            provider=provider,
            model="m",
            retry=NO_WAIT,
            disputed=self._disputed(conflicts_with=rule),
        )
        assert [f.fact for f in led.established_facts] == [f"{rule}, and only then."]

    def test_the_world_rules_are_shown_to_extraction(self, bible) -> None:
        """So a misreading of one is not recorded as a new rule."""
        provider = StubProvider({"protagonist_tier": ""})
        update_ledger(Ledger(), chapter(), bible, provider=provider, model="m", retry=NO_WAIT)
        assert bible.world.rules[0] in provider.calls[0]["user"]

    def test_extraction_is_anchored_on_the_tier_before_the_chapter(self, bible) -> None:
        """Tier words used as imagery were read as rank; unstated, the tier
        held going in is the answer, and extraction is now told what it was."""
        provider = StubProvider({"protagonist_tier": ""})
        update_ledger(
            Ledger(protagonist_tier="D", through_chapter="ch_01"),
            chapter("ch_02", first=6),
            bible,
            provider=provider,
            model="m",
            retry=NO_WAIT,
        )
        assert "TIER BEFORE THIS CHAPTER\nD" in provider.calls[0]["user"]
        assert "imagery" in provider.calls[0]["system"]

    def test_an_ordinary_fact_list_is_not_a_schema_failure(self) -> None:
        """Thirteen is what a real 48-scene chapter returned. A hidden cap of
        ten turned that into a paid repair on most chapters of two runs."""
        parsed = LedgerUpdate.model_validate(
            {
                "protagonist_tier": "E",
                "established_facts": [f"Fact {i} holds from here on." for i in range(13)],
            }
        )
        assert len(parsed.established_facts) == 13

    def test_thirteen_facts_cost_one_call(self, bible) -> None:
        provider = StubProvider(
            {
                "protagonist_tier": "E",
                "established_facts": [f"Rule {i} binds every lamplit hall." for i in range(13)],
            }
        )
        led = Ledger()
        update_ledger(led, chapter(), bible, provider=provider, model="m", retry=NO_WAIT)
        assert len(provider.calls) == 1, "no repair round-trip"
        assert len(led.established_facts) == 13

    def test_round_trips_as_json(self, bible) -> None:
        """The ledger is persisted per chapter and reloaded on resume."""
        led = Ledger()
        led.apply(
            update(
                character_states=[{"name": "Noh Kiyan", "tier": "D"}],
                threads=[{"label": "open one", "status": "open"}],
            ),
            chapter(),
            tier_ladder=TIERS,
        )
        again = Ledger.model_validate_json(led.model_dump_json())
        assert again == led


class TestPlannedTierFallback:
    """Narration rarely names a tier out loud.

    A measured chapter mentioned none at all, so extraction returned it blank
    — and a blank tier series makes the escalation gate fail for the wrong
    reason. The chapter outline already decided the value.
    """

    def test_blank_extraction_falls_back_to_the_plan(self, bible) -> None:
        provider = StubProvider({"protagonist_tier": ""})
        led = Ledger()
        update_ledger(
            led,
            chapter(),
            bible,
            provider=provider,
            model="m",
            planned_tier="D",
            retry=NO_WAIT,
        )
        assert led.protagonist_tier == "D"

    def test_an_extracted_tier_wins_over_the_plan(self, bible) -> None:
        """The prose is the authority when it actually says something."""
        provider = StubProvider({"protagonist_tier": "C"})
        led = Ledger()
        update_ledger(
            led,
            chapter(),
            bible,
            provider=provider,
            model="m",
            planned_tier="D",
            retry=NO_WAIT,
        )
        assert led.protagonist_tier == "C"

    def test_no_plan_and_no_extraction_leaves_it_blank(self, bible) -> None:
        provider = StubProvider({"protagonist_tier": ""})
        led = Ledger()
        update_ledger(led, chapter(), bible, provider=provider, model="m", retry=NO_WAIT)
        assert led.protagonist_tier == ""


class TestARecordThatLagsThePlan:
    """Extraction is told to report the tier held before the chapter when
    none is stated. After a missed crossing that echo kept the record a rung
    below the plan through every chapter that did not cross, and failed the
    arc structurally where nothing could repair it."""

    def _update(self, bible, *, planned_before: str) -> Ledger:
        led = Ledger()
        led.protagonist_tier = "E"  # ch_01 planned a crossing to D and missed it
        update_ledger(
            led,
            chapter("ch_02", first=6),
            bible,
            provider=StubProvider({"protagonist_tier": "E"}),
            model="m",
            planned_tier="D",
            planned_before=planned_before,
            retry=NO_WAIT,
        )
        return led

    def test_a_chapter_that_holds_its_tier_records_the_plan(self, bible) -> None:
        """Told "at D throughout", so the E it echoed is the record's lag."""
        assert self._update(bible, planned_before="D").protagonist_tier == "D"

    def test_a_chapter_that_crosses_keeps_the_reading(self, bible) -> None:
        """There a reading that did not move is a miss the runner repairs."""
        assert self._update(bible, planned_before="E").protagonist_tier == "E"
