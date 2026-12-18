"""Quality gates. PRD section 6.8.

Each test plants exactly one defect in an otherwise-valid script, so a failure
names the thing that broke. The false-negative direction matters as much as the
true-positive: a gate that fires on a clean story gets switched off.
"""

from __future__ import annotations

import inspect
import math
import statistics

import pytest
from tests.conftest import BASE_NARRATION, make_script

from mnp_story.gates import (
    GateConfig,
    Severity,
    gate_banned_phrases,
    gate_cast_discipline,
    gate_cliffhangers,
    gate_duration,
    gate_escalation,
    gate_name_collision,
    gate_pacing_variance,
    gate_repetition,
    gate_sentence_openers,
    gate_thread_closure,
    normalise_name,
    run_gates,
)

LADDER = ["F", "E", "D", "C", "B", "A", "S", "National", "Sovereign"]


@pytest.fixture
def cfg() -> GateConfig:
    return GateConfig(
        banned_phrases=("little did he know", "the air grew heavy"),
        protected_names=("Some Published Series", "Kael Ashborne"),
    )


#: Sentence frames with distinct openers, so no single first word dominates.
_FRAMES = (
    "Rain hammered the {place} while {who} counted {num} slow breaths.",
    "Nothing moved inside the {place}; {who} had already stopped pretending.",
    "Beneath the {place}, {who} found what the {num} surveys had missed.",
    "They said the {place} was empty, and {who} believed it for {num} minutes.",
    "Steel cooled against the {place} as {who} weighed the {num} exits.",
    "Somewhere past the {place}, {who} heard it answer for the {num} time.",
    "Cold light spilled over the {place} and left {who} nowhere to stand.",
    "Before the {place} sealed, {who} had counted {num} ways this ended.",
)
_PLACES = (
    "spillway",
    "archive",
    "bridgehead",
    "quarry",
    "stairwell",
    "reservoir",
    "foundry",
    "colonnade",
    "causeway",
    "vault",
    "terrace",
    "hollow",
)
_WHO = (
    "the courier",
    "a warden",
    "the surveyor",
    "two scouts",
    "the quartermaster",
    "a stranger",
    "the archivist",
    "three runners",
    "the pilot",
    "a deserter",
    "the sentry",
    "an apprentice",
)
_NUMS = (
    "four",
    "nine",
    "twelve",
    "twenty",
    "six",
    "thirty",
    "eight",
    "fifteen",
    "seven",
    "eleven",
    "five",
    "nineteen",
)
#: Tail clauses of differing length, so scene word counts spread rather than
#: clustering — the pacing gate needs a coefficient of variation above 0.18.
#: Every run of fixed tokens is kept under five words so that no 5-gram can
#: recur no matter which slots happen to collide.
_TAILS = (
    "",
    " It ended {adv}.",
    " The {noun} came late by {num}, and the {place} kept its count.",
    " Afterwards the {noun} argued, {who} refused, and the {place} stayed {adv} until dawn.",
)
_NOUNS = (
    "signal",
    "tally",
    "verdict",
    "rumour",
    "ledger",
    "warning",
    "bargain",
    "silence",
    "order",
    "debt",
    "rule",
    "alarm",
)
_ADVS = (
    "badly",
    "quietly",
    "early",
    "twice",
    "openly",
    "poorly",
    "late",
    "cleanly",
    "loudly",
    "slowly",
    "sharply",
    "briefly",
)


def _varied(n: int, *, offset: int = 0) -> list[str]:
    """Narrations varied enough to clear repetition, opener, and pacing gates.

    Frame, place, subject, number, noun, and adverb all rotate on co-prime
    multiples, so repeated frames never repeat their fillers and no fixed run
    of tokens reaches the 5-gram window.
    """
    out: list[str] = []
    for k in range(n):
        i = k + offset
        slots = {
            "place": _PLACES[(i * 5) % len(_PLACES)],
            "who": _WHO[(i * 7) % len(_WHO)],
            "num": _NUMS[(i * 11) % len(_NUMS)],
            "noun": _NOUNS[(i * 13) % len(_NOUNS)],
            "adv": _ADVS[(i * 17) % len(_ADVS)],
        }
        sentence = _FRAMES[i % len(_FRAMES)].format(**slots)
        tail = _TAILS[(i * 3) % len(_TAILS)].format(**slots)
        out.append(sentence + tail)
    return out


