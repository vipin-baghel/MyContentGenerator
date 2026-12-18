"""Cast discipline repairs itself. PRD 6.8 gate 10, 8.2.

The gate used to count tiers against the caps and warn, with nothing able to
fix it: no prose rewrite changes a tier. Now `generate` demotes the least-seen
members of a tier over its cap, by their scene appearances, before the bundle
is written — and says so, because the tier is a contract field production
reads: a principal gets a full reference-sheet set, a recurring character a
bust, a minor one none. `validate` still only reports.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from tests.test_bible import bible_payload
from tests.test_parallel import LockedProvider
from tests.test_runner import (
    AUDIT_CLEAN,
    AUDIT_OK,
    LEDGER_OK,
    NO_WAIT,
    PROTECTED,
    chapter_plans,
    full_provider,
    make_plan,
    outline_payload,
    runner,
)

from mnp_core.infra.costs import CostTracker
from mnp_core.models.script import Script
from mnp_story.bundle import write_story
from mnp_story.gates import GateConfig, describe_demotion, plan_demotions
from mnp_story.models import CastDemotion
from mnp_story.runner import RunBudget, StoryRunner
from mnp_story.state import StoryState
from mnp_story.validate import GateOverrides, validate_bundle

APPEARANCE_3 = (
    "Middle-aged man, broad and heavy, shaved head, a burn scar down the neck, grey "
    "eyes, charcoal guild coat with brass buttons and a ledger chained at the belt."
)


def three_principals() -> dict:
    """A protagonist and two antagonists: three principals by the blueprint."""
    payload = bible_payload()
    payload["characters"][1]["role"] = "antagonist"
    payload["characters"].append(
        {
            "name": "Varo Kest",
            "role": "antagonist",
            "appearance": APPEARANCE_3,
            "identity_cue": "Varo Kest, shaved-headed guildsman in a charcoal coat",
            "want": "To own every ledger in the city",
            "flaw": "Cannot imagine being out-bid",
        }
    )
    return payload


def prose_with(counts: dict[str, int], scenes: int = 10) -> dict:
    """A chapter whose scenes show each name in `counts` that many times."""
    shown = [name for name, n in counts.items() for _ in range(n)]
    return {
        "scenes": [
            {
                "narration": f"The ledger turned its page {i} and the price of it rose again.",
                "image_prompt": "a lone figure at a sealing gate, rain, low angle",
                "characters_present": [shown[i]] if i < len(shown) else [],
                "beat_index": min(i, 2),
                "emphasis": "hook" if i == 0 else "build",
            }
            for i in range(scenes)
        ]
    }


SEEN_MOST = {"Noh Kiyan": 6, "Seo Danbi": 3, "Varo Kest": 1}


def run(counts=SEEN_MOST, *, max_principal: int = 2, **kw):
    provider = full_provider(bible=[three_principals()], prose=[prose_with(counts)])
    result = runner(provider, gate_config=GateConfig(max_principal=max_principal), **kw).run(
        "premise"
    )
    return provider, result


def cast_gate(result):
    (gate,) = [g for g in result.parts[0].gates.results if g.name == "cast_discipline"]
    return gate


# ---------------------------------------------------------------------------
# The planner
# ---------------------------------------------------------------------------


def member(cid: str, tier: str, role: str = "ally"):
    return SimpleNamespace(character_id=cid, name=cid.title(), tier=tier, role=role)


class TestPlanningDemotions:
    def test_a_tier_within_its_cap_moves_nobody(self) -> None:
        cast = [member("a", "principal", "protagonist"), member("b", "principal")]
        assert plan_demotions(cast, {"a": 1, "b": 1}, GateConfig()) == []

    def test_the_least_seen_move_down_one_tier(self) -> None:
        cast = [
            member("hero", "principal", "protagonist"),
            member("rival", "principal", "antagonist"),
            member("boss", "principal", "antagonist"),
        ]
        moved = plan_demotions(
            cast, {"hero": 50, "rival": 9, "boss": 30}, GateConfig(max_principal=2)
        )
        assert moved == [
            CastDemotion(
                character_id="rival",
                name="Rival",
                from_tier="principal",
                to_tier="recurring",
                scenes=9,
                cap=2,
            )
        ]

    def test_the_protagonist_is_never_demoted(self) -> None:
        cast = [
            member("hero", "principal", "protagonist"),
            member("rival", "principal", "antagonist"),
        ]
        moved = plan_demotions(cast, {"hero": 0, "rival": 99}, GateConfig(max_principal=1))
        assert [m.character_id for m in moved] == ["rival"]

    def test_ties_go_to_whoever_the_blueprint_lists_first(self) -> None:
        cast = [
            member("hero", "principal", "protagonist"),
            member("first", "principal", "antagonist"),
            member("second", "principal", "antagonist"),
        ]
        moved = plan_demotions(cast, {"first": 4, "second": 4}, GateConfig(max_principal=2))
        assert [m.character_id for m in moved] == ["second"]

    def test_a_demotion_can_cascade_to_minor(self) -> None:
        """A principal moved down is counted in the recurring tier, and the
        least seen there moves on — reported once, from first tier to last."""
        cast = [
            member("hero", "principal", "protagonist"),
            member("boss", "principal", "antagonist"),
            member("ally", "recurring"),
        ]
        moved = plan_demotions(
            cast,
            {"hero": 9, "boss": 1, "ally": 5},
            GateConfig(max_principal=1, max_recurring=1),
        )
        assert [(m.character_id, m.from_tier, m.to_tier, m.cap) for m in moved] == [
            ("boss", "principal", "minor", 1)
        ]

    def test_the_minor_tier_has_nowhere_to_go(self) -> None:
        cast = [
            member("hero", "principal", "protagonist"),
            member("x", "minor"),
            member("y", "minor"),
        ]
        assert plan_demotions(cast, {}, GateConfig(max_minor=1)) == []

    def test_the_warning_says_what_production_does_instead(self) -> None:
        text = describe_demotion(
            CastDemotion(
                character_id="boss",
                name="Boss",
                from_tier="principal",
                to_tier="recurring",
                scenes=3,
                cap=5,
            )
        )
        assert text.startswith("cast: Boss demoted from principal to recurring")
        assert "bust reference sheet" in text


# ---------------------------------------------------------------------------
# generate demotes
# ---------------------------------------------------------------------------


class TestGenerateDemotes:
    def test_the_least_seen_principal_becomes_recurring(self) -> None:
        _, result = run()
        assert result.cast_demotions == [
            CastDemotion(
                character_id="varo_kest",
                name="Varo Kest",
                from_tier="principal",
                to_tier="recurring",
                scenes=2,
                cap=2,
            )
        ]
        tiers = {c.character_id: c.tier for c in result.bible.characters}
        assert tiers == {
            "noh_kiyan": "principal",
            "seo_danbi": "principal",
            "varo_kest": "recurring",
        }
        assert cast_gate(result).passed, "re-run after the demotion"
        assert any(
            w.startswith("cast: Varo Kest demoted from principal to recurring")
            for w in result.warnings
        )

    def test_the_protagonist_stays_however_little_they_are_seen(self) -> None:
        _, result = run({"Noh Kiyan": 1, "Seo Danbi": 5, "Varo Kest": 4}, max_principal=1)
        assert [d.character_id for d in result.cast_demotions] == ["seo_danbi", "varo_kest"]
        assert result.bible.protagonist.tier == "principal"
        assert cast_gate(result).passed

    def test_a_cast_within_its_caps_is_left_alone(self) -> None:
        _, result = run(max_principal=5)
        assert result.cast_demotions == []
        assert not any(w.startswith("cast:") for w in result.warnings)

    def test_under_warn_it_still_demotes(self) -> None:
        """It rewrites no prose and costs nothing, so `warn` does not skip it."""
        _, result = run(gate_policy="warn")
        assert [d.character_id for d in result.cast_demotions] == ["varo_kest"]

    def test_the_bundle_carries_the_new_tier_and_says_why(self, tmp_path) -> None:
        _, result = run()
        write_story(tmp_path, result, make_plan(), premise="p", generator="g", models={})
        script = Script.model_validate_json((tmp_path / "script.json").read_text("utf-8"))
        assert script.character("varo_kest").tier == "recurring"
        bible = json.loads((tmp_path / "story_bible.json").read_text("utf-8"))
        assert {c["name"]: c["tier"] for c in bible["characters"]}["Varo Kest"] == "recurring"
        report = json.loads((tmp_path / "quality_report.json").read_text("utf-8"))
        assert report["cast_demotions"] == [
            {
                "character_id": "varo_kest",
                "name": "Varo Kest",
                "from_tier": "principal",
                "to_tier": "recurring",
                "scenes": 2,
                "cap": 2,
            }
        ]
        assert any(w.startswith("cast: Varo Kest demoted") for w in report["warnings"])

    def test_it_is_checkpointed_and_a_resume_does_not_repeat_it(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        _, first = run(state_path=path)
        saved = StoryState.model_validate_json(path.read_text("utf-8"))
        assert [d.character_id for d in saved.cast_demotions] == ["varo_kest"]
        assert {c.name: c.tier for c in saved.bible.characters}["Varo Kest"] == "recurring"

        _, again = run(state_path=path, resume=True)
        assert again.cast_demotions == first.cast_demotions
        assert sum(w.startswith("cast:") for w in again.warnings) == 1

    def test_arc_parallel_runs_demote_too(self) -> None:
        provider = LockedProvider(
            bible=[three_principals()],
            originality=[AUDIT_CLEAN],
            outline=[outline_payload(arcs=2)],
            chapter_outline=[chapter_plans()],
            prose=[prose_with(SEEN_MOST)],
            ledger=[LEDGER_OK],
            audit=[AUDIT_OK],
        )
        result = StoryRunner(
            provider=provider,
            plan=make_plan(2),
            costs=CostTracker(),
            retry=NO_WAIT,
            budget=RunBudget(max_gate_rounds=0),
            gate_config=GateConfig(max_principal=2),
            protected=PROTECTED,
            arcs_range=(2, 2),
            chapter_workers=2,
        ).run("premise")
        assert [d.character_id for d in result.cast_demotions] == ["varo_kest"]
        assert cast_gate(result).passed


# ---------------------------------------------------------------------------
# validate only reports
# ---------------------------------------------------------------------------


class TestValidateOnlyReports:
    @pytest.fixture
    def bundle(self, tmp_path):
        _, result = run(max_principal=5)
        write_story(tmp_path, result, make_plan(), premise="p", generator="g", models={})
        return tmp_path

    def test_it_reports_a_cast_over_its_caps_and_moves_nobody(self, bundle) -> None:
        before = (bundle / "script.json").read_text("utf-8")
        result = validate_bundle(bundle, overrides=GateOverrides(max_principal=2))
        (gate,) = [g for g in result.gates.results if g.name == "cast_discipline"]
        assert not gate.passed
        assert str(gate.findings[0]) == "3 principal characters exceeds the cap of 2"
        after = Script.model_validate_json((bundle / "script.json").read_text("utf-8"))
        assert Script.model_validate_json(before).characters == after.characters
        assert after.character("varo_kest").tier == "principal"


def test_the_fixture_cast_is_what_the_tests_assume() -> None:
    names = [c["name"] for c in three_principals()["characters"]]
    assert names == ["Noh Kiyan", "Seo Danbi", "Varo Kest"]
