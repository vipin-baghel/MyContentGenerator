"""Appearance variants. PRD 8.3, with 6.6 on how the ledger introduces them.

A long story's cast does not look the same at the end as at the start: a scar,
a lost eye, a new coat. Every script used to carry empty `variants` and no
scene a `character_variants`, so production would have drawn a scarred
protagonist with his chapter-one face for four hours. What is tested here is
what makes the looks trustworthy:

* v1 is the blueprint's; later looks are introduced by the ledger from the
  prose, their ids and chapters derived, never asked for;
* a scene's look is computed, never asked for, and never one that has not
  begun — the contract refuses that;
* the looks are record state: rebuilt from the updates, merged across
  parallel arcs in story order, carried through parts and across resumes;
* a gate rewrite may not take back a change later chapters were written with.
"""

from __future__ import annotations

import json

import pytest
from tests.test_bible import APPEARANCE, APPEARANCE_2, StubProvider, bible_payload
from tests.test_gate_rounds import (
    build,
    closes,
    distinct,
    opens,
    plan,
    provider,
    rewrites,
    states,
)
from tests.test_ledger import NO_WAIT, TIERS
from tests.test_ledger import chapter as prose_chapter
from tests.test_runner import LEDGER_OK, full_provider, make_plan, runner

from mnp_core.models.bundle import compute_hashes
from mnp_core.models.script import Chapter, Scene, Script
from mnp_story.appearance import FIRST_CHAPTER, contract_cast, variant_maps, variant_notes
from mnp_story.bundle import build_script, write_story
from mnp_story.duration import plan_duration
from mnp_story.ledger import (
    Ledger,
    VariantRecord,
    current_looks,
    fold_update,
    merge_looks,
    reconcile_update,
)
from mnp_story.models import MAX_VARIANTS, LedgerUpdate, StoryBible
from mnp_story.runner import _merge_ledgers, _rejection
from mnp_story.schemas import find_dangling_required, json_schema_for
from mnp_story.state import StoryState
from mnp_story.validate import renumber_ledger, validate_bundle

SCAR = "a jagged scar across the left cheek"
SCARRED = APPEARANCE.replace("pale skin,", "pale skin, a jagged scar across the left cheek,")
GREY = "hair gone iron grey"
GREYED = SCARRED.replace("messy jet-black hair", "messy iron-grey hair")
SCARRED_CUE = "Noh Kiyan, scarred black-haired fighter in a worn jacket"


def change(
    scene: str = "0003",
    *,
    name: str = "Noh Kiyan",
    delta: str = SCAR,
    look: str = SCARRED,
    cue: str = SCARRED_CUE,
) -> dict:
    return {
        "name": name,
        "scene_id": scene,
        "appearance_delta": delta,
        "appearance": look,
        "identity_cue": cue,
    }


def update(*changes: dict, **kw) -> LedgerUpdate:
    return LedgerUpdate.model_validate(
        {"protagonist_tier": "E", "appearance_changes": list(changes), **kw}
    )


@pytest.fixture
def bible() -> StoryBible:
    return StoryBible.model_validate(bible_payload()).finalise()


def story_chapters(
    count: int = 2,
    *,
    per: int = 10,
    first_chapter: int = 1,
    first_scene: int = 1,
    cast: tuple[str, ...] = ("noh_kiyan",),
) -> list[Chapter]:
    """Chapters whose every scene shows `cast`, numbered on from `first_scene`."""
    chapters, number = [], first_scene
    for index in range(first_chapter, first_chapter + count):
        chapters.append(
            Chapter(
                chapter_id=f"ch_{index:02d}",
                title=f"Chapter {index}",
                scenes=[
                    Scene(
                        scene_id=f"{number + i:04d}",
                        narration=f"The runner crossed threshold {number + i} and paid for it.",
                        image_prompt="a lone figure at a sealing gate, rain, low angle",
                        characters_in_scene=list(cast),
                    )
                    for i in range(per)
                ],
            )
        )
        number += per
    return chapters


def record(*looks: tuple[str, VariantRecord]) -> Ledger:
    ledger = Ledger()
    for name, look in looks:
        ledger.appearances.setdefault(name, []).append(look)
    return ledger


def look(vid: str, chapter: str, scene: str, appearance: str = SCARRED, **kw) -> VariantRecord:
    return VariantRecord(
        variant_id=vid, from_chapter=chapter, scene_id=scene, appearance=appearance, **kw
    )


def maps(chapters: list[Chapter], cid: str = "noh_kiyan") -> dict[str, str | None]:
    return {s.scene_id: s.character_variants.get(cid) for c in chapters for s in c.scenes}


# ---------------------------------------------------------------------------
# What extraction is asked for
# ---------------------------------------------------------------------------


class TestTheSchema:
    def _items(self) -> dict:
        return json_schema_for(LedgerUpdate)["properties"]["appearance_changes"]["items"]

    def test_extraction_is_asked_for_the_change_never_its_identity(self) -> None:
        """Derive identifiers, never ask for them: the id and the chapter are
        the ledger's to decide."""
        props = self._items()["properties"]
        assert sorted(props) == [
            "appearance",
            "appearance_delta",
            "identity_cue",
            "name",
            "scene_id",
        ]
        assert sorted(self._items()["required"]) == sorted(props)

    def test_the_list_is_asked_for_every_chapter(self) -> None:
        schema = json_schema_for(LedgerUpdate)
        assert "appearance_changes" in schema["required"]

    @pytest.mark.parametrize("relax", [True, False])
    def test_it_never_dangles(self, relax: bool) -> None:
        assert find_dangling_required(json_schema_for(LedgerUpdate, relax=relax)) == []

    def test_an_update_from_before_looks_still_parses(self) -> None:
        assert LedgerUpdate.model_validate({"protagonist_tier": "E"}).appearance_changes == []


