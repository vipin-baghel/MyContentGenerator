"""Gate 10 promotes as well as demotes. PRD 6.8 gate 10, 8.2.

Only demotion was built: a character the blueprint made recurring kept that
tier however much of the story they carried, so production would draw a
companion on screen in half the scenes from one bust and no consistency QA.
Now `generate` moves a character seen in the share of the scenes a tier
above calls for (`gates.PROMOTION_SHARE`) up into it while that tier has
room — or in place of its least-seen member, when the candidate is seen
more than `DISPLACE_FACTOR` times as often — never past a cap, never the
protagonist, and records it beside the demotions. `validate` only notes it.
"""

from __future__ import annotations

import itertools
import json
import os
import random
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from tests.test_bible import APPEARANCE_2, bible_payload
from tests.test_cast_demotion import APPEARANCE_3, prose_with, three_principals
from tests.test_parts import make_plan as parts_plan
from tests.test_parts import run as run_parts
from tests.test_parts import spread_deadlines
from tests.test_runner import (
    chapter_plans,
    full_provider,
    make_plan,
    outline_payload,
    runner,
)
from tests.test_web_edit import BASE, stamp_bundle, words
from tests.test_web_edit_structure import looks_script
from tests.test_web_runs import POLL
from tests.test_web_screens import _snapshot
from tests.test_web_story_facts import saga_with_looks, with_reports
from typer.testing import CliRunner

from mnp_core.models.script import Script
from mnp_story.bundle import write_story
from mnp_story.cli import app
from mnp_story.gates import (
    _DRAWN_UP_AS,
    DISPLACE_FACTOR,
    PROMOTION_SHARE,
    TIER_ORDER,
    GateConfig,
    describe_demotion,
    describe_promotion,
    plan_demotions,
    plan_promotions,
    promotable,
    tier_caps,
)
from mnp_story.models import CastPromotion
from mnp_story.runner import _edited_outside
from mnp_story.state import StoryState
from mnp_story.validate import validate_bundle
from mnp_web import reports
from mnp_web.app import create_app
from mnp_web.settings import load_settings

cli = CliRunner()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_") or name.startswith("MNP_STUB_VALIDATE"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def stories(tmp_path) -> Path:
    root = (tmp_path / "stories").resolve()
    root.mkdir()
    return root


@pytest.fixture
def client(stories, tmp_path, stub_program) -> TestClient:
    app_ = create_app(
        load_settings(stories_root=stories, workspace=(tmp_path / "ws").resolve()),
        program=stub_program,
        poll_s=POLL,
    )
    return TestClient(app_, base_url=BASE)


def member(cid: str, tier: str, role: str = "ally"):
    return SimpleNamespace(character_id=cid, name=cid.title(), tier=tier, role=role)


# ---------------------------------------------------------------------------
# The planner
# ---------------------------------------------------------------------------


