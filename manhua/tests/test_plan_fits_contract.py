"""A plan the bundle contract cannot hold is refused before anything is spent.

`--wpm 250`, forty-five chapters a part, a story of more than ninety-six
chapters, chapters asked for more scenes than one may hold: each passed
`estimate` and both dry runs, bought a part's prose (or the blueprint and
the outline), and then died — building the first bundle, a traceback, where a
resume at the same settings died again. One validator now answers for every
command (`duration.check_plan`), with its bounds read from the models, and
with room left for everything the pipeline itself allows: an outline anywhere
in its chapter tolerance, split however its arcs fall, and drafts as long as
`scene_ceiling` lets them run. The guarantee is tested directly: the worst
output an accepted plan can produce builds a contract `Script`.

All offline.
"""

from __future__ import annotations

import json
import math

import pytest
from tests.test_bible import bible_payload
from tests.test_resume_scope import inject
from tests.test_runner import (
    NO_WAIT,
    ScriptedProvider,
    chapter_plans,
    full_provider,
    outline_payload,
    prose,
)
from typer.testing import CliRunner

from mnp_core.infra.errors import ConfigError, StoryGenerationError
from mnp_core.models.script import Chapter, Plan, Scene, Script
from mnp_story import duration as d
from mnp_story.bundle import build_script
from mnp_story.chapters import generate_chapter
from mnp_story.cli import app
from mnp_story.duration import (
    MAX_SCENE_NUMBER,
    MAX_STORY_CHAPTERS,
    PART_CHAPTERS,
    PART_SCENES,
    check_plan,
    most_part_chapters,
    most_story_chapters,
    parse_duration,
    plan_duration,
    plan_problems,
    scene_ceiling,
)
from mnp_story.models import Outline, StoryBible
from mnp_story.outline import validate_outline
from mnp_story.runner import _clamp_arcs

cli = CliRunner()
PREMISE = "a cartographer who maps the rooms a flooded palace grows each night"


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def plan(duration="3h", wpm=150, chapter="12m", parts=1):
    return plan_duration(
        parse_duration(duration),
        words_per_minute=wpm,
        chapter_target_s=parse_duration(chapter),
        parts=parts,
    )


#: Each refused for a reason a finding reproduced, with a word its message
#: must carry so an operator knows which flag to change.
REFUSED = [
    (("--wpm", "250"), "words_per_minute"),
    (("--wpm", "90"), "words_per_minute"),
    (("--duration", "6h", "--chapter-length", "8m"), "holds at most 40"),
    (("--duration", "6h", "--chapter-length", "10m"), "holds at most 40"),
    (("--duration", "6h", "--wpm", "200"), "a part holds at most 2000"),
    (("--duration", "3h", "--parts", "7"), "at most 96"),
    (("--duration", "4h", "--parts", "5"), "at most 96"),
    (("--chapter-length", "33m"), "asked for at most 72"),
]


class TestTheBoundsAreTheContracts:
    def test_they_are_read_from_the_models(self) -> None:
        def bound(model, name, kind):
            return next(
                getattr(m, kind) for m in model.model_fields[name].metadata if hasattr(m, kind)
            )

        assert (
            bound(Plan, "words_per_minute", "ge"),
            bound(Plan, "words_per_minute", "le"),
        ) == d.WPM_RANGE
        assert PART_CHAPTERS[1] == min(
            bound(Plan, "chapter_count", "le"), bound(Script, "chapters", "max_length")
        )
        assert (
            bound(Plan, "total_scenes", "ge"),
            bound(Plan, "total_scenes", "le"),
        ) == PART_SCENES
        assert d.CHAPTER_SCENES[1] == bound(Chapter, "scenes", "max_length")
        assert bound(Outline, "arcs", "max_length") * d.MAX_ARC_CHAPTERS == MAX_STORY_CHAPTERS
        assert bound(Plan, "target_duration_s", "ge") == d.MIN_DURATION_S
        assert bound(Plan, "target_duration_s", "le") == d.MAX_DURATION_S

    def test_the_scene_id_space_is_the_id_patterns(self) -> None:
        from mnp_core.models.script import SCENE_ID_RE

        assert SCENE_ID_RE.fullmatch(f"{MAX_SCENE_NUMBER:04d}")
        assert not SCENE_ID_RE.fullmatch(f"{MAX_SCENE_NUMBER + 1:04d}")