# ---------------------------------------------------------------------------
# The ledger introduces them
# ---------------------------------------------------------------------------


class TestTheLedgerIntroducesLooks:
    def test_a_change_becomes_v2_with_a_derived_id_and_chapter(self) -> None:
        ledger = Ledger()
        problems = fold_update(
            ledger, update(change()), prose_chapter("ch_02"), tier_ladder=TIERS
        )
        assert problems == []
        (only,) = ledger.appearances["Noh Kiyan"]
        assert (only.variant_id, only.from_chapter, only.scene_id) == ("v2", "ch_02", "0003")
        assert only.appearance == SCARRED
        assert only.appearance_delta == SCAR
        assert only.identity_cue == SCARRED_CUE

    def test_the_cited_scene_is_read_as_a_closure_is(self) -> None:
        ledger = Ledger()
        fold_update(ledger, update(change("[0004]")), prose_chapter(), tier_ladder=TIERS)
        assert ledger.appearances["Noh Kiyan"][0].scene_id == "0004"

    @pytest.mark.parametrize("cited", ["0099", ""])
    def test_a_scene_not_in_the_chapter_is_corrected_not_refused(self, cited: str) -> None:
        """The prose did change the look; kept from the chapter's last scene,
        it is never drawn before it happens."""
        ledger = Ledger()
        problems = fold_update(
            ledger, update(change(cited)), prose_chapter("ch_02"), tier_ladder=TIERS
        )
        assert any("not in ch_02; recorded from its last scene, 0005" in p for p in problems)
        assert ledger.appearances["Noh Kiyan"][0].scene_id == "0005"

    def test_changes_in_one_chapter_are_numbered_in_scene_order(self) -> None:
        ledger = Ledger()
        fold_update(
            ledger,
            update(change("0004", delta=GREY, look=GREYED), change("0002")),
            prose_chapter(),
            tier_ladder=TIERS,
        )
        assert [
            (v.variant_id, v.scene_id, v.appearance_delta)
            for v in ledger.appearances["Noh Kiyan"]
        ] == [("v2", "0002", SCAR), ("v3", "0004", GREY)]

    def test_past_the_contracts_cap_every_change_is_still_its_own_look(self) -> None:
        """Nothing is folded: a look folded into the fourth kept the fourth's
        start, and every scene from there on was drawn in a change that had
        not happened yet. Which looks a bundle carries is assembly's."""
        ledger = Ledger()
        problems: list[str] = []
        for n in range(1, MAX_VARIANTS + 2):
            problems += fold_update(
                ledger,
                update(
                    change(
                        f"{n * 10:04d}",
                        delta=f"change {n}",
                        look=f"{APPEARANCE} Change number {n}.",
                    )
                ),
                prose_chapter(f"ch_{n:02d}", first=n * 10),
                tier_ladder=TIERS,
            )
        looks = ledger.appearances["Noh Kiyan"]
        assert [v.variant_id for v in looks] == [f"v{n}" for n in range(2, MAX_VARIANTS + 3)]
        assert [v.from_chapter for v in looks] == [
            f"ch_{n:02d}" for n in range(1, MAX_VARIANTS + 2)
        ]
        assert [v.appearance_delta for v in looks][-1] == f"change {MAX_VARIANTS + 1}"
        assert problems == []

    def test_a_change_with_no_cue_keeps_the_previous_looks(self) -> None:
        ledger = Ledger()
        fold_update(ledger, update(change("0002")), prose_chapter(), tier_ladder=TIERS)
        fold_update(
            ledger,
            update(change("0012", cue="")),
            prose_chapter("ch_02", 11),
            tier_ladder=TIERS,
        )
        assert ledger.appearances["Noh Kiyan"][1].identity_cue == SCARRED_CUE

    def test_the_dead_do_not_change(self) -> None:
        ledger = Ledger(deaths={"Noh Kiyan": "ch_01"})
        problems = fold_update(
            ledger, update(change()), prose_chapter("ch_02"), tier_ladder=TIERS
        )
        assert any("died in ch_01 but the update changes their look" in p for p in problems)
        assert not ledger.appearances

    def test_someone_who_dies_in_the_chapter_may_change_first(self) -> None:
        ledger = Ledger()
        fold_update(
            ledger, update(change(), deaths=["Noh Kiyan"]), prose_chapter(), tier_ladder=TIERS
        )
        assert ledger.appearances["Noh Kiyan"]

    def test_the_record_round_trips(self) -> None:
        ledger = Ledger()
        fold_update(ledger, update(change()), prose_chapter(), tier_ladder=TIERS)
        assert Ledger.model_validate_json(ledger.model_dump_json()) == ledger

    def test_a_record_from_before_looks_still_loads(self) -> None:
        raw = json.loads(Ledger(through_chapter="ch_01").model_dump_json())
        raw.pop("appearances")
        assert Ledger.model_validate(raw).appearances == {}

    def test_chapters_and_audits_are_shown_the_change(self) -> None:
        ledger = Ledger()
        fold_update(ledger, update(change()), prose_chapter("ch_02"), tier_ladder=TIERS)
        text = ledger.render()
        assert "Looks changed for good" in text
        assert f"{SCAR} (ch_02)" in text

    def test_the_current_look_is_the_latest(self, bible) -> None:
        ledger = Ledger()
        fold_update(ledger, update(change()), prose_chapter("ch_02"), tier_ladder=TIERS)
        looks = current_looks(bible, ledger)
        assert looks["Noh Kiyan"].appearance == SCARRED
        assert (looks["Noh Kiyan"].variant_id, looks["Noh Kiyan"].since) == ("v2", "ch_02")
        assert looks["Seo Danbi"].appearance == APPEARANCE_2
        assert looks["Seo Danbi"].variant_id == "v1"