def _clean_script(chapters: int = 4, per_chapter: int = 6):
    """A script with no planted defects, for false-positive checks."""
    return make_script(
        chapter_overrides={
            i: {"narrations": _varied(per_chapter, offset=(i - 1) * per_chapter)}
            for i in range(1, chapters + 1)
        }
    )


def _script_with(defect: str, *, chapter: int = 1, per_chapter: int = 6):
    """A clean script with one planted line, so a failure names the defect."""
    overrides = {
        i: {"narrations": _varied(per_chapter, offset=(i - 1) * per_chapter)}
        for i in range(1, 5)
    }
    overrides[chapter]["narrations"][0] = defect
    return make_script(chapter_overrides=overrides)


class TestRepetition:
    def test_clean_script_passes(self, cfg: GateConfig) -> None:
        assert gate_repetition(_clean_script(), cfg).passed

    def test_ratio_is_skipped_on_a_small_sample(self, cfg: GateConfig) -> None:
        """The ratio needs corpus scale; the absolute count rule does not."""
        result = gate_repetition(_clean_script(), cfg)
        assert result.stats["ratio_applied"] is False
        assert result.stats["total_ngrams"] < cfg.min_ngrams_for_ratio

    def test_ratio_applies_once_the_corpus_is_large_enough(self) -> None:
        cfg = GateConfig(min_ngrams_for_ratio=10, max_repetition_ratio=0.0001)
        result = gate_repetition(make_script(), cfg)
        assert result.stats["ratio_applied"] is True
        assert not result.passed

    def test_overused_ngram_is_caught(self, cfg: GateConfig) -> None:
        """The fixture repeats one narration verbatim across 24 scenes."""
        result = gate_repetition(make_script(), cfg)
        assert not result.passed
        assert result.severity is Severity.SOFT
        assert result.stats["over_threshold"] > 0

    def test_offending_phrases_are_exposed_for_the_ban_list(self, cfg: GateConfig) -> None:
        result = gate_repetition(make_script(), cfg)
        assert result.stats["_phrases"], "regeneration needs phrases to ban"

    def test_offending_chapters_are_named(self, cfg: GateConfig) -> None:
        result = gate_repetition(make_script(), cfg)
        assert result.offending_chapters

    def test_only_as_many_chapters_as_it_takes_are_targeted(self, cfg) -> None:
        """A measured part had one 5-gram at 4 against a limit of 3, over
        three chapters, and all three were queued for a whole-chapter rewrite
        at $1.37 each. Removing it from the chapter that holds two is enough."""
        line = "the guild head of the harbour stood at the rail and waited"
        overrides = {i: {"narrations": _varied(6, offset=(i - 1) * 6)} for i in range(1, 5)}
        overrides[1]["narrations"][0] = line
        overrides[1]["narrations"][3] = line
        overrides[2]["narrations"][1] = line
        overrides[3]["narrations"][2] = line
        result = gate_repetition(make_script(chapter_overrides=overrides), cfg)
        assert not result.passed
        assert result.offending_chapters == ["ch_01"]
        assert "2 of them here" in str(result.findings[0])

    def test_a_phrase_far_over_its_limit_targets_the_worst_chapters_first(self, cfg) -> None:
        line = "the guild head of the harbour stood at the rail and waited"
        overrides = {i: {"narrations": _varied(6, offset=(i - 1) * 6)} for i in range(1, 5)}
        overrides[1]["narrations"][0] = line
        for k in range(3):
            overrides[3]["narrations"][k] = line
            overrides[4]["narrations"][k] = line
        result = gate_repetition(make_script(chapter_overrides=overrides), cfg)
        # Seven against three: ch_03 and ch_04 hold three each, and removing
        # one of them leaves four, so both are needed; ch_01 is not.
        assert result.offending_chapters == ["ch_03", "ch_04"]


