"""Story-side models must not permit values the contract will reject.

Written after a live run got all the way through a paid chapter call and then
died in `assemble_chapter`, because `ChapterPlan.cliffhanger` allowed 700
characters and `Chapter.cliffhanger` allowed 200.

That failure mode is the worst shape available: the overrun happens at
assembly, *after* the model has been paid and *outside* the repair loop, so
nothing can fix it and the work is lost. Keeping the story-side bound at or
below the contract bound moves the failure back into the draft, where the
repair round-trip handles it for the price of one extra call.

Three mismatches beyond the one that bit were latent when this was written.
Checking them by hand each time a field moves is exactly the kind of thing
that stops happening; hence a test.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from mnp_core.models.script import Chapter, Character, Scene, Script, Style, Variant
from mnp_story.models import (
    AppearanceChange,
    BibleCharacter,
    ChapterPlan,
    DraftChapter,
    DraftScene,
    StoryBible,
    World,
)

#: (story model, story field) -> (contract model, contract field).
#: Every story-side value copied verbatim into the contract during assembly.
COPIED_FIELDS = [
    (ChapterPlan, "title", Chapter, "title"),
    (ChapterPlan, "cliffhanger", Chapter, "cliffhanger"),
    (DraftScene, "narration", Scene, "narration"),
    (DraftScene, "image_prompt", Scene, "image_prompt"),
    # A count, not a length: the draft's scenes become the chapter's.
    (DraftChapter, "scenes", Chapter, "scenes"),
    (BibleCharacter, "name", Character, "name"),
    (BibleCharacter, "appearance", Character, "appearance"),
    # identity_cue is deliberately absent: it is derived by
    # StoryBible.finalise when the model leaves it blank, so it is not a
    # verbatim copy. Covered by test_derived_cue_meets_the_contract_floor.
    #
    # The bible's copies into the script's header and `style` block. The
    # title was missing, at 200 with no floor against the contract's 10-100,
    # and failed at the first `Script` built — after every chapter was paid.
    (StoryBible, "title", Script, "title"),
    (StoryBible, "narration_voice", Style, "narration_voice"),
    (World, "visual_identity", Style, "visual_identity"),
    # A change of look the ledger extracts becomes a `Variant` (PRD 8.3).
    # Its cue is absent for the bible's reason: blank or short, the previous
    # look's stands (test_a_short_look_cue_is_never_copied).
    (AppearanceChange, "appearance", Variant, "appearance"),
    (AppearanceChange, "appearance_delta", Variant, "appearance_delta"),
]


def _bound(model: type[BaseModel], field: str, which: str) -> int | None:
    for meta in model.model_fields[field].metadata:
        limit = getattr(meta, which, None)
        if limit is not None:
            return limit
    return None


def _max_length(model: type[BaseModel], field: str) -> int | None:
    return _bound(model, field, "max_length")


@pytest.mark.parametrize(
    ("source", "source_field", "target", "target_field"),
    COPIED_FIELDS,
    ids=[f"{s.__name__}.{sf}" for s, sf, _, _ in COPIED_FIELDS],
)
def test_story_bound_does_not_exceed_contract_bound(
    source: type[BaseModel], source_field: str, target: type[BaseModel], target_field: str
) -> None:
    story = _max_length(source, source_field)
    contract = _max_length(target, target_field)

    assert story is not None, f"{source.__name__}.{source_field} has no max_length"
    assert contract is not None, f"{target.__name__}.{target_field} has no max_length"
    assert story <= contract, (
        f"{source.__name__}.{source_field} allows {story} characters but "
        f"{target.__name__}.{target_field} allows only {contract}. A value "
        "between the two passes generation and then dies in assembly, after "
        "the model has been paid and outside the repair loop."
    )


@pytest.mark.parametrize(
    ("source", "source_field", "target", "target_field"),
    COPIED_FIELDS,
    ids=[f"{s.__name__}.{sf}" for s, sf, _, _ in COPIED_FIELDS],
)
def test_story_floor_is_at_least_the_contract_floor(
    source: type[BaseModel], source_field: str, target: type[BaseModel], target_field: str
) -> None:
    """The same trap in the other direction.

    `Character.appearance` once required 120 characters while the story side
    required none. A short appearance would pass every generation pass and
    then fail at bundle-write time, with the whole story already paid for.
    """
    story = _bound(source, source_field, "min_length") or 0
    contract = _bound(target, target_field, "min_length") or 0
    assert story >= contract, (
        f"{source.__name__}.{source_field} accepts values as short as {story} "
        f"but {target.__name__}.{target_field} requires {contract}. The gap "
        "fails at assembly, after every pass has been paid for."
    )


def test_every_copied_field_exists() -> None:
    """Guards the map itself: a renamed field must not silently stop being checked."""
    for source, source_field, target, target_field in COPIED_FIELDS:
        assert source_field in source.model_fields, f"{source.__name__}.{source_field}"
        assert target_field in target.model_fields, f"{target.__name__}.{target_field}"


def test_the_bug_that_prompted_this_is_fixed() -> None:
    """A 400-character cliffhanger must survive the whole path."""
    text = "x" * 400
    plan = ChapterPlan(
        title="A Chapter",
        summary="Something happens.",
        beats=["a", "b", "c"],
        cliffhanger=text,
        tier_at_chapter="E",
    )
    chapter = Chapter(
        chapter_id="ch_01",
        title=plan.title,
        cliffhanger=plan.cliffhanger,
        scenes=[
            Scene(
                scene_id=f"{i:04d}",
                narration="The gate behind them turned red and stayed that way.",
                image_prompt="a lone figure at a sealing gate, rain, low angle",
            )
            for i in range(1, 6)
        ],
    )
    assert chapter.cliffhanger == text


def test_derived_cue_meets_the_contract_floor() -> None:
    """`identity_cue` is filled in, not copied, so it gets its own check.

    `finalise` must always produce something the contract accepts, including
    when the model returns nothing at all.
    """
    from tests.test_bible import bible_payload

    from mnp_story.models import StoryBible

    payload = bible_payload()
    payload["characters"][0]["identity_cue"] = ""
    bible = StoryBible.model_validate(payload).finalise()

    floor = _bound(Character, "identity_cue", "min_length") or 0
    for character in bible.characters:
        assert len(character.identity_cue) >= floor
        Character(
            character_id=character.character_id,
            name=character.name,
            tier=character.tier,
            appearance=character.appearance,
            identity_cue=character.identity_cue,
        )


def test_a_short_look_cue_is_never_copied() -> None:
    """A change of look's cue under the contract's floor keeps the previous
    look's, so no variant carries one the contract refuses."""
    from tests.test_bible import bible_payload

    from mnp_story.appearance import contract_cast
    from mnp_story.ledger import Ledger

    bible = StoryBible.model_validate(bible_payload()).finalise()
    ledger = Ledger()
    chapter = Chapter(
        chapter_id="ch_02",
        title="A Chapter",
        scenes=[
            Scene(
                scene_id=f"{i:04d}",
                narration="The gate behind them turned red and stayed that way.",
                image_prompt="a lone figure at a sealing gate, rain, low angle",
            )
            for i in range(1, 6)
        ],
    )
    change = AppearanceChange(
        name=bible.characters[0].name,
        scene_id="0002",
        appearance_delta="a scar",
        appearance="x" * (_bound(Variant, "appearance", "min_length") or 0),
        identity_cue="NK",
    )
    ledger._record_looks([change], chapter, {})
    (_, later) = contract_cast(bible, ledger)[0].variants
    assert later.identity_cue is None