class TestExtraction:
    def _extract(self, bible, payload: dict, ledger: Ledger | None = None):
        stub = StubProvider(payload)
        found, dropped = reconcile_update(
            ledger or Ledger(),
            prose_chapter(),
            bible,
            provider=stub,
            model="m",
            retry=NO_WAIT,
        )
        return stub, found, dropped

    def test_a_change_for_someone_outside_the_cast_is_dropped(self, bible) -> None:
        """Only a cast member has a reference portrait to redraw."""
        _, found, dropped = self._extract(
            bible,
            {"protagonist_tier": "", "appearance_changes": [change(name="The Harbour Clerk")]},
        )
        assert found.appearance_changes == []
        assert any("not in the cast" in d for d in dropped)

    def test_a_short_name_is_filed_under_the_cast_spelling(self, bible) -> None:
        _, found, _ = self._extract(
            bible, {"protagonist_tier": "", "appearance_changes": [change(name="Kiyan")]}
        )
        assert [c.name for c in found.appearance_changes] == ["Noh Kiyan"]

    def test_extraction_is_shown_every_current_look(self, bible) -> None:
        ledger = Ledger()
        fold_update(ledger, update(change()), prose_chapter(), tier_ladder=TIERS)
        stub, _, _ = self._extract(bible, {"protagonist_tier": ""}, ledger)
        user = stub.calls[0]["user"]
        assert "CURRENT LOOKS" in user
        assert f"Noh Kiyan: {SCARRED}" in user
        assert f"Seo Danbi: {APPEARANCE_2}" in user

    def test_the_prompt_says_what_is_not_a_change(self) -> None:
        from mnp_story.ledger import PROMPT_DIR

        system = " ".join((PROMPT_DIR / "ledger_system.md").read_text("utf-8").split())
        assert "`appearance_changes`" in system
        for passing in ("washes off", "torn sleeve", "disguise"):
            assert passing in system


# ---------------------------------------------------------------------------
# The contract carries them, computed
# ---------------------------------------------------------------------------


class TestTheContractCarriesThem:
    def test_every_character_has_the_blueprints_look_as_v1(self, bible) -> None:
        for character, source in zip(contract_cast(bible), bible.characters, strict=True):
            (v1,) = character.variants
            assert (v1.variant_id, v1.from_chapter) == ("v1", FIRST_CHAPTER)
            assert v1.appearance == source.appearance == character.appearance
            assert v1.identity_cue is None, "the character's own cue stands"

    def test_later_looks_follow_with_the_ids_the_ledger_derived(self, bible) -> None:
        ledger = record(("Noh Kiyan", look("v2", "ch_02", "0015", appearance_delta=SCAR)))
        noh = contract_cast(bible, ledger)[0]
        assert [(v.variant_id, v.from_chapter) for v in noh.variants] == [
            ("v1", FIRST_CHAPTER),
            ("v2", "ch_02"),
        ]
        assert noh.variants[1].appearance_delta == SCAR
        assert noh.appearance == APPEARANCE, "the base look is still the blueprint's"

    def test_a_scene_before_the_change_keeps_the_old_look(self, bible) -> None:
        chapters = variant_maps(
            story_chapters(), bible, record(("Noh Kiyan", look("v2", "ch_02", "0013")))
        )
        drawn = maps(chapters)
        assert {drawn[f"{n:04d}"] for n in range(1, 13)} == {"v1"}
        assert {drawn[f"{n:04d}"] for n in range(13, 21)} == {"v2"}

    def test_only_characters_in_the_scene_are_mapped(self, bible) -> None:
        chapters = story_chapters(cast=())
        chapters[0].scenes[0].characters_in_scene.extend(["seo_danbi"])
        mapped = variant_maps(
            chapters, bible, record(("Noh Kiyan", look("v2", "ch_01", "0001")))
        )
        assert mapped[0].scenes[0].character_variants == {"seo_danbi": "v1"}
        assert mapped[0].scenes[1].character_variants == {}

    def test_whatever_a_scene_carried_is_replaced(self, bible) -> None:
        chapters = story_chapters()
        chapters[0].scenes[0].character_variants["noh_kiyan"] = "v9"
        assert maps(variant_maps(chapters, bible))["0001"] == "v1"

    def test_a_look_whose_scene_is_gone_begins_after_its_chapter(self, bible) -> None:
        chapters = variant_maps(
            story_chapters(), bible, record(("Noh Kiyan", look("v2", "ch_01", "0099")))
        )
        drawn = maps(chapters)
        assert drawn["0010"] == "v1" and drawn["0011"] == "v2"

    def test_a_later_parts_bundle_carries_an_earlier_parts_looks(self, bible) -> None:
        """A part is a bundle is a video: its looks may begin in chapters it
        does not hold, and the contract accepts that."""
        later = story_chapters(first_chapter=3, first_scene=21)
        ledger = record(("Noh Kiyan", look("v2", "ch_01", "0003")))
        script = build_script(
            bible,
            plan_duration(1200, chapter_target_s=600),
            later,
            bundle_id="part_two",
            record=ledger,
        )
        assert set(maps(script.chapters).values()) == {"v2"}
        assert [v.from_chapter for v in script.character("noh_kiyan").variants] == [
            "ch_01",
            "ch_01",
        ]
        Script.model_validate(script.model_dump(mode="json"))

    def test_the_assembled_script_satisfies_the_contract(self, bible) -> None:
        ledger = record(
            ("Noh Kiyan", look("v2", "ch_01", "0004")),
            ("Noh Kiyan", look("v3", "ch_02", "0016", appearance=GREYED)),
        )
        script = build_script(
            bible,
            plan_duration(1200, chapter_target_s=600),
            story_chapters(),
            bundle_id="looks",
            record=ledger,
        )
        reloaded = Script.model_validate(script.model_dump(mode="json"))
        for chapter in reloaded.chapters:
            for scene in chapter.scenes:
                for cid, vid in scene.character_variants.items():
                    begins = next(
                        v for v in reloaded.character(cid).variants if v.variant_id == vid
                    ).from_chapter
                    assert begins <= chapter.chapter_id
        assert variant_notes(reloaded) == []

    def test_hashes_are_per_look(self, bible) -> None:
        """PRD 4.5: a changed look is a changed reference sheet, and only its
        own; the blueprint's v1 hashes as it did before looks existed."""
        chapters = story_chapters()
        plain = build_script(bible, make_plan(), chapters, bundle_id="looks")
        ledger = record(("Noh Kiyan", look("v2", "ch_02", "0015")))
        scarred = build_script(bible, make_plan(), chapters, bundle_id="looks", record=ledger)
        before, after = compute_hashes(plain), compute_hashes(scarred)
        assert after.characters["noh_kiyan"]["v1"] == before.characters["noh_kiyan"]["v1"]
        assert set(after.characters["noh_kiyan"]) == {"v1", "v2"}
        assert after.characters["seo_danbi"] == before.characters["seo_danbi"]
        moved = {sid for sid in after.images if after.images[sid] != before.images[sid]}
        assert moved == {f"{n:04d}" for n in range(15, 21)}, "only the scenes drawn anew"
        assert after.audio == before.audio, "no narration changed, no MP3"


