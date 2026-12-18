"""A checkpoint's outline is refused on resume only for what cannot fit (regressions-6).

The sweep's plan check requires every plan to leave a draft 10% over its
scene target under the ceiling. Right for a new plan; applied to an outline
already bought it stranded one: six hours at 200 wpm with 12-minute chapters
is 30 chapters of 63 scenes — 1,890 of the 2,000 a part holds, a draft
ceiling of 66 — which an earlier build accepted and started buying, and which
`generate --resume` then refused with no flag to override it and advice
("move chapters out of the longest part") a single-part story cannot take.
"""

from __future__ import annotations

import json

import pytest
from tests.test_resume_scope import PREMISE, inject
from tests.test_runner import full_provider, outline_payload
from typer.testing import CliRunner

from mnp_core.infra.errors import ConfigError
from mnp_story.cli import app
from mnp_story.config import parse_arc_range
from mnp_story.duration import check_plan, plan_duration, plan_problems, scene_ceiling
from mnp_story.models import Outline
from mnp_story.runner import DEFAULT_MODELS, _clamp_arcs
from mnp_story.state import StoryState, fingerprint

runner = CliRunner()


def six_hours_at_200():
    return plan_duration(21600, chapter_target_s=720, words_per_minute=200)


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


class TestTheRule:
    def test_a_new_plan_keeps_its_headroom(self) -> None:
        plan = six_hours_at_200()
        assert (plan.chapter_count, plan.scenes_per_chapter) == (30, 63)
        assert any("10% more" in p for p in plan_problems(plan, [30]))

    def test_a_held_outline_that_fits_its_target_is_accepted(self) -> None:
        plan = six_hours_at_200()
        assert scene_ceiling(plan, [30]) >= plan.scenes_per_chapter
        assert plan_problems(plan, [30], held=True) == []
        check_plan(plan, [30], held=True)

    def test_one_that_cannot_fit_is_still_refused_in_words_it_can_act_on(self) -> None:
        plan = six_hours_at_200()
        with pytest.raises(ConfigError) as refused:
            check_plan(plan, [40], held=True)  # 40 x 63 = 2,520 scenes
        message = str(refused.value)
        assert "2520 scenes" in message
        assert "move chapters" not in message, "one part: nothing to move"

    def test_several_parts_are_told_to_move_chapters(self) -> None:
        plan = plan_duration(21600, chapter_target_s=720, words_per_minute=200, parts=2)
        with pytest.raises(ConfigError, match="move chapters out of the longest part"):
            check_plan(plan, [40, 20], held=True)


def test_the_resume_preflight_accepts_it(tmp_path, names, monkeypatch) -> None:
    """The reproduction: the checkpoint an earlier build left, resumed."""
    plan = six_hours_at_200()
    arcs = _clamp_arcs(parse_arc_range("5-8"), plan.story_chapter_count, floor=plan.parts)
    outline = Outline.model_validate(outline_payload(arcs=5, chapters_per_arc=6)).finalise()
    assert outline.total_chapters == 30
    state = StoryState(fingerprint=fingerprint(PREMISE, plan, None, arcs), premise=PREMISE)
    state.outline = outline
    state.record_models(DEFAULT_MODELS)
    out = tmp_path / "story"
    state.save(out / ".work" / "story_state.json")

    provider = full_provider()
    inject(monkeypatch, provider)
    result = runner.invoke(
        app,
        [
            "generate",
            "-p",
            PREMISE,
            "-o",
            str(out),
            "--protected-names",
            names,
            "--duration",
            "6h",
            "--wpm",
            "200",
            "--resume",
            "--dry-run",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["resume"] is True
    assert provider.calls == []
