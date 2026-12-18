"""Duration planning. PRD section 3.4.

The assembly overhead is the part worth testing hard: getting its sign wrong
would put every rendered video several minutes off target while every internal
number looked correct.
"""

from __future__ import annotations

import pytest

from mnp_core.infra.errors import ConfigError
from mnp_story.duration import (
    assembly_overhead_s,
    format_duration,
    narration_seconds,
    parse_duration,
    plan_duration,
)


class TestParseDuration:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("3h", 10800),
            ("2h", 7200),
            ("210m", 12600),
            ("12600s", 12600),
            ("1h30m", 5400),
            ("1h 30m", 5400),
            ("90min", 5400),
            ("10800", 10800),
            ("  3h  ", 10800),
            ("3H", 10800),
        ],
    )
    def test_accepted_forms(self, text: str, expected: int) -> None:
        assert parse_duration(text) == expected

    @pytest.mark.parametrize("text", ["", "soon", "3 hours", "h", "--", "3x"])
    def test_rejected_forms(self, text: str) -> None:
        with pytest.raises(ConfigError):
            parse_duration(text)

    def test_numbers_pass_through(self) -> None:
        assert parse_duration(7200) == 7200


class TestFormatDuration:
    @pytest.mark.parametrize(
        ("seconds", "expected"),
        [(10692, "2h 58m 12s"), (731.4, "12m 11s"), (45, "45s"), (0, "0s")],
    )
    def test_rendering(self, seconds: float, expected: str) -> None:
        assert format_duration(seconds) == expected

    def test_negative_overhead_reads_naturally(self) -> None:
        assert format_duration(-230) == "-3m 50s"


class TestAssemblyOverhead:
    def test_padding_dominates_at_defaults(self) -> None:
        """A 3h video runs LONGER than its narration, not shorter.

        The sign is the thing to pin down. 0.47 s of padding per scene looks
        negligible until it is multiplied by 720 scenes, at which point it is
        5.6 minutes and outweighs the 4.7 minutes the crossfades give back.
        Getting this backwards is invisible in every intermediate number and
        shows up only as a finished file that misses its target by minutes.
        """
        overhead = assembly_overhead_s(
            chapter_count=15, scenes_per_chapter=48, total_scenes=720
        )
        assert overhead > 0
        assert 90 < overhead < 130

    @pytest.mark.parametrize(
        ("chapters", "scenes_per_chapter", "total", "expected"),
        [(10, 48, 480, 72.6), (15, 48, 720, 108.9), (20, 48, 960, 145.2)],
    )
    def test_matches_the_published_table(
        self, chapters: int, scenes_per_chapter: int, total: int, expected: float
    ) -> None:
        assert assembly_overhead_s(
            chapter_count=chapters,
            scenes_per_chapter=scenes_per_chapter,
            total_scenes=total,
        ) == pytest.approx(expected, abs=0.1)

    def test_components_compose(self) -> None:
        padding = 720 * (120 + 350) / 1000  # 338.4
        cards = 15 * 3.5  # 52.5
        fades = -(47 * 15 * 0.4)  # -282.0
        assert assembly_overhead_s(
            chapter_count=15, scenes_per_chapter=48, total_scenes=720
        ) == pytest.approx(padding + cards + fades)

    def test_disabling_both_leaves_only_padding(self) -> None:
        overhead = assembly_overhead_s(
            chapter_count=15,
            scenes_per_chapter=48,
            total_scenes=720,
            title_cards=False,
            crossfade=False,
        )
        assert overhead == pytest.approx(720 * 0.470)

    def test_single_scene_chapter_has_no_fades(self) -> None:
        overhead = assembly_overhead_s(
            chapter_count=2, scenes_per_chapter=1, total_scenes=2, title_cards=False
        )
        assert overhead == pytest.approx(2 * 0.470)


class TestPlanDuration:
    @pytest.mark.parametrize(("target", "chapters"), [(7200, 10), (10800, 15), (14400, 20)])
    def test_chapter_counts_match_the_prd_table(self, target: int, chapters: int) -> None:
        assert plan_duration(target).chapter_count == chapters

    def test_projection_lands_on_target(self) -> None:
        """The whole point of planning against the overhead."""
        for target in (7200, 10800, 14400):
            plan = plan_duration(target)
            assert plan.estimated_final_s == pytest.approx(target, abs=1.0)
            assert abs(plan.delta_from_target) < 0.001

    def test_narration_is_planned_short_of_the_target(self) -> None:
        """Positive overhead means the narration must undershoot the request."""
        plan = plan_duration(10800)
        assert plan.narration_s < plan.target_duration_s
        assert plan.assembly_overhead_s > 0

    def test_scene_count_is_in_the_expected_band(self) -> None:
        plan = plan_duration(10800)
        assert 40 <= plan.scenes_per_chapter <= 56
        assert 600 <= plan.total_scenes <= 840

    def test_chapter_word_budget_suits_one_llm_response(self) -> None:
        """Chapter size is the main lever on prose quality (PRD 3.4)."""
        plan = plan_duration(10800)
        assert 1500 <= plan.words_per_chapter <= 2200

    def test_explicit_overhead_is_honoured(self) -> None:
        plan = plan_duration(10800, overhead_s=109)
        assert plan.assembly_overhead_s == 109
        assert plan.narration_s == pytest.approx(10691)

    def test_zero_overhead_means_narration_equals_target(self) -> None:
        plan = plan_duration(10800, overhead_s=0)
        assert plan.narration_s == pytest.approx(10800)

    @pytest.mark.parametrize("target", [599, 21601, 0, -10])
    def test_out_of_range_targets_are_rejected(self, target: int) -> None:
        with pytest.raises(ConfigError):
            plan_duration(target)

    def test_inverted_words_per_scene_is_rejected(self) -> None:
        with pytest.raises(ConfigError, match="increasing pair"):
            plan_duration(10800, words_per_scene=(45, 30))

    def test_minimum_two_chapters(self) -> None:
        assert plan_duration(600, chapter_target_s=3600).chapter_count == 2


def test_narration_seconds() -> None:
    assert narration_seconds(150, 150) == pytest.approx(60.0)
    assert narration_seconds(27000, 150) == pytest.approx(10800.0)