def test_a_short_cue_is_derived_like_a_blank_one() -> None:
    """A two-character cue passed the bible and failed the contract's floor."""
    from tests.test_bible import bible_payload

    payload = bible_payload()
    payload["characters"][0]["identity_cue"] = "NK"
    bible = StoryBible.model_validate(payload).finalise()
    floor = _bound(Character, "identity_cue", "min_length")
    assert len(bible.characters[0].identity_cue) >= floor


# ---------------------------------------------------------------------------
# Every story-side value at its own bound
# ---------------------------------------------------------------------------


def _at(model: type[BaseModel], payload: dict, which: str) -> dict:
    """`payload` with every plain string field of `model` at its own bound.

    Recurses into nested models and lists of them. `which` is "max_length" or
    "min_length"; a string with no floor goes to the empty string.
    """
    out = dict(payload)
    for name, info in model.model_fields.items():
        value = out.get(name)
        nested = _model_of(info.annotation)
        if info.annotation is str and isinstance(value, str):
            bound = _bound(model, name, which)
            if bound is not None or which == "min_length":
                out[name] = "x" * (bound or 0)
        elif nested and isinstance(value, dict):
            out[name] = _at(nested, value, which)
        elif nested and isinstance(value, list):
            out[name] = [_at(nested, v, which) for v in value]
    return out