class TestEveryCommandRefuses:
    """The one validator, before any call, in the JSON the web reads."""

    @pytest.mark.parametrize(("flags", "says"), REFUSED)
    def test_estimate(self, flags, says) -> None:
        result = cli.invoke(app, ["estimate", *flags, "--json"])
        assert result.exit_code == 2, result.output
        body = json.loads(result.stdout)
        assert body["error"] == "ConfigError"
        assert says in body["detail"]

    @pytest.mark.parametrize(("flags", "says"), REFUSED)
    def test_generate_dry_run(self, tmp_path, names, flags, says) -> None:
        result = cli.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                *flags,
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 2, result.output
        assert says in json.loads(result.stdout)["detail"]

    @pytest.mark.parametrize(("flags", "says"), REFUSED)
    def test_outline_dry_run(self, tmp_path, names, flags, says) -> None:
        result = cli.invoke(
            app,
            [
                "outline",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                *flags,
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 2, result.output
        assert says in json.loads(result.stdout)["detail"]

    def test_the_paid_run_buys_nothing(self, monkeypatch, tmp_path, names) -> None:
        """Refused before the first call, not after a part's prose."""
        provider = full_provider()
        inject(monkeypatch, provider)
        result = cli.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--wpm",
                "250",
                "--yes",
                "--log-json",
            ],
        )
        assert result.exit_code == 2
        assert provider.calls == []
        last = json.loads(result.stderr.strip().splitlines()[-1])
        assert last["event"] == "run.error"
        assert last["error"] == "ConfigError"

    def test_the_paid_outline_buys_nothing(self, monkeypatch, tmp_path, names) -> None:
        provider = full_provider()
        inject(monkeypatch, provider)
        result = cli.invoke(
            app,
            [
                "outline",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "out"),
                "--protected-names",
                names,
                "--duration",
                "3h",
                "--parts",
                "7",
            ],
        )
        assert result.exit_code == 2
        assert provider.calls == []

    @pytest.mark.parametrize(
        "flags",
        [
            (),
            ("--duration", "6h"),
            ("--duration", "3h", "--parts", "3"),
            ("--duration", "4h", "--parts", "2"),
            ("--duration", "10m"),
        ],
    )
    def test_the_documented_shapes_pass(self, flags) -> None:
        result = cli.invoke(app, ["estimate", *flags, "--json"])
        assert result.exit_code == 0, result.output


# Every shape a flag can ask for, near enough: the guarantee must hold for all
# of them that are accepted, not for the handful a person thought of.
SHAPES = [
    (dur, wpm, ch, parts)
    for dur in ("10m", "1h", "2h", "3h", "4h", "5h", "6h")
    for wpm in (100, 150, 175, 200)
    for ch in ("5m", "8m", "12m", "20m", "30m")
    for parts in (1, 2, 3, 6)
]


def _chapter(n: int, scenes: int, first: int) -> Chapter:
    return Chapter(
        chapter_id=f"ch_{n:02d}",
        title=f"Chapter {n}",
        scenes=[
            Scene(
                scene_id=f"{first + i:04d}",
                narration="The runner counted the cost of the crossing.",
                image_prompt="a lone figure at a sealing gate, rain, low angle",
            )
            for i in range(scenes)
        ],
    )


class TestAnAcceptedPlanAlwaysFits:
    """What the pipeline accepts from an accepted plan builds a bundle."""

    @pytest.mark.parametrize(("dur", "wpm", "ch", "parts"), SHAPES)
    def test_the_largest_part_it_can_produce_builds(self, dur, wpm, ch, parts) -> None:
        p = plan(dur, wpm, ch, parts)
        if plan_problems(p):
            return  # refused, free: nothing to fit
        ceiling = scene_ceiling(p)
        most = most_part_chapters(p)
        assert ceiling >= math.ceil(p.scenes_per_chapter * (1 + d.DRAFT_SCENE_OVERRUN))
        # The largest part, every draft at the most it may hold, numbered
        # from the last ids the story could reach.
        story = most_story_chapters(p)
        first = story * ceiling - most * ceiling + 1
        chapters = [_chapter(i + 1, ceiling, first + i * ceiling) for i in range(most)]
        bible = StoryBible.model_validate(bible_payload()).finalise()
        build_script(bible, p, chapters, bundle_id="worst")

    @pytest.mark.parametrize(("dur", "wpm", "ch", "parts"), SHAPES)
    def test_the_smallest_plan_fits_too(self, dur, wpm, ch, parts) -> None:
        p = plan(dur, wpm, ch, parts)
        if plan_problems(p):
            return
        assert p.total_scenes >= PART_SCENES[0]
        assert p.chapter_count >= PART_CHAPTERS[0]