class TestBannedPhrases:
    def test_clean_script_passes(self, cfg: GateConfig) -> None:
        assert gate_banned_phrases(make_script(), cfg).passed

    def test_planted_phrase_is_caught(self, cfg: GateConfig) -> None:
        script = _script_with("Little did he know, the gate had already closed.", chapter=2)
        result = gate_banned_phrases(script, cfg)
        assert not result.passed
        assert result.findings[0].chapter_id == "ch_02"

    def test_matching_ignores_case_and_punctuation(self, cfg: GateConfig) -> None:
        script = _script_with("THE AIR GREW HEAVY -- and then it broke.")
        assert not gate_banned_phrases(script, cfg).passed


class TestNameCollision:
    def test_clean_script_passes(self, cfg: GateConfig) -> None:
        assert gate_name_collision(make_script(), cfg).passed

    def test_protected_name_in_narration_is_caught(self, cfg: GateConfig) -> None:
        script = _script_with("Kael Ashborne stepped through the gate alone.")
        assert not gate_name_collision(script, cfg).passed

    def test_generic_token_inside_a_protected_phrase_does_not_match(
        self, cfg: GateConfig
    ) -> None:
        """'Series' alone must not fire just because a protected title contains it.

        A gate that flags ordinary genre vocabulary gets turned off, which is
        worse than no gate (PRD 6.2.1).
        """
        script = _script_with("A series of gates opened across the city.")
        assert gate_name_collision(script, cfg).passed

    def test_empty_list_short_circuits(self) -> None:
        result = gate_name_collision(make_script(), GateConfig())
        assert result.passed and result.stats["checked"] == 0


class TestNormaliseName:
    @pytest.mark.parametrize(
        ("a", "b"),
        [
            ("Kael Ashborne", "kael  ashborne"),
            ("Tae-mun Ashborne", "Taemun Ashborne"),  # hyphens dropped, PRD 6.2.1
            ("Kaél Ashborne", "Kael Ashborne"),
            ("Kael's Blade", "Kaels Blade"),
            (f"Kael{chr(0x2019)}s Blade", "Kaels Blade"),  # typographic apostrophe
        ],
    )
    def test_variants_fold_together(self, a: str, b: str) -> None:
        assert normalise_name(a) == normalise_name(b)

    def test_distinct_names_stay_distinct(self) -> None:
        assert normalise_name("Kael") != normalise_name("Kiyan")


class TestSentenceOpeners:
    def test_uniform_openers_are_caught(self) -> None:
        cfg = GateConfig(min_sentences_for_opener_gate=10)
        script = make_script(
            chapter_overrides={
                i: {"narrations": ["The figure moved. The gate held. The light died."] * 6}
                for i in range(1, 5)
            }
        )
        result = gate_sentence_openers(script, cfg)
        assert not result.passed
        assert result.stats["worst_share"] > 0.9
        assert result.stats["regenerate"] is True

    def test_varied_prose_scores_far_below_uniform_prose(self) -> None:
        """The gate must discriminate, which is what it is for.

        The threshold is asserted loosely here on purpose: the fixture draws
        from eight sentence frames, so across 42 sentences it cannot spread
        openers below the 6% a real script of thousands of sentences would.
        What matters is the gap between varied and uniform.
        """
        cfg = GateConfig(min_sentences_for_opener_gate=10, max_sentence_opener_share=0.25)
        uniform = make_script(
            chapter_overrides={
                i: {"narrations": ["The figure moved. The gate held. The light died."] * 6}
                for i in range(1, 5)
            }
        )
        varied_result = gate_sentence_openers(_clean_script(), cfg)
        uniform_result = gate_sentence_openers(uniform, cfg)

        assert varied_result.passed
        assert not uniform_result.passed
        assert varied_result.stats["worst_share"] < uniform_result.stats["worst_share"] / 3

    def test_small_samples_are_skipped_rather_than_guessed(self, cfg: GateConfig) -> None:
        """On 42 sentences a 6% threshold means 'at most 2.5 may start alike'.

        Any honest prose violates that, so firing here would be noise. A real
        script has thousands of sentences.
        """
        result = gate_sentence_openers(_clean_script(), cfg)
        assert result.passed
        assert result.stats["skipped"] == "sample too small"