# ---------------------------------------------------------------------------
# A run introduces them
# ---------------------------------------------------------------------------


class TestARunIntroducesThem:
    def _run(self):
        provider = full_provider(
            ledger=[
                {
                    "protagonist_tier": "",
                    "established_facts": [],
                    "appearance_changes": [change()],
                },
                LEDGER_OK,
            ]
        )
        return provider, runner(provider).run("premise")

    def test_the_record_holds_the_change(self) -> None:
        _, result = self._run()
        (only,) = result.ledger.appearances["Noh Kiyan"]
        assert (only.variant_id, only.from_chapter, only.scene_id) == ("v2", "ch_01", "0003")

    def test_the_next_chapter_is_written_to_the_new_look(self) -> None:
        provider, _ = self._run()
        first, second = provider.users("prose")
        assert SCARRED not in first
        assert "looks, since ch_01 (a jagged scar" in second and SCARRED in second
        assert f"cue: {SCARRED_CUE}" in second

    def test_the_next_extraction_starts_from_it(self) -> None:
        provider, _ = self._run()
        assert f"Noh Kiyan: {SCARRED}" in provider.users("ledger")[1]

    def test_the_bundle_carries_every_look_and_a_computed_map(self, tmp_path) -> None:
        _, result = self._run()
        write_story(tmp_path, result, make_plan(), premise="p", generator="g", models={})
        script = Script.model_validate_json((tmp_path / "script.json").read_text("utf-8"))
        assert [v.variant_id for v in script.character("noh_kiyan").variants] == ["v1", "v2"]
        drawn = maps(script.chapters)
        assert (drawn["0001"], drawn["0002"], drawn["0003"], drawn["0020"]) == (
            "v1",
            "v1",
            "v2",
            "v2",
        )
        manifest = json.loads((tmp_path / "bundle.json").read_text("utf-8"))
        assert set(manifest["hashes"]["characters"]["noh_kiyan"]) == {"v1", "v2"}
        continuity = json.loads((tmp_path / "continuity.json").read_text("utf-8"))
        assert continuity["appearances"]["Noh Kiyan"][0]["variant_id"] == "v2"


class TestAcrossParts:
    def _run(self):
        prov = provider(
            prose={f"ch_{n:02d}": [distinct(t)] for n, t in enumerate("abcd", start=1)},
            ledger={
                "ch_01": [states(appearance_changes=[change("0002")])],
                "ch_02": [closes("question for part 1", "0014")],
                "ch_03": [states(appearance_changes=[change("0026", delta=GREY, look=GREYED)])],
                "ch_04": [closes("question for part 2", "0038")],
            },
            arcs=4,
            parts=2,
        )
        return build(prov, arcs=4, parts=2).run("premise")

    def test_the_looks_run_through_every_part(self, tmp_path) -> None:
        result = self._run()
        write_story(tmp_path, result, plan(4, 2), premise="p", generator="g", models={})
        one = Script.model_validate_json(
            (tmp_path / "part_01" / "script.json").read_text("utf-8")
        )
        two = Script.model_validate_json(
            (tmp_path / "part_02" / "script.json").read_text("utf-8")
        )
        assert [v.variant_id for v in one.character("noh_kiyan").variants] == ["v1", "v2"]
        assert [
            (v.variant_id, v.from_chapter) for v in two.character("noh_kiyan").variants
        ] == [
            ("v1", "ch_01"),
            ("v2", "ch_01"),
            ("v3", "ch_03"),
        ]
        drawn = maps(two.chapters)
        assert (drawn["0025"], drawn["0026"], drawn["0048"]) == ("v2", "v3", "v3")
        assert set(maps(one.chapters).values()) == {"v1", "v2"}