class TestTheOutlineIsHeldToIt:
    """Where the split is known and a repair can still fix it."""

    def _outline(self, arc_chapters: list[int]) -> Outline:
        """Arcs of these sizes, each closing a question of its own."""
        ladder = [f"T{i}" for i in range(len(arc_chapters) + 1)]
        return Outline.model_validate(
            {
                "arcs": [
                    {
                        "title": f"Arc {i + 1}",
                        "goal": "g" * 5,
                        "antagonist": "a" * 5,
                        "escalation": "e" * 5,
                        "climax": "c" * 5,
                        "payoff": "p" * 5,
                        "tier_start": ladder[i],
                        "tier_end": ladder[i + 1],
                        "stakes_start": 1,
                        "stakes_end": 2,
                        "chapter_count": n,
                    }
                    for i, n in enumerate(arc_chapters)
                ],
                "thread_registry": [
                    {
                        "label": f"question {i}",
                        "question": f"What does arc {i} answer?",
                        "importance": "major",
                        "opened_in_arc": 1,
                        "must_close_by_arc": i,
                    }
                    for i in range(1, len(arc_chapters) + 1)
                ],
            }
        ).finalise()

    def _bible(self) -> StoryBible:
        return StoryBible.model_validate(bible_payload()).finalise()

    def test_a_part_the_split_overfills_is_a_problem_to_repair(self) -> None:
        p = plan("6h", 150, "12m", parts=2)  # 30 a part, 60 in all
        assert not plan_problems(p)
        # 72 chapters, within the tolerance of 60, cut on arc boundaries at
        # 42 / 30: a first part no bundle can hold.
        outline = self._outline([7, 7, 7, 7, 7, 7, 8, 8, 8, 6])
        split = [sum(a.chapter_count for a in arcs) for arcs in outline.assign_parts(2)]
        assert split == [42, 30]
        problems = validate_outline(outline, self._bible(), p)
        assert any("part 1 of 2 has 42 chapter(s)" in problem for problem in problems)

    def test_a_part_of_one_chapter_is_a_problem_to_repair(self) -> None:
        p = plan("20m", 150, "10m", parts=2)
        outline = self._outline([3, 1])
        assert [sum(a.chapter_count for a in b) for b in outline.assign_parts(2)] == [3, 1]
        problems = validate_outline(outline, self._bible(), p)
        assert any("part 2 of 2 has 1 chapter" in problem for problem in problems)

    def test_an_outline_that_fits_raises_nothing_new(self) -> None:
        from tests.test_parts import spread_deadlines

        p = plan("20m", 150, "10m", parts=2)
        outline = Outline.model_validate(
            spread_deadlines(outline_payload(arcs=2, chapters_per_arc=2), 2)
        ).finalise()
        assert validate_outline(outline, self._bible(), p) == []


class TestTheArcRangeFitsTheOutline:
    def test_it_never_asks_for_more_arcs_than_an_outline_holds(self) -> None:
        assert _clamp_arcs((5, 20), 30) == (5, d.MAX_ARCS)

    def test_the_run_refuses_a_kept_outline_that_does_not_fit(self) -> None:
        """A checkpoint's outline from an earlier build is held to what it
        holds before any chapter is planned."""
        with pytest.raises(ConfigError, match="part 1 of 2 has 1 chapter"):
            check_plan(plan("20m", 150, "10m", parts=2), part_chapters=[1, 3])


class TestADraftIsHeldToTheCeiling:
    def _provider(self, *drafts):
        return ScriptedProvider(prose=list(drafts))

    def _write(self, provider, max_scenes):
        bible = StoryBible.model_validate(bible_payload()).finalise()
        outline = Outline.model_validate(outline_payload()).finalise()
        from mnp_story.models import ChapterOutline

        plan_ = ChapterOutline.model_validate(chapter_plans()).finalise(
            arc_id="arc_1", first_index=1
        )
        return generate_chapter(
            bible,
            outline.arcs[0],
            plan_.chapters[0],
            provider=provider,
            model="m",
            scenes_target=5,
            words_target=100,
            retry=NO_WAIT,
            max_scenes=max_scenes,
        )

    def test_one_over_it_is_repaired(self) -> None:
        provider = self._provider(prose(8), prose(6))
        result = self._write(provider, 6)
        assert len(result.chapter.scenes) == 6
        assert provider.count("prose") == 2
        assert "at most 6" in provider.users("prose")[1]

    def test_twice_over_it_fails_the_chapter_not_the_bundle(self) -> None:
        with pytest.raises(StoryGenerationError, match="at most 6"):
            self._write(self._provider(prose(8), prose(9)), 6)

    def test_it_is_said_when_close_to_the_target(self) -> None:
        provider = self._provider(prose(5))
        self._write(provider, 6)
        assert "never more than 6" in provider.users("prose")[0]

    def test_it_is_not_said_when_far_above_it(self) -> None:
        provider = self._provider(prose(5))
        self._write(provider, 96)
        assert "never more than" not in provider.users("prose")[0]

    @pytest.mark.parametrize("workers", [1, 2])
    def test_both_write_paths_pass_it(self, workers, monkeypatch) -> None:
        from tests.test_runner import runner as make_runner

        from mnp_story import chapters as chapters_module

        seen: list[int | None] = []
        real = chapters_module.generate_chapter

        def spy(*args, **kwargs):
            seen.append(kwargs.get("max_scenes"))
            return real(*args, **kwargs)

        monkeypatch.setattr("mnp_story.runner.generate_chapter", spy)
        provider = full_provider(
            outline=[outline_payload(arcs=2)], chapter_outline=[chapter_plans()]
        )
        r = make_runner(provider, arcs=2, chapter_workers=workers)
        r.run("a low-rank hunter gains a multiplier")
        assert seen and all(s == r.scene_ceiling for s in seen)
        assert r.scene_ceiling == scene_ceiling(r.plan, [2])