class TestPacingVariance:
    def test_uniform_scene_lengths_are_caught(self, cfg: GateConfig) -> None:
        """Every scene identical in length reads as metronomic."""
        result = gate_pacing_variance(make_script(), cfg)
        assert not result.passed
        assert result.stats["cv"] == pytest.approx(0.0)

    def test_varied_lengths_pass(self, cfg: GateConfig) -> None:
        assert gate_pacing_variance(_clean_script(), cfg).passed


class TestPacingFloorIsDerived:
    """The floor was a constant, and it contradicted the band it judged.

    A uniform spread over 30-45 words gives a coefficient of variation of
    0.116, so a threshold of 0.18 could not be met by any distribution over
    that band except a near-perfect two-point split at the extremes — itself a
    metronome. Every run failed this gate for a defect the prose did not have,
    and no prompt could have fixed it. Deriving the floor from the band is
    what stops the two from ever disagreeing again.
    """

    @staticmethod
    def _uniform_cv(lo: int, hi: int) -> float:
        return (hi - lo) / math.sqrt(12) / ((lo + hi) / 2)

    @pytest.mark.parametrize("band", [(25, 50), (30, 45), (20, 60), (10, 90)])
    def test_the_floor_is_reachable_within_its_own_band(self, band) -> None:
        cfg = GateConfig(words_per_scene=band)
        assert cfg.pacing_floor < self._uniform_cv(*band), (
            "a uniform spread over the band must clear the floor, or the gate "
            "is asking for something the band forbids"
        )

    def test_a_wider_band_demands_more_spread(self) -> None:
        narrow = GateConfig(words_per_scene=(30, 45)).pacing_floor
        wide = GateConfig(words_per_scene=(20, 60)).pacing_floor
        assert wide > narrow

    def test_an_explicit_floor_wins(self) -> None:
        """Pinning it is how an operator overrides the derivation."""
        assert GateConfig(min_scene_length_cv=0.42).pacing_floor == 0.42

    def test_a_uniform_spread_over_the_band_passes(self) -> None:
        cfg = GateConfig()
        lo, hi = cfg.words_per_scene
        lengths = [lo + (hi - lo) * i / 39 for i in range(40)]
        cv = statistics.pstdev(lengths) / statistics.fmean(lengths)
        assert cv >= cfg.pacing_floor

    def test_the_default_band_keeps_the_planner_mean(self) -> None:
        """Widening for variance must not change scene counts or cost.

        Every count in `plan_duration` derives from the midpoint of the band,
        so the two defaults have to share one.
        """
        from mnp_story.duration import plan_duration

        gate_band = GateConfig().words_per_scene
        assert (
            sum(gate_band) / 2
            == sum(inspect.signature(plan_duration).parameters["words_per_scene"].default) / 2
        )

    def test_the_finding_names_the_band_it_judged(self) -> None:
        """A bare CV says nothing about what would have satisfied it."""
        result = gate_pacing_variance(make_script(), GateConfig())
        assert "25-50 band" in result.findings[0].message


class TestUnregisteredThreads:
    """Only questions the outline promised can fail the story.

    A two-part run failed both parts for threads the extraction pass invented
    and left open — `what_cost_to_save`, `ysolde_s_confrontation_with_kesh`.
    Neither was ever owed to a viewer. Every registered thread in that same
    run closed on time.
    """

    def _check(self, **thread):
        from mnp_story.gates import gate_thread_closure

        base = {"thread_id": "t", "status": "open"}
        return gate_thread_closure(make_script(), GateConfig(), threads=[{**base, **thread}])

    def test_an_open_promised_thread_fails(self) -> None:
        assert not self._check(registered=True).passed

    def test_an_open_invented_thread_does_not(self) -> None:
        outcome = self._check(registered=False)
        assert outcome.passed
        assert outcome.stats["unregistered_left_open"] == 1

    def test_an_unmarked_thread_is_treated_as_promised(self) -> None:
        """Absent evidence, assume the story owes it — the safe direction."""
        assert not self._check().passed