# ---------------------------------------------------------------------------
# Gate rewrites
# ---------------------------------------------------------------------------


class TestARewriteAndTheLooks:
    def test_taking_back_a_look_later_chapters_were_written_with_discards_it(self) -> None:
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r")],
                "ch_02": [distinct("b")],
            },
            ledger={
                "ch_01": [states(appearance_changes=[change("0002")]), states()],
                "ch_02": [closes("what it wants", "0014")],
            },
        )
        result = build(prov).run("premise")
        assert opens(result.chapters[0]) == "a"
        assert any(
            "ch_01: gate rewrite discarded" in w and "change of look" in w
            for w in result.warnings
        )
        assert result.ledger.appearances["Noh Kiyan"][0].from_chapter == "ch_01"
        (rewrite,) = rewrites(prov, "ch_01")
        assert "keep: Noh Kiyan's look changes for good in this chapter" in rewrite

    def test_the_last_chapter_written_may_drop_one(self) -> None:
        """Nothing was composed against it yet, so the swap is clean."""
        prov = provider(
            prose={
                "ch_01": [distinct("a")],
                "ch_02": [distinct("b", bell=True), distinct("r")],
            },
            ledger={
                "ch_01": [states()],
                "ch_02": [
                    closes("what it wants", "0014", appearance_changes=[change("0015")]),
                    closes("what it wants", "0014"),
                ],
            },
        )
        result = build(prov).run("premise")
        assert opens(result.chapters[1]) == "r"
        assert result.ledger.appearances.get("Noh Kiyan", []) == []

    def test_a_rewrite_that_adds_one_is_swapped_in(self, tmp_path) -> None:
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r")],
                "ch_02": [distinct("b")],
            },
            ledger={
                "ch_01": [states(), states(appearance_changes=[change("0005")])],
                "ch_02": [closes("what it wants", "0014")],
            },
        )
        result = build(prov).run("premise")
        assert opens(result.chapters[0]) == "r"
        (only,) = result.ledger.appearances["Noh Kiyan"]
        assert (only.from_chapter, only.scene_id) == ("ch_01", "0005")
        write_story(tmp_path, result, plan(), premise="p", generator="g", models={})
        script = Script.model_validate_json((tmp_path / "script.json").read_text("utf-8"))
        drawn = maps(script.chapters)
        assert (drawn["0004"], drawn["0005"]) == ("v1", "v2")

    @pytest.mark.parametrize(("later", "rejected"), [(True, True), (False, False)])
    def test_the_rule_itself(self, bible, later: bool, rejected: bool) -> None:
        from mnp_story.gates import GateReport

        before = record(("Noh Kiyan", look("v2", "ch_03", "0101", appearance_delta=SCAR)))
        reason = _rejection(
            "ch_03",
            audit_before=None,
            audit_after=None,
            problems_before={},
            problems_after={},
            report_before=GateReport(results=[]),
            report_after=GateReport(results=[]),
            story_before=before,
            story_after=Ledger(),
            later_chapters=later,
        )
        assert bool(reason) is rejected
        if rejected:
            assert "takes back Noh Kiyan's change of look (a jagged scar" in reason

    @pytest.mark.parametrize(("later", "rejected"), [(True, True), (False, False)])
    def test_adding_a_look_ahead_of_a_later_one_moves_it(
        self, later: bool, rejected: bool
    ) -> None:
        """A rewrite of ch_01 that adds a look, when ch_03 already has one: the
        ch_03 look would become v3, and part two's bundle, which nothing
        rewrites, still calls it v2."""
        from mnp_story.gates import GateReport

        before = record(("Noh Kiyan", look("v2", "ch_03", "0026", GREYED)))
        after = record(
            ("Noh Kiyan", look("v2", "ch_01", "0005")),
            ("Noh Kiyan", look("v3", "ch_03", "0026", GREYED)),
        )
        reason = _rejection(
            "ch_01",
            audit_before=None,
            audit_after=None,
            problems_before={},
            problems_after={},
            report_before=GateReport(results=[]),
            report_after=GateReport(results=[]),
            story_before=before,
            story_after=after,
            later_chapters=later,
        )
        assert bool(reason) is rejected
        if rejected:
            assert "moves Noh Kiyan's later looks (v2 from ch_03 would become v3" in reason

    def test_a_look_added_after_every_other_is_still_swapped_in(self) -> None:
        from mnp_story.gates import GateReport

        before = record(("Noh Kiyan", look("v2", "ch_01", "0002")))
        after = record(
            ("Noh Kiyan", look("v2", "ch_01", "0002")),
            ("Noh Kiyan", look("v3", "ch_03", "0026", GREYED)),
        )
        assert not _rejection(
            "ch_03",
            audit_before=None,
            audit_after=None,
            problems_before={},
            problems_after={},
            report_before=GateReport(results=[]),
            report_after=GateReport(results=[]),
            story_before=before,
            story_after=after,
            later_chapters=True,
        )


