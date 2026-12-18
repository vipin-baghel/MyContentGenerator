"""Structural validation of the contract. PRD section 4.5, Appendix A.

These are the failures that produce silently-wrong assets rather than loud
errors, so every one of them must be fatal at parse time.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from tests.conftest import APPEARANCE, APPEARANCE_ALT, make_scene, make_script

from mnp_core.models.script import Chapter, Character, Script


def test_valid_script_round_trips(script: Script) -> None:
    again = Script.model_validate_json(script.model_dump_json())
    assert again == script


def test_scene_ids_may_have_gaps() -> None:
    """Deleting a scene leaves a permanent gap, and that is correct.

    Requiring contiguity would force a renumber on every hand edit and
    cascade-invalidate every downstream asset (PRD 5.3).
    """
    chapter = Chapter(
        chapter_id="ch_01",
        title="Gapped",
        scenes=[make_scene(sid) for sid in ("0001", "0002", "0007", "0011", "0012")],
    )
    assert len(chapter.scenes) == 5


def test_scene_ids_may_carry_letter_suffixes() -> None:
    """An inserted scene gets 0097a rather than renumbering everything after it."""
    chapter = Chapter(
        chapter_id="ch_01",
        title="Inserted",
        scenes=[make_scene(sid) for sid in ("0097", "0097a", "0097b", "0098", "0099")],
    )
    assert [s.scene_id for s in chapter.scenes][1] == "0097a"


def test_duplicate_scene_id_across_chapters_is_fatal() -> None:
    with pytest.raises(ValidationError, match="appears in both"):
        make_script(chapter_overrides={2: {"first_scene": 1}})


def test_dangling_character_reference_is_fatal() -> None:
    bad = make_script()
    payload = bad.model_dump(mode="json")
    payload["chapters"][0]["scenes"][0]["characters_in_scene"] = ["nobody_here"]
    with pytest.raises(ValidationError, match="unknown character"):
        Script.model_validate(payload)


def test_variant_map_for_absent_character_is_fatal() -> None:
    payload = make_script().model_dump(mode="json")
    payload["chapters"][0]["scenes"][0]["character_variants"] = {"seo_danbi": "v2"}
    with pytest.raises(ValidationError, match="not in characters_in_scene"):
        Script.model_validate(payload)


def test_variant_used_before_its_first_chapter_is_fatal(variant_character) -> None:
    """A chapter-1 image conditioned on a chapter-3 sheet time-travels."""
    payload = make_script(characters=[variant_character]).model_dump(mode="json")
    scene = payload["chapters"][0]["scenes"][0]
    scene["characters_in_scene"] = ["noh_kiyan"]
    scene["character_variants"] = {"noh_kiyan": "v2"}
    with pytest.raises(ValidationError, match="only starts at ch_03"):
        Script.model_validate(payload)


def test_variant_used_after_its_first_chapter_is_fine(variant_character) -> None:
    payload = make_script(characters=[variant_character]).model_dump(mode="json")
    scene = payload["chapters"][2]["scenes"][0]
    scene["characters_in_scene"] = ["noh_kiyan"]
    scene["character_variants"] = {"noh_kiyan": "v2"}
    assert Script.model_validate(payload).chapters[2].scenes[0].character_variants


def test_unknown_variant_id_is_fatal(variant_character) -> None:
    payload = make_script(characters=[variant_character]).model_dump(mode="json")
    scene = payload["chapters"][2]["scenes"][0]
    scene["characters_in_scene"] = ["noh_kiyan"]
    scene["character_variants"] = {"noh_kiyan": "v9"}
    with pytest.raises(ValidationError, match="has no variant"):
        Script.model_validate(payload)


def test_plan_must_describe_the_document() -> None:
    payload = make_script().model_dump(mode="json")
    payload["plan"]["total_scenes"] = 999
    with pytest.raises(ValidationError, match="total_scenes"):
        Script.model_validate(payload)


def test_chapters_must_be_in_order() -> None:
    payload = make_script().model_dump(mode="json")
    payload["chapters"].reverse()
    with pytest.raises(ValidationError, match="ascending chapter_id order"):
        Script.model_validate(payload)


def test_extra_fields_are_rejected() -> None:
    """A typo'd key must not be silently ignored on a contract document."""
    payload = make_script().model_dump(mode="json")
    payload["chapters"][0]["scenes"][0]["narrration"] = "typo"
    with pytest.raises(ValidationError):
        Script.model_validate(payload)


def test_word_count_outside_the_target_is_not_fatal() -> None:
    """Stylistic targets belong to the gates, not to parsing.

    Hand-editing is a first-class workflow; adding a word to a scene must not
    make the bundle refuse to load.
    """
    payload = make_script().model_dump(mode="json")
    payload["chapters"][0]["scenes"][0]["narration"] = "Three words only."
    payload["plan"]["total_words"] = 1000
    Script.model_validate(payload)  # must not raise


class TestVariantResolution:
    def test_base_appearance_before_any_variant(self, variant_character: Character) -> None:
        assert variant_character.appearance_at("ch_01") == APPEARANCE

    def test_variant_appearance_from_its_chapter(self, variant_character: Character) -> None:
        assert variant_character.appearance_at("ch_03") == APPEARANCE_ALT
        assert variant_character.appearance_at("ch_09") == APPEARANCE_ALT

    def test_cue_falls_back_to_the_base(self, variant_character: Character) -> None:
        assert "Noh Kiyan" in variant_character.cue_at("ch_05")