class TestCliffhangers:
    def test_missing_cliffhanger_is_caught(self, cfg: GateConfig) -> None:
        script = make_script(chapter_overrides={2: {"cliffhanger": None}})
        result = gate_cliffhangers(script, cfg)
        assert not result.passed
        assert result.findings[0].chapter_id == "ch_02"

    def test_final_chapter_needs_none(self, cfg: GateConfig) -> None:
        script = make_script(chapter_overrides={4: {"cliffhanger": None}})
        assert gate_cliffhangers(script, cfg).passed

    def test_it_does_not_drive_a_prose_rewrite(self, cfg: GateConfig) -> None:
        """`Chapter.cliffhanger` is copied from the plan, not written by prose.

        Two measured runs each spent three chapter regenerations, $1.62, on a
        field a chapter regeneration cannot set. It is validated in pass 1c
        now, where a repair costs $0.06.
        """
        from mnp_story.gates import GateReport

        result = gate_cliffhangers(
            make_script(chapter_overrides={2: {"cliffhanger": None}}), cfg
        )
        assert not result.passed
        assert result.offending_chapters == ["ch_02"], "it still names the chapter"
        assert GateReport(results=[result]).chapters_to_regenerate() == []

    def test_blank_string_counts_as_missing(self, cfg: GateConfig) -> None:
        script = make_script(chapter_overrides={1: {"cliffhanger": "   "}})
        assert not gate_cliffhangers(script, cfg).passed


class TestCastDiscipline:
    def test_within_caps_passes(self, cfg: GateConfig) -> None:
        assert gate_cast_discipline(make_script(), cfg).passed

    def test_exceeding_the_principal_cap_is_caught(self) -> None:
        from tests.conftest import APPEARANCE

        from mnp_core.models.script import Character

        cast = [
            Character(
                character_id=f"char_{i}",
                name=f"Name {i}",
                tier="principal",
                appearance=APPEARANCE,
                identity_cue=f"Name {i}, a fighter in worn gear",
            )
            for i in range(7)
        ]
        cast[0] = cast[0].model_copy(update={"character_id": "noh_kiyan"})
        result = gate_cast_discipline(make_script(characters=cast), GateConfig(max_principal=5))
        assert not result.passed