# ---------------------------------------------------------------------------
# Parallel arcs
# ---------------------------------------------------------------------------


class TestParallelArcs:
    def test_arc_records_merge_looks_in_story_order(self) -> None:
        first = record(("Noh Kiyan", look("v2", "ch_01", "0003", appearance_delta=SCAR)))
        second = record(
            ("Noh Kiyan", look("v2", "ch_03", "0301", GREYED, appearance_delta=GREY)),
            ("Seo Danbi", look("v2", "ch_04", "0402", APPEARANCE_2 + " Now one-eyed.")),
        )
        merged = _merge_ledgers([first, second])
        assert [
            (v.variant_id, v.from_chapter, v.appearance_delta)
            for v in merged.appearances["Noh Kiyan"]
        ] == [
            ("v2", "ch_01", SCAR),
            ("v3", "ch_03", GREY),
        ]
        assert merged.appearances["Seo Danbi"][0].variant_id == "v2"

    def test_the_merge_folds_nothing(self) -> None:
        many = [
            look(f"v{n}", f"ch_0{n}", f"0{n}01", f"{APPEARANCE} Look {n}.") for n in (2, 3, 4)
        ]
        more = [look("v2", "ch_07", "0701", f"{APPEARANCE} Look 5.", appearance_delta="five")]
        merged = merge_looks({"Noh Kiyan": many}, {"Noh Kiyan": more})["Noh Kiyan"]
        assert [v.variant_id for v in merged] == ["v2", "v3", "v4", "v5"]
        assert [v.from_chapter for v in merged] == ["ch_02", "ch_03", "ch_04", "ch_07"]
        assert merged[-1].appearance.endswith("Look 5.")
        assert merged[2].appearance.endswith("Look 4."), "the fourth keeps its own look"

    def test_a_later_arcs_change_with_no_cue_keeps_the_earlier_one(self) -> None:
        cue = {"identity_cue": SCARRED_CUE}
        merged = merge_looks(
            {"Noh Kiyan": [look("v2", "ch_01", "0003", **cue)]},
            {"Noh Kiyan": [look("v2", "ch_03", "0301", GREYED)]},
        )["Noh Kiyan"]
        assert merged[1].identity_cue == SCARRED_CUE

    def test_past_the_last_id_both_paths_warn_alike(self, monkeypatch) -> None:
        """Out of ids, the sequential fold warns of each change it cannot
        record. In parallel no arc alone reached the cap — only their sum
        did — and the merge dropped the rest without a word."""
        monkeypatch.setattr("mnp_story.ledger.MAX_RECORDED_LOOKS", 2)

        def warnings(workers: int, second: int) -> list[str]:
            prov = provider(
                prose={"ch_01": [distinct("a")], "ch_02": [distinct("b")]},
                ledger={
                    "ch_01": [
                        states(
                            appearance_changes=[
                                change("0002", delta="a scar"),
                                change("0004", delta="a grey streak", look=GREYED),
                            ]
                        )
                    ],
                    "ch_02": [
                        closes(
                            "what it wants",
                            f"{second + 1:04d}",
                            appearance_changes=[change(f"{second + 2:04d}", delta="a burn")],
                        )
                    ],
                },
            )
            result = build(prov, chapter_workers=workers).run("premise")
            return [w for w in result.warnings if "a variant id can name" in w]

        sequential = warnings(1, 12)
        assert sequential == [
            "ch_02 ledger: Noh Kiyan: a change of look in ch_02 (a burn) is past the 2 "
            "later looks a variant id can name, so it is not recorded; later scenes stay "
            "in v3"
        ]
        assert warnings(2, 80) == sequential

    def test_a_parallel_run_numbers_the_story_not_the_arc(self, tmp_path) -> None:
        """Each arc is written alone and numbers its own first change v2; the
        merge numbers them in story order. Arc two starts its own block of
        scene ids (0081 here), as parallel arcs do."""
        prov = provider(
            prose={"ch_01": [distinct("a")], "ch_02": [distinct("b")]},
            ledger={
                "ch_01": [states(appearance_changes=[change("0002")])],
                "ch_02": [
                    closes(
                        "what it wants",
                        "0082",
                        appearance_changes=[change("0083", delta=GREY, look=GREYED)],
                    )
                ],
            },
        )
        result = build(prov, chapter_workers=2).run("premise")
        looks = result.ledger.appearances["Noh Kiyan"]
        assert [(v.variant_id, v.from_chapter) for v in looks] == [
            ("v2", "ch_01"),
            ("v3", "ch_02"),
        ]
        write_story(tmp_path, result, plan(), premise="p", generator="g", models={})
        script = Script.model_validate_json((tmp_path / "script.json").read_text("utf-8"))
        assert [v.variant_id for v in script.character("noh_kiyan").variants] == [
            "v1",
            "v2",
            "v3",
        ]


# ---------------------------------------------------------------------------
# Checkpoints from before looks
# ---------------------------------------------------------------------------


def _strip(node, keys: set[str]):
    if isinstance(node, dict):
        return {k: _strip(v, keys) for k, v in node.items() if k not in keys}
    if isinstance(node, list):
        return [_strip(v, keys) for v in node]
    return node


