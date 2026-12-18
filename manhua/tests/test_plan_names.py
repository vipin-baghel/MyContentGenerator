"""A protected name in a chapter's title or cliffhanger is repaired at the plan.

Both are copied into the script from the chapter plan and no prose rewrite
touches them, so the script gate (PRD 6.8 gate 3) could report one but never
queue anything that changed it: the name went onto a title card with the run
reporting only a soft warning. The chapter-outline pass is where a repair is
one cheap call, and it uses the script gate's matcher and allowlist.
"""

from __future__ import annotations

import pytest
from tests.test_bible import StubProvider, bible_payload
from tests.test_chapters import NO_WAIT
from tests.test_runner import chapter_plans, full_provider, runner

from mnp_story.chapters import generate_chapter_outline
from mnp_story.gates import GateConfig
from mnp_story.models import Arc, StoryBible

NAMES = ("Emberfall Saga", "Kael Ashborne")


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


def plans(n: int = 2, *, title: str | None = None, cliffhanger: str | None = None):
    payload = {
        "chapters": [
            {
                "title": f"Chapter {i}",
                "summary": "Something changes and it costs him.",
                "beats": ["a", "b", "c"],
                "cliffhanger": "Someone says his name",
                "characters_present": ["Noh Kiyan"],
                "tier_at_chapter": "E",
            }
            for i in range(n)
        ]
    }
    if title is not None:
        payload["chapters"][0]["title"] = title
    if cliffhanger is not None:
        payload["chapters"][-1]["cliffhanger"] = cliffhanger
    return payload


def outline(provider, bible, arc, **kw):
    return generate_chapter_outline(
        bible,
        None,
        arc,
        provider=provider,
        model="m",
        first_chapter_index=1,
        words_per_chapter=1800,
        retry=NO_WAIT,
        **kw,
    )


class TestTheChapterOutline:
    def test_a_name_in_a_title_is_repaired(self, bible, arc) -> None:
        provider = StubProvider(plans(title="The Return of Emberfall Saga"), plans())

        result = outline(provider, bible, arc, protected_names=NAMES)

        assert len(provider.calls) == 2, "the plan was repaired, not accepted"
        assert "emberfall saga" in provider.calls[1]["user"]
        assert "title" in provider.calls[1]["user"]
        assert all("Emberfall" not in c.title for c in result.chapters)

    def test_a_name_in_a_cliffhanger_is_repaired_punctuation_and_all(self, bible, arc) -> None:
        provider = StubProvider(
            plans(cliffhanger="The door opens on Kael Ashborne's face."), plans()
        )

        outline(provider, bible, arc, protected_names=NAMES)

        assert len(provider.calls) == 2
        assert "kael ashborne" in provider.calls[1]["user"]
        assert "cliffhanger" in provider.calls[1]["user"]

    def test_an_allowlisted_name_is_accepted(self, bible, arc) -> None:
        provider = StubProvider(plans(title="The Return of Emberfall Saga"))

        outline(
            provider,
            bible,
            arc,
            protected_names=NAMES,
            allowed_names=("Emberfall Saga",),
        )

        assert len(provider.calls) == 1, "a confirmed false positive is not repaired"

    def test_with_no_list_nothing_is_checked(self, bible, arc) -> None:
        provider = StubProvider(plans(title="The Return of Emberfall Saga"))
        outline(provider, bible, arc)
        assert len(provider.calls) == 1


class TestTheRunHoldsPlansToTheGatesList:
    def test_the_runner_passes_its_gate_list_to_the_plans(self) -> None:
        bad = chapter_plans()
        bad["chapters"][0]["title"] = "The Return of Emberfall Saga"
        provider = full_provider(chapter_outline=[bad, chapter_plans()])

        result = runner(
            provider, gate_config=GateConfig(protected_names=("Emberfall Saga",))
        ).run("a low-rank hunter gains a multiplier")

        # Two arcs: the first planned twice (the repair), the second once.
        assert provider.count("chapter_outline") == 3
        assert all("Emberfall" not in c.title for c in result.chapters)

    def test_without_a_list_the_run_buys_no_repair(self) -> None:
        bad = chapter_plans()
        bad["chapters"][0]["title"] = "The Return of Emberfall Saga"
        provider = full_provider(chapter_outline=[bad])

        runner(provider).run("a low-rank hunter gains a multiplier")

        assert provider.count("chapter_outline") == 2