class TestPlanningPromotions:
    def test_a_recurring_character_seen_in_a_quarter_of_the_scenes_becomes_principal(
        self,
    ) -> None:
        cast = [member("hero", "principal", "protagonist"), member("ally", "recurring")]
        up, down = plan_promotions(cast, {"hero": 90, "ally": 25}, 100, GateConfig())
        assert down == []
        assert up == [
            CastPromotion(
                character_id="ally",
                name="Ally",
                from_tier="recurring",
                to_tier="principal",
                scenes=25,
                of_scenes=100,
                share=PROMOTION_SHARE["principal"],
                cap=5,
            )
        ]

    def test_below_the_share_nobody_moves(self) -> None:
        cast = [member("hero", "principal", "protagonist"), member("ally", "recurring")]
        assert plan_promotions(cast, {"ally": 24}, 100, GateConfig()) == ([], [])

    def test_nothing_counted_moves_nobody(self) -> None:
        cast = [member("hero", "principal", "protagonist"), member("ally", "minor")]
        assert plan_promotions(cast, {}, 0, GateConfig()) == ([], [])

    def test_a_minor_seen_far_more_than_a_full_recurring_tier_takes_a_place(self) -> None:
        """The case the PRD named: a minor in 200 scenes kept no reference
        sheet. The recurring tier is at its cap, so its least-seen member
        gives up the place — the counts stay as they were."""
        cast = [
            member("hero", "principal", "protagonist"),
            member("r1", "recurring"),
            member("r2", "recurring"),
            member("extra", "minor"),
        ]
        cfg = GateConfig(max_recurring=2)
        up, down = plan_promotions(
            cast, {"hero": 300, "r1": 20, "r2": 9, "extra": 200}, 1000, cfg
        )
        assert [(p.character_id, p.from_tier, p.to_tier, p.displaced) for p in up] == [
            ("extra", "minor", "recurring", ["r2"])
        ]
        moved = [(d.character_id, d.from_tier, d.to_tier, d.displaced_by, d.cap) for d in down]
        assert moved == [("r2", "recurring", "minor", "extra", 2)]

    def test_a_tier_at_its_cap_is_not_swapped_for_a_near_equal(self) -> None:
        """Without the margin two characters of nearly equal screen time would
        trade tiers from one part to the next as the counts drift."""
        cast = [
            member("hero", "principal", "protagonist"),
            member("boss", "principal", "antagonist"),
            member("ally", "recurring"),
        ]
        cfg = GateConfig(max_principal=2)
        scenes = {"hero": 90, "boss": 30, "ally": DISPLACE_FACTOR * 30}
        assert plan_promotions(cast, scenes, 100, cfg) == ([], [])
        scenes["ally"] += 1
        up, down = plan_promotions(cast, scenes, 100, cfg)
        assert [p.character_id for p in up] == ["ally"]
        assert [d.character_id for d in down] == ["boss"]

    def test_the_protagonist_is_never_displaced(self) -> None:
        cast = [member("hero", "principal", "protagonist"), member("ally", "recurring")]
        assert plan_promotions(
            cast, {"hero": 1, "ally": 99}, 100, GateConfig(max_principal=1)
        ) == ([], [])

    def test_the_protagonist_is_never_promoted(self) -> None:
        """Not a tier the blueprint ever gives them; and still never moved."""
        cast = [member("hero", "recurring", "protagonist")]
        assert plan_promotions(cast, {"hero": 100}, 100, GateConfig()) == ([], [])

    def test_room_goes_to_the_most_seen_then_the_blueprint_order(self) -> None:
        cast = [
            member("hero", "principal", "protagonist"),
            member("first", "recurring"),
            member("second", "recurring"),
            member("third", "recurring"),
        ]
        up, _ = plan_promotions(
            cast,
            {"first": 30, "second": 30, "third": 40},
            100,
            GateConfig(max_principal=3),
        )
        assert [p.character_id for p in up] == ["first", "third"]

    def test_a_minor_can_climb_two_tiers_reported_once(self) -> None:
        cast = [member("hero", "principal", "protagonist"), member("extra", "minor")]
        up, _ = plan_promotions(cast, {"extra": 50}, 100, GateConfig())
        assert [(p.from_tier, p.to_tier, p.share) for p in up] == [
            ("minor", "principal", PROMOTION_SHARE["principal"])
        ]

    def test_a_minor_seen_in_dozens_becomes_recurring(self) -> None:
        cast = [member("hero", "principal", "protagonist"), member("extra", "minor")]
        up, _ = plan_promotions(cast, {"extra": 36}, 720, GateConfig())
        assert [(p.from_tier, p.to_tier) for p in up] == [("minor", "recurring")]
        assert plan_promotions(cast, {"extra": 35}, 720, GateConfig()) == ([], [])

    def test_the_shares_follow_the_prds_words(self) -> None:
        """'Hundreds' of a three-hour part's 720 scenes, and 'dozens'."""
        assert PROMOTION_SHARE["principal"] * 720 == 180
        assert PROMOTION_SHARE["recurring"] * 720 == 36
        assert set(PROMOTION_SHARE) == set(TIER_ORDER[:-1])

    def test_the_warnings_say_what_production_does_instead(self) -> None:
        cast = [
            member("hero", "principal", "protagonist"),
            member("boss", "principal", "antagonist"),
            member("ally", "recurring"),
        ]
        up, down = plan_promotions(
            cast, {"boss": 5, "ally": 60}, 100, GateConfig(max_principal=2)
        )
        names = {"boss": "Boss", "ally": "Ally"}
        text = describe_promotion(up[0], names=names)
        assert text.startswith("cast: Ally promoted from recurring to principal")
        assert "60 of 100 scene(s) (60%)" in text
        assert "in place of Boss" in text
        assert "full-body reference sheet" in text
        lost = describe_demotion(down[0], names=names)
        assert lost.startswith("cast: Boss demoted from principal to recurring")
        assert "in favour of Ally" in lost
        assert "bust reference sheet" in lost