class TestAnOlderCheckpoint:
    def test_it_resumes_and_introduces_looks_only_from_then_on(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"

        def story():
            return provider(
                prose={f"ch_{n:02d}": [distinct(t)] for n, t in enumerate("abcd", start=1)},
                ledger={
                    "ch_01": [states()],
                    "ch_02": [closes("question for part 1", "0014")],
                    "ch_03": [states(appearance_changes=[change("0026")])],
                    "ch_04": [closes("question for part 2", "0038")],
                },
                arcs=4,
                parts=2,
            )

        build(story(), arcs=4, parts=2, state_path=path, through_part=1).run("premise")
        raw = json.loads(path.read_text(encoding="utf-8"))
        older = _strip(raw, {"appearances", "appearance_changes", "cast_demotions"})
        assert older != raw, "the new keys were written, and are gone now"
        path.write_text(json.dumps(older), encoding="utf-8")
        StoryState.model_validate_json(path.read_text(encoding="utf-8"))

        result = build(
            story(), arcs=4, parts=2, state_path=path, resume=True, through_part=2
        ).run("premise")
        assert all(p.is_written for p in result.parts)
        (only,) = result.ledger.appearances["Noh Kiyan"]
        assert (only.variant_id, only.from_chapter) == ("v2", "ch_03")


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------


class TestValidate:
    def _bundle(self, tmp_path):
        _, result = TestARunIntroducesThem()._run()
        write_story(tmp_path, result, make_plan(), premise="p", generator="g", models={})
        return tmp_path / "script.json"

    def _edit(self, path, edit) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        edit(data)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def test_an_untouched_bundle_has_no_notes(self, tmp_path) -> None:
        self._bundle(tmp_path)
        assert validate_bundle(tmp_path, write=False).variant_notes == []

    def test_a_scene_that_chooses_no_look_is_noted(self, tmp_path) -> None:
        script = self._bundle(tmp_path)
        self._edit(
            script, lambda d: d["chapters"][1]["scenes"][0]["character_variants"].clear()
        )
        notes = validate_bundle(tmp_path, write=False).variant_notes
        assert notes == [
            "scene 0011: noh_kiyan has 2 looks and the scene chooses none, so production "
            "would pick one by chapter"
        ]

    def test_an_older_look_is_legal_and_noted(self, tmp_path) -> None:
        """A hand edit may draw a flashback in the old look: the contract
        accepts it, so validate re-stamps it and only says so."""
        script = self._bundle(tmp_path)
        verdict = validate_bundle(tmp_path, write=False).verdict

        def flashback(data: dict) -> None:
            data["chapters"][1]["scenes"][0]["character_variants"]["noh_kiyan"] = "v1"

        self._edit(script, flashback)
        result = validate_bundle(tmp_path)
        assert result.verdict == verdict
        assert result.variant_notes == [
            "scene 0011 (ch_02): noh_kiyan is drawn as v1, though v2 has applied since ch_01"
        ]
        assert result.changed_images == ["0011"] and result.changed_audio == []
        report = json.loads((tmp_path / "validation_report.json").read_text("utf-8"))
        assert report["variant_notes"] == result.variant_notes
        written = json.loads(script.read_text("utf-8"))
        assert written["chapters"][1]["scenes"][0]["character_variants"] == {"noh_kiyan": "v1"}

    def test_it_never_derives_looks_for_a_bundle_without_them(self, tmp_path) -> None:
        script = self._bundle(tmp_path)

        def older(data: dict) -> None:
            for character in data["characters"]:
                character.pop("variants", None)
            for chapter in data["chapters"]:
                for scene in chapter["scenes"]:
                    scene.pop("character_variants", None)

        self._edit(script, older)
        result = validate_bundle(tmp_path)
        assert result.variant_notes == []
        written = json.loads(script.read_text("utf-8"))
        assert all(c.get("variants", []) == [] for c in written["characters"])
        assert all(
            not s.get("character_variants") for c in written["chapters"] for s in c["scenes"]
        )

    @pytest.mark.parametrize("where", ["character", "v1", "both"])
    def test_an_edit_to_either_copy_of_the_base_look_stales_v1(self, tmp_path, where) -> None:
        """v1 is the base look written twice. Fixing the character's line by
        hand must still stale its reference art, and a copy left behind is
        said out loud: production draws every look from `variants`."""
        script = self._bundle(tmp_path)
        new = "A narrow man in a salt-bleached coat, hair cut short at the jaw."

        def edit(data: dict) -> None:
            noh = data["characters"][0]
            if where in ("character", "both"):
                noh["appearance"] = new
            if where in ("v1", "both"):
                noh["variants"][0]["appearance"] = new

        self._edit(script, edit)
        result = validate_bundle(tmp_path, write=False)
        assert result.changed_variants == ["noh_kiyan/v1"]
        differs = [n for n in result.variant_notes if "v1's appearance differs" in n]
        assert bool(differs) is (where != "both")

    def test_renumbering_re_points_where_each_look_began(self) -> None:
        ledger = record(
            ("Noh Kiyan", look("v2", "ch_01", "0003")),
            ("Noh Kiyan", look("v3", "ch_02", "0015")),
        )
        moved, count, cleared = renumber_ledger(ledger, {"0003": "0002"})
        assert [v.scene_id for v in moved.appearances["Noh Kiyan"]] == ["0002", ""]
        assert count == 1 and cleared == []


# ---------------------------------------------------------------------------
# A resume compares a bundle as the run would write it
# ---------------------------------------------------------------------------


class TestAResumeComparesTheBundleItWouldWrite:
    def _first(self, tmp_path, *, max_usd: float):
        from mnp_core.infra.costs import CostTracker

        path = tmp_path / ".work" / "story_state.json"
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r")],
                "ch_02": [distinct("b", bell=True), distinct("s")],
            },
            ledger={
                "ch_01": [states(appearance_changes=[change("0002")])],
                "ch_02": [closes("what it wants", "0014")],
            },
        )
        first = build(prov, costs=CostTracker(max_usd=max_usd), state_path=path).run("p")
        write_story(tmp_path, first, plan(), premise="p", generator="g", models={})
        return path

    def _resume(self, path):
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r")],
                "ch_02": [distinct("s")],
            },
            ledger={
                "ch_01": [states(appearance_changes=[change("0002")])],
                "ch_02": [closes("what it wants", "0014")],
            },
        )
        return build(prov, state_path=path, resume=True).run("p")

    def test_a_bundle_with_looks_is_not_read_as_edited(self, tmp_path) -> None:
        path = self._first(tmp_path, max_usd=0.12)
        assert StoryState.model_validate_json(path.read_text("utf-8")).parts_gated == {}
        result = self._resume(path)
        assert not any("was edited after" in w for w in result.warnings)

    def test_a_bundle_an_older_build_wrote_is_not_read_as_edited(self, tmp_path) -> None:
        """No maps at all: written before they were computed."""
        path = self._first(tmp_path, max_usd=0.12)
        data = json.loads((tmp_path / "script.json").read_text("utf-8"))
        for chapter in data["chapters"]:
            for scene in chapter["scenes"]:
                scene["character_variants"] = {}
        (tmp_path / "script.json").write_text(json.dumps(data), encoding="utf-8")
        result = self._resume(path)
        assert not any("was edited after" in w for w in result.warnings)

    def test_choosing_another_look_by_hand_is_an_edit(self, tmp_path) -> None:
        path = self._first(tmp_path, max_usd=0.12)
        data = json.loads((tmp_path / "script.json").read_text("utf-8"))
        data["chapters"][1]["scenes"][0]["character_variants"]["noh_kiyan"] = "v1"
        (tmp_path / "script.json").write_text(json.dumps(data), encoding="utf-8")
        result = self._resume(path)
        assert any("was edited after" in w for w in result.warnings)