class TestEscalation:
    """STRUCTURAL. These failures abort the run even after the regen budget."""

    def _tiers(self, *tiers: str) -> dict[str, str]:
        return {f"ch_{i:02d}": t for i, t in enumerate(tiers, start=1)}

    def test_monotonic_rise_passes(self, cfg: GateConfig) -> None:
        result = gate_escalation(
            make_script(),
            cfg,
            tier_ladder=LADDER,
            chapter_tiers=self._tiers("E", "D", "C", "B"),
        )
        assert result.passed
        assert result.severity is Severity.STRUCTURAL

    def test_flat_series_passes_without_arc_data(self, cfg: GateConfig) -> None:
        assert gate_escalation(
            make_script(),
            cfg,
            tier_ladder=LADDER,
            chapter_tiers=self._tiers("E", "E", "E", "E"),
        ).passed

    def test_regression_is_caught(self, cfg: GateConfig) -> None:
        result = gate_escalation(
            make_script(),
            cfg,
            tier_ladder=LADDER,
            chapter_tiers=self._tiers("E", "D", "E", "B"),
        )
        assert not result.passed
        assert "regresses" in str(result.findings[0])

    def test_flat_arc_is_caught(self, cfg: GateConfig) -> None:
        result = gate_escalation(
            make_script(),
            cfg,
            tier_ladder=LADDER,
            chapter_tiers=self._tiers("E", "E", "C", "B"),
            arc_of_chapter={
                "ch_01": "arc_1",
                "ch_02": "arc_1",
                "ch_03": "arc_2",
                "ch_04": "arc_2",
            },
        )
        assert not result.passed
        assert "arc_1" in str(result.findings[0])

    def test_wrong_ending_tier_is_caught(self, cfg: GateConfig) -> None:
        result = gate_escalation(
            make_script(),
            cfg,
            tier_ladder=LADDER,
            chapter_tiers=self._tiers("E", "D", "C", "B"),
            expected_end_tier="Sovereign",
        )
        assert not result.passed
        assert "Sovereign" in str(result.findings[-1])
        assert "outline" in str(result.findings[-1])
        assert "bible" not in str(result.findings[-1]), "the bible scripts no ending"

    def test_a_one_chapter_arc_that_never_climbs_is_caught(self, cfg: GateConfig) -> None:
        """Measured against its own first chapter, a lone chapter always
        passed: a run's final arc planned a crossing, recorded none, and
        the gate said nothing."""
        arcs = {"ch_01": "arc_1", "ch_02": "arc_2", "ch_03": "arc_3", "ch_04": "arc_3"}
        result = gate_escalation(
            make_script(),
            cfg,
            tier_ladder=LADDER,
            chapter_tiers=self._tiers("E", "E", "D", "C"),
            arc_of_chapter=arcs,
        )
        assert not result.passed
        assert "arc_2" in str(result.findings[0])

    def test_a_one_chapter_opening_arc_is_measured_from_its_start_tier(
        self, cfg: GateConfig
    ) -> None:
        """No chapter precedes it, so it used to be skipped outright."""
        arcs = {"ch_01": "arc_1", "ch_02": "arc_2", "ch_03": "arc_2", "ch_04": "arc_3"}
        kw = dict(
            tier_ladder=LADDER,
            chapter_tiers=self._tiers("E", "D", "C", "B"),
            arc_of_chapter=arcs,
        )
        flat = gate_escalation(make_script(), cfg, opening_tier="E", **kw)
        assert not flat.passed
        assert "arc arc_1 ends at the tier it opened on" in str(flat.findings[0])
        assert gate_escalation(make_script(), cfg, opening_tier="F", **kw).passed

    def test_an_unmeasured_opening_arc_is_reported_not_passed(self, cfg: GateConfig) -> None:
        """With no start tier to measure from, the skip is visible in the stats."""
        arcs = {"ch_01": "arc_1", "ch_02": "arc_2", "ch_03": "arc_2", "ch_04": "arc_3"}
        result = gate_escalation(
            make_script(),
            cfg,
            tier_ladder=LADDER,
            chapter_tiers=self._tiers("E", "D", "C", "B"),
            arc_of_chapter=arcs,
        )
        assert result.stats["unmeasured_arcs"] == ["arc_1"]

    def test_a_climb_in_an_arcs_first_chapter_counts(self, cfg: GateConfig) -> None:
        arcs = {"ch_01": "arc_1", "ch_02": "arc_2", "ch_03": "arc_2", "ch_04": "arc_3"}
        result = gate_escalation(
            make_script(),
            cfg,
            tier_ladder=LADDER,
            chapter_tiers=self._tiers("E", "D", "D", "C"),
            arc_of_chapter=arcs,
        )
        assert result.passed, result.findings

    def test_a_later_part_is_measured_from_the_part_before(self, cfg: GateConfig) -> None:
        """A part's record holds the earlier parts' chapters, so its opening
        arc is measured from where the last part left off — found in numeric
        order, since `ch_100` sorts before `ch_99` as a string."""
        base = make_script(chapters=2, scenes_per_chapter=10)
        script = base.model_copy(
            update={
                "chapters": [
                    c.model_copy(update={"chapter_id": cid})
                    for c, cid in zip(base.chapters, ("ch_100", "ch_101"), strict=True)
                ]
            }
        )
        result = gate_escalation(
            script,
            cfg,
            tier_ladder=LADDER,
            chapter_tiers={"ch_99": "E", "ch_100": "D", "ch_101": "D"},
            arc_of_chapter={"ch_100": "arc_9", "ch_101": "arc_9"},
        )
        assert result.passed, result.findings

    def test_missing_ledger_tier_is_reported(self, cfg: GateConfig) -> None:
        result = gate_escalation(
            make_script(), cfg, tier_ladder=LADDER, chapter_tiers={"ch_01": "E"}
        )
        assert not result.passed

    def test_off_ladder_tier_is_reported(self, cfg: GateConfig) -> None:
        result = gate_escalation(
            make_script(),
            cfg,
            tier_ladder=LADDER,
            chapter_tiers=self._tiers("E", "Omega", "C", "B"),
        )
        assert not result.passed
        assert "not on the ladder" in str(result.findings[0])