class TestCapsHoldWhateverTheCast:
    """Demotion, then promotion, on many seeded casts: every tier within its
    cap (the minor tier aside, which has nowhere to go), the protagonist
    where the blueprint put them, the result deterministic and stable — a
    second pass over it moves nobody, so a resume or the next part's
    gating does not churn tiers on the same counts."""

    @pytest.mark.parametrize("seed", range(150))
    def test_seeded(self, seed: int) -> None:
        rng = random.Random(seed)
        size = rng.randint(1, 9)
        others = ["ally", "antagonist", "mentor"]
        roles = ["protagonist"] + [rng.choice(others) for _ in range(size - 1)]
        rng.shuffle(roles)
        cast = [member(f"c{i}", rng.choice(TIER_ORDER), roles[i]) for i in range(size)]
        for c in cast:
            if c.role == "protagonist":
                c.tier = "principal"
        total = rng.randint(1, 400)
        scenes = {c.character_id: rng.randint(0, total) for c in cast}
        cfg = GateConfig(
            max_principal=rng.randint(1, 4),
            max_recurring=rng.randint(1, 4),
            max_minor=rng.randint(1, 6),
        )
        before = {c.character_id: c.tier for c in cast}
        caps = tier_caps(cfg)

        for d in plan_demotions(cast, scenes, cfg):
            next(c for c in cast if c.character_id == d.character_id).tier = d.to_tier
        after_demotion = {t: sum(c.tier == t for c in cast) for t in TIER_ORDER}
        first = plan_promotions(cast, scenes, total, cfg)
        assert plan_promotions(cast, scenes, total, cfg) == first, "deterministic"
        up, down = first
        for change in [*up, *down]:
            next(c for c in cast if c.character_id == change.character_id).tier = change.to_tier

        counts = {t: sum(c.tier == t for c in cast) for t in TIER_ORDER}
        for tier in ("principal", "recurring"):
            assert counts[tier] <= max(caps[tier], after_demotion[tier]), (tier, counts)
            if after_demotion[tier] <= caps[tier]:
                assert counts[tier] <= caps[tier]
        protagonist = next(c for c in cast if c.role == "protagonist")
        assert protagonist.tier == before[protagonist.character_id]
        assert not any(c.character_id == protagonist.character_id for c in [*up, *down])
        assert plan_promotions(cast, scenes, total, cfg) == ([], []), "stable"
        for p in up:
            assert p.scenes >= PROMOTION_SHARE[p.to_tier] * total


# ---------------------------------------------------------------------------
# generate promotes
# ---------------------------------------------------------------------------


MOSTLY_DANBI = {"Seo Danbi": 6, "Noh Kiyan": 3}


def generate(counts=MOSTLY_DANBI, *, bible=None, **kw):
    provider = full_provider(bible=[bible or bible_payload()], prose=[prose_with(counts)])
    config = kw.pop("gate_config", GateConfig())
    return runner(provider, gate_config=config, **kw).run("premise")


def with_ally() -> dict:
    """Three principals by the blueprint, and a recurring ally."""
    payload = three_principals()
    payload["characters"].append(
        {
            "name": "Ilsa Moro",
            "role": "ally",
            "appearance": APPEARANCE_3.replace("Middle-aged man", "Young woman"),
            "identity_cue": "Ilsa Moro, young woman in a charcoal guild coat",
            "want": "To buy back her brother's contract",
            "flaw": "Trusts every ledger she can read",
        }
    )
    return payload