# ---------------------------------------------------------------------------
# What the operator sees
# ---------------------------------------------------------------------------


class TestShowCast:
    def test_the_cast_lists_every_look_in_both_renderings(self, tmp_path) -> None:
        from typer.testing import CliRunner

        from mnp_story.cli import app

        _, result = TestARunIntroducesThem()._run()
        write_story(tmp_path, result, make_plan(), premise="p", generator="g", models={})
        cli = CliRunner()
        shown = cli.invoke(app, ["show", str(tmp_path), "--what", "cast", "--json"])
        assert shown.exit_code == 0, shown.output
        cast = {c["character_id"]: c for c in json.loads(shown.stdout)["cast"]}
        assert [
            (v["variant_id"], v["from_chapter"]) for v in cast["noh_kiyan"]["variants"]
        ] == [
            ("v1", "ch_01"),
            ("v2", "ch_01"),
        ]
        assert cast["noh_kiyan"]["variants"][1]["appearance_delta"] == SCAR
        assert [v["variant_id"] for v in cast["seo_danbi"]["variants"]] == ["v1"]

        human = cli.invoke(app, ["show", str(tmp_path), "--what", "cast"])
        assert human.exit_code == 0, human.output
        flat = " ".join(human.stdout.split())
        assert f"v2 from ch_01 ({SCAR})" in flat

    def test_an_outline_for_review_has_no_looks_yet(self, tmp_path) -> None:
        from typer.testing import CliRunner

        from mnp_story.cli import app

        _, result = TestARunIntroducesThem()._run()
        write_story(tmp_path, result, make_plan(), premise="p", generator="g", models={})
        (tmp_path / "script.json").unlink()
        (tmp_path / "bundle.json").unlink()
        shown = CliRunner().invoke(app, ["show", str(tmp_path), "--what", "cast", "--json"])
        assert shown.exit_code == 0, shown.output
        assert all(c["variants"] == [] for c in json.loads(shown.stdout)["cast"])


class TestTheAuditWindsLooksBack:
    """`mnp-story audit` checks a chapter against the record as it stood
    before it; a look from a later chapter shown to it is a contradiction the
    prose does not contain."""

    def test_a_later_look_is_not_shown_to_an_earlier_chapter(self, bible) -> None:
        from mnp_story.recheck import _record_before

        chapters = story_chapters(3)
        script = build_script(bible, make_plan(), chapters, bundle_id="looks")
        ledger = record(
            ("Noh Kiyan", look("v2", "ch_01", "0003", appearance_delta=SCAR)),
            ("Noh Kiyan", look("v3", "ch_03", "0025", GREYED, appearance_delta=GREY)),
        )
        ledger.through_chapter = "ch_03"
        text = _record_before(ledger, chapters[1], script)
        assert f"{SCAR} (ch_01)" in text
        assert GREY not in text

    def test_the_refolded_record_is_used_when_there_is_one(self, bible) -> None:
        from mnp_story.recheck import _record_before

        chapters = story_chapters(3)
        script = build_script(bible, make_plan(), chapters, bundle_id="looks")
        ledger = record(("Noh Kiyan", look("v2", "ch_01", "0003", appearance_delta="stale")))
        ledger.through_chapter = "ch_03"
        states = record(("Noh Kiyan", look("v2", "ch_01", "0003", appearance_delta=SCAR)))
        text = _record_before(ledger, chapters[1], script, states=states)
        assert SCAR in text and "stale" not in text