class TestThreadClosure:
    """STRUCTURAL. Closure must be evidenced in the prose, not just planned."""

    def _thread(self, **kw) -> dict:
        base = {
            "thread_id": "what_is_the_system",
            "status": "closed",
            "resolved_in_chapter": "ch_04",
            "resolved_in_arc": "arc_2",
            "resolved_by_scene_id": "0019",
            "must_close_by_arc": "arc_2",
        }
        base.update(kw)
        return base

    def test_resolved_thread_passes(self, cfg: GateConfig) -> None:
        result = gate_thread_closure(
            make_script(), cfg, threads=[self._thread()], arc_order=["arc_1", "arc_2"]
        )
        assert result.passed

    def test_open_thread_is_caught(self, cfg: GateConfig) -> None:
        result = gate_thread_closure(make_script(), cfg, threads=[self._thread(status="open")])
        assert not result.passed
        assert "still" in str(result.findings[0])

    def test_closed_without_evidence_is_caught(self, cfg: GateConfig) -> None:
        """The model declaring closure is not the same as writing it."""
        result = gate_thread_closure(
            make_script(), cfg, threads=[self._thread(resolved_by_scene_id=None)]
        )
        assert not result.passed
        assert "no resolving scene" in str(result.findings[0])

    def test_evidence_must_point_at_a_real_scene(self, cfg: GateConfig) -> None:
        result = gate_thread_closure(
            make_script(), cfg, threads=[self._thread(resolved_by_scene_id="9999")]
        )
        assert not result.passed
        assert "not in the script" in str(result.findings[0])

    def test_late_resolution_is_caught(self, cfg: GateConfig) -> None:
        result = gate_thread_closure(
            make_script(),
            cfg,
            threads=[self._thread(resolved_in_arc="arc_3", must_close_by_arc="arc_1")],
            arc_order=["arc_1", "arc_2", "arc_3"],
        )
        assert not result.passed
        assert "was due by" in str(result.findings[0])


class TestGateReport:
    def test_structural_failure_yields_fail(self, cfg: GateConfig) -> None:
        report = run_gates(
            make_script(),
            cfg,
            tier_ladder=LADDER,
            chapter_tiers={f"ch_{i:02d}": t for i, t in enumerate("EDEB", start=1)},
        )
        assert report.verdict == "fail"
        assert report.structural_failures

    def test_soft_only_failure_yields_pass_with_warnings(self, cfg: GateConfig) -> None:
        report = run_gates(make_script(), cfg)
        assert report.verdict == "pass_with_warnings"
        assert not report.structural_failures
        assert report.soft_failures

    def test_clean_script_passes(self, cfg: GateConfig) -> None:
        report = run_gates(_clean_script(), cfg)
        assert report.verdict == "pass", [
            str(f) for r in report.soft_failures for f in r.findings
        ]

    def test_structural_gates_are_skipped_without_inputs(self, cfg: GateConfig) -> None:
        """Validating a hand-edited bundle has no ledger snapshots to hand."""
        names = {r.name for r in run_gates(make_script(), cfg).results}
        assert "escalation" not in names
        assert "thread_closure" not in names

    def test_regeneration_targets_are_collected(self, cfg: GateConfig) -> None:
        report = run_gates(make_script(), cfg)
        assert report.chapters_to_regenerate()

    def test_ban_list_is_collected(self, cfg: GateConfig) -> None:
        assert run_gates(make_script(), cfg).banned_additions()

    def test_soft_gates_run_in_fixed_order(self, cfg: GateConfig) -> None:
        """Deterministic order makes regeneration reproducible."""
        a = [r.name for r in run_gates(make_script(), cfg).results]
        b = [r.name for r in run_gates(make_script(), cfg).results]
        assert a == b
        assert a[0] == "name_collision"