def _model_of(annotation) -> type[BaseModel] | None:
    from typing import get_args

    for candidate in (annotation, *get_args(annotation)):
        if isinstance(candidate, type) and issubclass(candidate, BaseModel):
            return candidate
    return None


def _bible_at(which: str) -> StoryBible:
    from tests.test_bible import APPEARANCE, bible_payload

    from mnp_story.models import MAX_CAST

    payload = bible_payload()
    if which == "max_length":
        payload["characters"] = [
            {
                "name": "n",
                "role": "protagonist" if i == 0 else "ally",
                "appearance": APPEARANCE,
                "want": "w",
                "flaw": "f",
            }
            for i in range(MAX_CAST)
        ]
    payload = _at(StoryBible, payload, which)
    # Distinct at full length, so the slugs and the resolver stay distinct.
    longest = _bound(BibleCharacter, "name", which) or 0
    for i, character in enumerate(payload["characters"]):
        character["name"] = chr(ord("a") + i) * longest
    return StoryBible.model_validate(payload).finalise()


def _chapters_at(which: str, bible: StoryBible) -> list[Chapter]:
    from mnp_story.chapters import assemble_chapter

    def at(model: type[BaseModel], field: str) -> int:
        return _bound(model, field, which) or 0

    longest = which == "max_length"
    scene = {
        "narration": "n" * at(DraftScene, "narration"),
        "image_prompt": "p" * at(DraftScene, "image_prompt"),
        "characters_present": [c.name for c in bible.characters] if longest else [],
    }
    chapters, number = [], 1
    # Enough chapters to clear the script's twenty-scene floor.
    for index in range(1, (2 if longest else 4) + 1):
        plan = ChapterPlan(
            title="t" * at(ChapterPlan, "title"),
            summary="s",
            beats=["a"],
            cliffhanger="c" * at(ChapterPlan, "cliffhanger"),
            characters_present=[c.name for c in bible.characters],
            tier_at_chapter="E",
        )
        plan.chapter_id, plan.arc_id = f"ch_{index:02d}", "arc_1"
        draft = DraftChapter.model_validate({"scenes": [scene] * at(DraftChapter, "scenes")})
        result = assemble_chapter(draft, bible, plan, number)
        chapters.append(result.chapter)
        number = result.next_scene_number
    return chapters


@pytest.mark.parametrize("which", ["min_length", "max_length"])
def test_every_story_bound_survives_the_contract(which: str) -> None:
    """The bible and drafts at every story-side bound still make a script.

    COPIED_FIELDS checks the fields someone remembered to list, and the title
    was not on it. This builds everything at its own minimum and maximum and
    runs it through the two functions that cross into the contract, so a
    field nobody listed fails here instead of after a run's prose is bought.
    """
    from mnp_story.bundle import build_script
    from mnp_story.duration import plan_duration
    from mnp_story.originality import MAX_PREMISE_CHARS

    bible = _bible_at(which)
    chapters = _chapters_at(which, bible)
    script = build_script(
        bible,
        plan_duration(1200, chapter_target_s=600),
        chapters,
        bundle_id="extremes",
        premise="p" * MAX_PREMISE_CHARS if which == "max_length" else None,
        record=_looks_at(which, bible, chapters),
    )
    Script.model_validate(script.model_dump())


def _looks_at(which: str, bible: StoryBible, chapters: list[Chapter]):
    """A record holding more looks than a bundle carries, each change at its
    own story-side bound, folded in as a run folds them: assembly must choose
    among them, and join the deltas of the looks it skips."""
    from mnp_story.ledger import Ledger
    from mnp_story.models import MAX_VARIANTS

    change = _at(
        AppearanceChange,
        {
            "name": "",
            "scene_id": "",
            "appearance_delta": "",
            "appearance": "",
            "identity_cue": "",
        },
        which,
    )
    ledger = Ledger()
    for character in bible.characters:
        # Past what a bundle holds, so assembly chooses and joins deltas.
        for n in range(MAX_VARIANTS + 3):
            chapter = chapters[min(n, len(chapters) - 1)]
            ledger._record_looks(
                [
                    AppearanceChange.model_validate(
                        {
                            **change,
                            "name": character.name,
                            "scene_id": chapter.scenes[0].scene_id,
                        }
                    )
                ],
                chapter,
                {},
            )
    return ledger