class TestGeneratePromotes:
    def test_a_companion_on_screen_most_of_the_story_becomes_principal(self) -> None:
        result = generate()
        assert [
            (p.character_id, p.from_tier, p.to_tier, p.scenes, p.of_scenes)
            for p in result.cast_promotions
        ] == [("seo_danbi", "recurring", "principal", 12, 20)]
        assert result.cast_demotions == []
        assert {c.character_id: c.tier for c in result.bible.characters} == {
            "noh_kiyan": "principal",
            "seo_danbi": "principal",
        }
        assert any(
            w.startswith("cast: Seo Danbi promoted from recurring to principal")
            for w in result.warnings
        )
        (gate,) = [g for g in result.parts[0].gates.results if g.name == "cast_discipline"]
        assert gate.passed and gate.stats["principal"] == 2

    def test_a_companion_seen_rarely_stays_recurring(self) -> None:
        result = generate({"Seo Danbi": 2, "Noh Kiyan": 8})
        assert result.cast_promotions == []
        assert result.bible.characters[1].tier == "recurring"
        assert not any(w.startswith("cast:") for w in result.warnings)

    def test_under_warn_it_still_promotes(self) -> None:
        result = generate(gate_policy="warn")
        assert [p.character_id for p in result.cast_promotions] == ["seo_danbi"]

    def test_demotion_then_promotion_keep_every_cap(self) -> None:
        """Three principals over a cap of two, and an ally seen most: the
        least-seen principal is demoted to fit, and the ally then takes the
        place of the next least-seen, seen more than twice as often."""
        counts = {"Ilsa Moro": 6, "Noh Kiyan": 2, "Seo Danbi": 1}
        result = generate(counts, bible=with_ally(), gate_config=GateConfig(max_principal=2))
        tiers = {c.character_id: c.tier for c in result.bible.characters}
        assert tiers == {
            "noh_kiyan": "principal",
            "seo_danbi": "recurring",
            "varo_kest": "recurring",
            "ilsa_moro": "principal",
        }
        assert [
            (d.character_id, d.from_tier, d.to_tier, d.displaced_by)
            for d in result.cast_demotions
        ] == [
            ("varo_kest", "principal", "recurring", None),
            ("seo_danbi", "principal", "recurring", "ilsa_moro"),
        ]
        assert [(p.character_id, p.displaced) for p in result.cast_promotions] == [
            ("ilsa_moro", ["seo_danbi"])
        ]
        (gate,) = [g for g in result.parts[0].gates.results if g.name == "cast_discipline"]
        assert gate.passed and gate.stats["principal"] == 2

    def test_the_bundle_carries_the_new_tier_and_says_why(self, tmp_path) -> None:
        result = generate()
        write_story(tmp_path, result, make_plan(), premise="p", generator="g", models={})
        script = Script.model_validate_json((tmp_path / "script.json").read_text("utf-8"))
        assert script.character("seo_danbi").tier == "principal"
        report = json.loads((tmp_path / "quality_report.json").read_text("utf-8"))
        assert report["cast_promotions"] == [
            {
                "character_id": "seo_danbi",
                "name": "Seo Danbi",
                "from_tier": "recurring",
                "to_tier": "principal",
                "scenes": 12,
                "of_scenes": 20,
                "share": 0.25,
                "cap": 5,
                "displaced": [],
            }
        ]
        assert report["cast_demotions"] == []
        assert any(w.startswith("cast: Seo Danbi promoted") for w in report["warnings"])

    def test_a_demotion_to_fit_reads_as_it_always_has(self, tmp_path) -> None:
        """`displaced_by` is left out of a demotion no promotion caused."""
        counts = {"Noh Kiyan": 6, "Seo Danbi": 3, "Varo Kest": 1}
        result = generate(
            counts, bible=three_principals(), gate_config=GateConfig(max_principal=2)
        )
        write_story(tmp_path, result, make_plan(), premise="p", generator="g", models={})
        report = json.loads((tmp_path / "quality_report.json").read_text("utf-8"))
        assert [set(d) for d in report["cast_demotions"]] == [
            {"character_id", "name", "from_tier", "to_tier", "scenes", "cap"}
        ]
        assert report["cast_promotions"] == []

    def test_it_is_checkpointed_and_a_resume_does_not_repeat_it(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        first = generate(state_path=path)
        saved = StoryState.model_validate_json(path.read_text("utf-8"))
        assert [p.character_id for p in saved.cast_promotions] == ["seo_danbi"]
        assert {c.name: c.tier for c in saved.bible.characters}["Seo Danbi"] == "principal"

        again = generate(state_path=path, resume=True)
        assert again.cast_promotions == first.cast_promotions
        assert sum(w.startswith("cast:") for w in again.warnings) == 1

    def test_an_older_checkpoint_loads_with_none(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        generate(state_path=path)
        raw = json.loads(path.read_text("utf-8"))
        del raw["cast_promotions"]
        assert StoryState.model_validate(raw).cast_promotions == []


class TestOnePartAtATime:
    """Story-wide counts, as demotion's: part two promotes a companion part
    one barely showed; part one's bundle, delivered by the earlier call,
    keeps the tier it was drawn with and does not read as hand-edited."""

    def _provider(self, counts):
        return full_provider(
            bible=[bible_payload()],
            outline=[spread_deadlines(outline_payload(arcs=4, chapters_per_arc=1), 2)],
            chapter_outline=[chapter_plans()],
            prose=[prose_with(counts)],
        )

    def test_a_later_part_promotes_and_the_earlier_part_is_left_alone(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        first = run_parts(
            provider=self._provider({"Noh Kiyan": 9, "Seo Danbi": 1}),
            state_path=path,
            through_part=1,
        )
        assert first.cast_promotions == []
        write_story(tmp_path, first, parts_plan(), premise="p", generator="g", models={})
        one = tmp_path / "part_01" / "script.json"
        before = one.read_bytes()
        assert Script.model_validate_json(before).character("seo_danbi").tier == "recurring"

        second = run_parts(
            provider=self._provider({"Seo Danbi": 9, "Noh Kiyan": 1}),
            state_path=path,
            resume=True,
            through_part=2,
        )
        assert [(p.character_id, p.scenes, p.of_scenes) for p in second.cast_promotions] == [
            ("seo_danbi", 20, 40)
        ]
        write_story(tmp_path, second, parts_plan(), premise="p", generator="g", models={})
        assert one.read_bytes() == before, "a part an earlier call gated is not rewritten"
        two = Script.model_validate_json(
            (tmp_path / "part_02" / "script.json").read_text("utf-8")
        )
        assert two.character("seo_danbi").tier == "principal"
        assert not any("was edited after" in w for w in second.warnings)

        from mnp_story.checkpoint_view import describe_checkpoint

        view = describe_checkpoint(tmp_path)
        assert view["folder"]["bundles"], view["problem"]
        for entry in view["folder"]["bundles"]:
            assert entry["edited_fields"] == [], entry

    def test_a_recorded_promotion_is_not_an_edit(self) -> None:
        script = looks_script()
        held = script.model_copy(
            update={
                "characters": [
                    c.model_copy(update={"tier": "recurring"}) for c in script.characters
                ]
            }
        )
        cid = script.characters[0].character_id
        assert _edited_outside(held, script) == [f"characters: {cid} (tier)"]
        promotion = CastPromotion(
            character_id=cid,
            name="x",
            from_tier="recurring",
            to_tier=script.characters[0].tier,
            scenes=1,
            of_scenes=1,
            share=0.25,
            cap=5,
        )
        assert _edited_outside(held, script, demotions=[promotion]) == []


# ---------------------------------------------------------------------------
# validate only reports
# ---------------------------------------------------------------------------


class TestValidateOnlyReports:
    @pytest.fixture
    def bundle(self, tmp_path):
        """A bundle whose companion the run promoted, put back to recurring by
        hand: the case validate notes and leaves as it is."""
        write_story(tmp_path, generate(), make_plan(), premise="p", generator="g", models={})
        data = json.loads((tmp_path / "script.json").read_text("utf-8"))
        for c in data["characters"]:
            if c["character_id"] == "seo_danbi":
                c["tier"] = "recurring"
        (tmp_path / "script.json").write_text(json.dumps(data, indent=2), "utf-8")
        return tmp_path

    def test_it_notes_the_promotion_and_moves_nobody(self, bundle) -> None:
        result = validate_bundle(bundle)
        assert [
            (p.character_id, p.from_tier, p.to_tier, p.scenes, p.of_scenes)
            for p in result.cast_promotable
        ] == [("seo_danbi", "recurring", "principal", 12, 20)]
        after = Script.model_validate_json((bundle / "script.json").read_text("utf-8"))
        assert after.character("seo_danbi").tier == "recurring"
        (gate,) = [g for g in result.gates.results if g.name == "cast_discipline"]
        assert gate.passed, "a promotion due is not a failure"
        report = json.loads((bundle / "validation_report.json").read_text("utf-8"))
        assert report["cast_promotable"] == [
            p.model_dump(mode="json") for p in result.cast_promotable
        ]

    def test_the_note_moves_no_verdict(self, bundle) -> None:
        noted = validate_bundle(bundle, write=False)
        data = json.loads((bundle / "script.json").read_text("utf-8"))
        for c in data["characters"]:
            c["tier"] = "principal"
        (bundle / "script.json").write_text(json.dumps(data, indent=2), "utf-8")
        clean = validate_bundle(bundle, write=False)
        assert clean.cast_promotable == []
        assert noted.verdict == clean.verdict

    def test_both_renderings(self, bundle) -> None:
        answer = cli.invoke(app, ["validate", str(bundle), "--dry-run", "--json"])
        payload = json.loads(answer.stdout)["bundles"][0]
        assert [p["character_id"] for p in payload["cast_promotable"]] == ["seo_danbi"]
        console = cli.invoke(app, ["validate", str(bundle), "--dry-run"])
        text = " ".join(console.stdout.split())
        assert "Seo Danbi is recurring but in 12 of this bundle's 20 scenes" in text
        assert "validate changes no tier" in text

    def test_an_untouched_bundle_notes_nothing(self, tmp_path) -> None:
        write_story(tmp_path, generate(), make_plan(), premise="p", generator="g", models={})
        assert validate_bundle(tmp_path, write=False).cast_promotable == []

    def test_promotable_counts_the_bundle_alone(self) -> None:
        script = looks_script()
        assert (
            promotable(script, GateConfig())
            == plan_promotions(
                script.characters,
                {
                    cid: sum(
                        cid in s.characters_in_scene for c in script.chapters for s in c.scenes
                    )
                    for cid in (c.character_id for c in script.characters)
                },
                sum(len(c.scenes) for c in script.chapters),
                GateConfig(),
            )[0]
        )


# ---------------------------------------------------------------------------
# The web says it, from the real record
# ---------------------------------------------------------------------------


def _real_report(tmp_path, counts=None, **kw) -> dict:
    """A real run's `quality_report.json`."""
    out = tmp_path / "real"
    result = generate(counts or MOSTLY_DANBI, **kw)
    write_story(out, result, make_plan(), premise="p", generator="g", models={})
    return json.loads((out / "quality_report.json").read_text("utf-8"))


SWAPPED = {"Ilsa Moro": 6, "Noh Kiyan": 2, "Seo Danbi": 1}


class TestTheWebSaysIt:
    def test_the_production_words_are_the_story_sides(self) -> None:
        assert reports.TIER_DRAWN["principal"] == _DRAWN_UP_AS["principal"]
        assert DISPLACE_FACTOR == 2, "the web says 'more than twice as often'"

    def test_a_promotion_in_a_sentence(self, tmp_path) -> None:
        [found] = reports.promotions(_real_report(tmp_path))
        assert found.sentence == (
            "Seo Danbi was moved from recurring to principal: Seo Danbi is in 12 of 20 "
            "scenes (60%), at least the 25% of the scenes a principal character is seen "
            "in, within the principal cap of 5. Production draws a principal character "
            "from a bust and a full-body reference sheet, every image of them conditioned "
            "on both."
        )

    def test_a_displacement_names_both(self, tmp_path) -> None:
        quality = _real_report(
            tmp_path, SWAPPED, bible=with_ally(), gate_config=GateConfig(max_principal=2)
        )
        [promoted] = reports.promotions(quality)
        assert "so Seo Danbi moved down a tier to make room" in promoted.sentence
        fit, displaced = reports.demotions(quality)
        assert "over its cap of 2" in fit.sentence
        assert displaced.sentence.startswith(
            "Seo Danbi was moved from principal to recurring to make room for Ilsa Moro: "
            "the principal tier was at its cap of 2, Seo Danbi is in 2 scenes, the fewest "
            "of that tier, and Ilsa Moro is seen more than twice as often."
        )

    def test_validates_note_in_a_sentence(self) -> None:
        cast = [member("hero", "principal", "protagonist"), member("ally", "recurring")]
        [note] = plan_promotions(cast, {"ally": 30}, 100, GateConfig())[0]
        [said] = reports.promotions(
            {"cast_promotable": [note.model_dump(mode="json")]}, key="cast_promotable"
        )
        assert said.sentence == (
            "Ally is recurring in this script but in 30 of 100 scenes (30%), at least "
            "the 25% of the scenes a principal character is seen in: by this script's "
            "own scenes the cast check would make them principal. validate changes no "
            "tier, so production draws them as the recurring character the script says."
        )

    def test_a_report_that_predates_promotions_says_nothing_of_them(self) -> None:
        assert reports.promotions({}) is None
        assert reports.promotions({"cast_demotions": []}) is None
        assert reports.promotions({}, key="cast_promotable") is None

    def test_the_gate_report_says_it_and_only_reads(self, stories, client, tmp_path) -> None:
        quality = _real_report(
            tmp_path, SWAPPED, bible=with_ally(), gate_config=GateConfig(max_principal=2)
        )
        path = stamp_bundle(stories / "solo", looks_script())
        cast = [member("hero", "principal", "protagonist"), member("ally", "recurring")]
        [note] = plan_promotions(cast, {"ally": 30}, 100, GateConfig())[0]
        with_reports(
            path,
            quality={k: quality[k] for k in ("cast_demotions", "cast_promotions")},
            validation={"cast_promotable": [note.model_dump(mode="json")]},
        )
        before = _snapshot(stories)
        text = words(client.get("/story/solo?section=report"))
        assert "Cast tiers" in text
        assert "moved 1 character up a tier" in text
        assert "Ilsa Moro was moved from recurring to principal" in text
        assert (
            "Seo Danbi was moved from principal to recurring to make room for Ilsa Moro" in text
        )
        assert "validate notes 1 character the cast check would move up a tier" in text
        assert "Ally is recurring in this script but in 30 of 100 scenes" in text
        assert _snapshot(stories) == before, "the page only reads"

    def test_no_promotion_is_said_as_none(self, stories, client) -> None:
        path = stamp_bundle(stories / "solo", looks_script())
        with_reports(path, quality={"cast_demotions": [], "cast_promotions": []})
        text = words(client.get("/story/solo?section=report"))
        assert "The run moved no one down a tier." in text
        assert "The run moved no one up a tier." in text

    def test_an_older_report_says_nothing_of_promotion(self, stories, client) -> None:
        path = stamp_bundle(stories / "solo", looks_script())
        with_reports(path, quality={"cast_demotions": []})
        text = words(client.get("/story/solo?section=report"))
        assert "up a tier" not in text

    def test_a_promoted_character_says_so_on_the_card(self, stories, client, tmp_path) -> None:
        quality = _real_report(tmp_path)
        story = saga_with_looks(stories)
        blueprint = {
            "characters": [
                {
                    "character_id": "noh_kiyan",
                    "name": "Noh Kiyan",
                    "role": "protagonist",
                    "tier": "principal",
                    "appearance": "x" * 40,
                    "identity_cue": "Noh Kiyan, black-haired young fighter",
                },
                {
                    "character_id": "seo_danbi",
                    "name": "Seo Danbi",
                    "role": "ally",
                    "tier": "principal",
                    "appearance": APPEARANCE_2,
                    "identity_cue": "Seo Danbi, blonde swordswoman in crimson armour",
                },
            ]
        }
        for name in ("part_01", "part_02"):
            (story / name / "story_bible.json").write_text(json.dumps(blueprint), "utf-8")
        with_reports(story / "part_02", quality={"cast_promotions": quality["cast_promotions"]})
        text = words(client.get("/story/saga?section=cast"))
        assert "Seo Danbi was moved from recurring to principal" in text
        assert "from a bust and a full-body reference sheet" in text


def test_the_fixture_casts_are_what_the_tests_assume() -> None:
    assert [c["name"] for c in with_ally()["characters"]] == [
        "Noh Kiyan",
        "Seo Danbi",
        "Varo Kest",
        "Ilsa Moro",
    ]
    assert [c["role"] for c in bible_payload()["characters"]] == ["protagonist", "ally"]
    assert list(itertools.islice(TIER_ORDER, 3)) == ["principal", "recurring", "minor"]