def test_base_narration_is_inside_the_word_target() -> None:
    """Guards the fixture itself: a drifting fixture invalidates every test."""
    assert 30 <= len(BASE_NARRATION.split()) <= 45


class TestDuration:
    """The target is the request, never a number re-derived from the prose.

    The gate once read `plan.estimated_narration_s`, which the bundle writer
    and `validate` both recompute from the words on the page. Every report
    ever written said `delta: 0.0`, and a part that would have rendered at
    44 minutes of a requested hour passed without a regeneration.
    """

    @staticmethod
    def _asked_for(script, narration_s: float):
        """The same prose against a request for `narration_s` of narration."""
        plan = script.plan
        return script.model_copy(
            update={
                "plan": plan.model_copy(
                    update={"assembly_overhead_s": plan.target_duration_s - narration_s}
                )
            }
        )

    def test_prose_that_matches_the_request_passes(self, cfg) -> None:
        result = gate_duration(make_script(), cfg)
        assert result.passed
        assert result.stats["delta"] == pytest.approx(0.0, abs=1e-3)

    def test_prose_well_short_of_the_request_fails(self, cfg) -> None:
        script = make_script()
        short = self._asked_for(script, script.plan.estimated_narration_s * 1.35)
        result = gate_duration(short, cfg)
        assert not result.passed
        assert "too short" in result.findings[0].message

    def test_it_ignores_the_estimate_derived_from_the_prose(self, cfg) -> None:
        """The regression itself: `estimated_narration_s` agrees with the
        prose by construction, so it cannot be what the prose is judged by."""
        script = make_script()
        short = self._asked_for(script, script.plan.estimated_narration_s * 1.35)
        assert short.plan.estimated_narration_s == pytest.approx(
            gate_duration(short, cfg).stats["actual_s"], abs=0.1
        )
        assert not gate_duration(short, cfg).passed

    def test_the_short_chapters_are_named_for_regeneration(self, cfg) -> None:
        script = make_script()
        short = self._asked_for(script, script.plan.estimated_narration_s * 1.35)
        named = [f.chapter_id for f in gate_duration(short, cfg).findings if f.chapter_id]
        assert named, "regeneration needs to know which chapters to lengthen"

    def test_within_tolerance_passes(self, cfg) -> None:
        script = make_script()
        close = self._asked_for(script, script.plan.estimated_narration_s * 1.03)
        assert gate_duration(close, cfg).passed

    def test_a_chapter_count_gap_alone_names_no_chapter(self) -> None:
        """Arc boundaries give a part more chapters than planned by design.
        Judged against the target over the actual count, every on-length
        chapter was queued for a rewrite that cannot change the count."""
        script = make_script()
        per_chapter = script.chapters[0].word_count
        # Four chapters on length where the plan sized the part for three.
        long = self._asked_for(script, script.plan.estimated_narration_s * 0.75)
        result = gate_duration(long, GateConfig(chapter_words_target=per_chapter))
        assert not result.passed, "the part still runs long, and says so"
        assert not [f for f in result.findings if f.chapter_id]
        assert "chapter count (4)" in result.findings[0].message

    def test_a_chapter_off_its_planned_length_is_still_named(self) -> None:
        script = make_script()
        per_chapter = script.chapters[0].word_count
        short = self._asked_for(script, script.plan.estimated_narration_s * 1.35)
        cfg = GateConfig(chapter_words_target=round(per_chapter * 1.35))
        named = [f.chapter_id for f in gate_duration(short, cfg).findings if f.chapter_id]
        assert named == [c.chapter_id for c in script.chapters]
