"""`script.json` — the contract between mnp-story and mnp-produce.

PRD section 4.5 and Appendix A. This module is the single definition of that
contract. If mnp-produce needs a field that is not here, the fix is to extend
this model, never to reach into `story_bible.json`.

Validation is split deliberately:

  * Structural integrity is enforced here and is fatal. Duplicate scene ids,
    dangling character references, and variants used before their first
    chapter all produce assets that are silently wrong, so they must not reach
    production.
  * Stylistic targets (the 30-45 word range, pacing variance, repetition) are
    NOT enforced here. They belong to the quality gates in mnp_story.gates,
    which report and can regenerate. Making them fatal at parse time would
    mean a hand edit that adds one word to one scene refuses to load, and
    hand-editing is a first-class workflow (PRD 4.5).
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCENE_ID_RE = re.compile(r"^[0-9]{4}[a-z]?$")
CHAPTER_ID_RE = re.compile(r"^ch_[0-9]{2,3}$")
ARC_ID_RE = re.compile(r"^arc_[0-9]{1,2}$")
CHARACTER_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
VARIANT_ID_RE = re.compile(r"^v[0-9]{1,2}$")

SCHEMA_VERSION = 1

CharacterId = Annotated[str, Field(pattern=CHARACTER_ID_RE.pattern)]
VariantId = Annotated[str, Field(pattern=VARIANT_ID_RE.pattern)]
ChapterId = Annotated[str, Field(pattern=CHAPTER_ID_RE.pattern)]
SceneId = Annotated[str, Field(pattern=SCENE_ID_RE.pattern)]

Tier = Literal["principal", "recurring", "minor"]
Role = Literal["protagonist", "ally", "rival", "antagonist", "supporting"]
Emphasis = Literal["hook", "build", "climax", "resolution"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Plan(_Strict):
    """Duration arithmetic carried across the boundary. PRD section 3.4."""

    target_duration_s: int = Field(ge=600, le=21600)
    words_per_minute: int = Field(ge=100, le=200)
    chapter_count: int = Field(ge=2, le=40)
    total_scenes: int = Field(ge=20, le=2000)
    # Deliberately unbounded above 0. Scale is already pinned by
    # target_duration_s and total_scenes; a separate word floor here would be
    # redundant with those and inconsistent with them (20 scenes at the 30-45
    # word target is ~760 words). Whether the word count actually projects to
    # the planned runtime is the duration gate's job, not the schema's.
    total_words: int = Field(ge=1)
    estimated_narration_s: float = Field(ge=1)
    assembly_overhead_s: float = 0.0
    estimated_final_s: float = Field(ge=60)


class Style(_Strict):
    """Everything mnp-produce needs about look and voice.

    This block exists so that no production code path opens `story_bible.json`.
    """

    visual_identity: str = Field(min_length=10, max_length=700)
    genre_tags: list[str] = Field(default_factory=list, max_length=8)
    narration_voice: str | None = Field(default=None, max_length=800)


class Variant(_Strict):
    """A later visual state of the same character, effective from a chapter."""

    variant_id: VariantId
    from_chapter: ChapterId
    appearance: str = Field(min_length=20, max_length=900)
    appearance_delta: str | None = Field(default=None, max_length=200)
    identity_cue: str | None = Field(default=None, min_length=3, max_length=250)


class Character(_Strict):
    character_id: CharacterId
    name: str = Field(min_length=2, max_length=120)
    tier: Tier
    appearance: str = Field(min_length=20, max_length=900)
    identity_cue: str = Field(min_length=3, max_length=250)
    role: Role | None = None
    variants: list[Variant] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def _variants_are_unique_and_ordered(self) -> Character:
        ids = [v.variant_id for v in self.variants]
        if len(ids) != len(set(ids)):
            raise ValueError(f"{self.character_id}: duplicate variant_id in {ids}")
        return self

    def variants_at(self, chapter_id: str) -> list[Variant]:
        """The looks a scene in `chapter_id` may select, in story order: every
        variant begun at or before that chapter. The one rule for it —
        `Script` refuses a scene that selects any other, and `variant_for` is
        the last of these — so an editor offering looks offers exactly what
        the contract accepts."""
        return [
            v
            for v in sorted(self.variants, key=lambda v: v.from_chapter)
            if v.from_chapter <= chapter_id
        ]

    def variant_for(self, chapter_id: str) -> Variant | None:
        """The variant active at `chapter_id`, or None if the base appearance applies."""
        active = self.variants_at(chapter_id)
        return active[-1] if active else None

    def appearance_at(self, chapter_id: str) -> str:
        v = self.variant_for(chapter_id)
        return v.appearance if v else self.appearance

    def cue_at(self, chapter_id: str) -> str:
        v = self.variant_for(chapter_id)
        return (v.identity_cue if v and v.identity_cue else None) or self.identity_cue


class Scene(_Strict):
    scene_id: SceneId
    narration: str = Field(min_length=10, max_length=600)
    image_prompt: str = Field(min_length=20, max_length=500)
    characters_in_scene: list[CharacterId] = Field(default_factory=list, max_length=4)
    character_variants: dict[CharacterId, VariantId] = Field(default_factory=dict)
    beat_index: int = Field(default=0, ge=0)
    duration_hint_s: float | None = Field(default=None, ge=0.5, le=60)
    emphasis: Emphasis | None = None

    @property
    def word_count(self) -> int:
        return len(self.narration.split())


class Chapter(_Strict):
    chapter_id: ChapterId
    title: str = Field(min_length=3, max_length=200)
    scenes: list[Scene] = Field(min_length=5, max_length=120)
    arc_id: str | None = Field(default=None, pattern=ARC_ID_RE.pattern)
    cliffhanger: str | None = Field(default=None, max_length=400)

    @model_validator(mode="after")
    def _scene_ids_unique_within_chapter(self) -> Chapter:
        ids = [s.scene_id for s in self.scenes]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"{self.chapter_id}: duplicate scene_id {sorted(dupes)}")
        return self

    @property
    def word_count(self) -> int:
        return sum(s.word_count for s in self.scenes)


class Script(_Strict):
    """The full contract document."""

    schema_version: Literal[1] = SCHEMA_VERSION
    bundle_id: str = Field(min_length=3, max_length=80)
    title: str = Field(min_length=10, max_length=100)
    plan: Plan
    style: Style
    characters: list[Character] = Field(min_length=1, max_length=60)
    chapters: list[Chapter] = Field(min_length=2, max_length=40)
    premise: str | None = Field(
        default=None,
        max_length=500,
        description="Provenance only. Production must not depend on it.",
    )

    # ---- derived accessors -------------------------------------------------

    @property
    def scenes(self) -> list[Scene]:
        return [s for c in self.chapters for s in c.scenes]

    @property
    def total_words(self) -> int:
        return sum(c.word_count for c in self.chapters)

    def character(self, character_id: str) -> Character:
        for c in self.characters:
            if c.character_id == character_id:
                return c
        raise KeyError(character_id)

    def chapter_of(self, scene_id: str) -> Chapter:
        for c in self.chapters:
            if any(s.scene_id == scene_id for s in c.scenes):
                return c
        raise KeyError(scene_id)

    # ---- structural validators (fatal) -------------------------------------

    @model_validator(mode="after")
    def _chapter_ids_unique_and_ordered(self) -> Script:
        ids = [c.chapter_id for c in self.chapters]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate chapter_id in {ids}")
        if ids != sorted(ids):
            raise ValueError(f"chapters are not in ascending chapter_id order: {ids}")
        return self

    @model_validator(mode="after")
    def _scene_ids_globally_unique(self) -> Script:
        """Scene ids identify, they do not index.

        Ids are allocated once and never reassigned (PRD 5.3), so they are
        checked for uniqueness but deliberately NOT for contiguity: deleting a
        scene leaves a permanent gap and inserting one adds a letter suffix.
        Requiring contiguity here would force a renumber on every hand edit and
        cascade-invalidate every downstream asset.
        """
        seen: dict[str, str] = {}
        for chapter in self.chapters:
            for scene in chapter.scenes:
                if scene.scene_id in seen:
                    raise ValueError(
                        f"scene_id {scene.scene_id} appears in both "
                        f"{seen[scene.scene_id]} and {chapter.chapter_id}"
                    )
                seen[scene.scene_id] = chapter.chapter_id
        return self

    @model_validator(mode="after")
    def _character_ids_unique(self) -> Script:
        ids = [c.character_id for c in self.characters]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate character_id in {ids}")
        return self

    @model_validator(mode="after")
    def _scene_character_references_resolve(self) -> Script:
        known = {c.character_id for c in self.characters}
        problems: list[str] = []
        for chapter in self.chapters:
            for scene in chapter.scenes:
                for cid in scene.characters_in_scene:
                    if cid not in known:
                        problems.append(f"scene {scene.scene_id}: unknown character {cid!r}")
                for cid in scene.character_variants:
                    if cid not in known:
                        problems.append(
                            f"scene {scene.scene_id}: variant maps unknown character {cid!r}"
                        )
                    elif cid not in scene.characters_in_scene:
                        problems.append(
                            f"scene {scene.scene_id}: variant set for {cid!r}, "
                            "who is not in characters_in_scene"
                        )
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @model_validator(mode="after")
    def _variants_are_active_when_used(self) -> Script:
        """A scene may not select a variant that has not started yet.

        Conditioning a chapter-3 image on a chapter-7 reference sheet produces
        a character who visually time-travels, and nothing downstream would
        notice.
        """
        problems: list[str] = []
        for chapter in self.chapters:
            for scene in chapter.scenes:
                for cid, vid in scene.character_variants.items():
                    try:
                        character = self.character(cid)
                    except KeyError:
                        continue  # already reported above
                    match = next((v for v in character.variants if v.variant_id == vid), None)
                    if match is None:
                        problems.append(f"scene {scene.scene_id}: {cid} has no variant {vid!r}")
                    elif match not in character.variants_at(chapter.chapter_id):
                        problems.append(
                            f"scene {scene.scene_id} (in {chapter.chapter_id}): "
                            f"{cid} variant {vid} only starts at {match.from_chapter}"
                        )
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @model_validator(mode="after")
    def _plan_matches_content(self) -> Script:
        """The declared plan must describe the document it is attached to."""
        actual_chapters = len(self.chapters)
        actual_scenes = len(self.scenes)
        if self.plan.chapter_count != actual_chapters:
            raise ValueError(
                f"plan.chapter_count={self.plan.chapter_count} but "
                f"{actual_chapters} chapters are present"
            )
        if self.plan.total_scenes != actual_scenes:
            raise ValueError(
                f"plan.total_scenes={self.plan.total_scenes} but "
                f"{actual_scenes} scenes are present"
            )
        return self
