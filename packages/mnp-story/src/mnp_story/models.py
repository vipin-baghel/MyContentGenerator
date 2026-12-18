"""Story-side models. PRD sections 6.2-6.4.

These are internals, not the contract. `mnp-produce` never reads a bible, an
outline, or a ledger — only `script.json` (`mnp_core.models.script`). Keeping
them here rather than in `mnp_core` is what makes that boundary checkable.

Every model is also the JSON Schema sent to the LLM (see `schemas.py`), so the
constraints below do double duty: they steer generation and then validate it.
That is deliberate — a separate hand-written schema would drift from the model
that parses its output, and the drift would show up as a confusing validation
failure three passes later.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from mnp_core.models.script import Character, Role, Tier, Variant
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _contract_bound(model: type[BaseModel], name: str, bound: str) -> int:
    """One bound of a contract field, read from the contract.

    `duration.field_bound` does the same, and cannot be used here: `duration`
    imports this module. Read rather than copied, so a field copied into
    `script.json` moves with the contract (`test_contract_alignment`).
    """
    for meta in model.model_fields[name].metadata:
        value = getattr(meta, bound, None)
        if value is not None:
            return value
    raise LookupError(f"{model.__name__}.{name} declares no {bound}")


#: Tiers are identifiers, not descriptions. Every later pass echoes these
#: strings back verbatim — the outline puts them in `tier_start`/`tier_end`,
#: and the escalation gate compares them character for character — so a tier
#: written as a sentence is unusable. A real run produced
#: "Surface Pull — a vague gut-deep sense of stronger or weaker, no numbers"
#: as a tier, which failed two passes later against the outline's field length
#: and named the wrong field in the error. Bounded here, where it is created.
MAX_TIER_LABEL = 40

#: The most cast members a blueprint may hold. The prompt asks for two to
#: four; this only catches runaway output, and every list that names cast
#: members is bounded by it, so no crowd frame can fail a paid chapter.
MAX_CAST = 8

#: Marks a field the pipeline fills in. `schemas.json_schema_for` strips these
#: from the prompted schema, so the model is never shown a slot it should not
#: be inventing a value for. Pair it with a `#:` comment saying who does fill
#: it — the marker hides the field, it does not document the intent.
DERIVED = {"derived": True}

#: The opposite: a field the model must always supply, though parsing keeps a
#: default so hand-edited and older bundles still load. Without it the default
#: makes the field optional in the prompted schema, and a model told a field is
#: optional may skip it. At `xhigh` the model inferred these were wanted; at
#: `medium` it followed the schema, and an outline came back with no threads
#: twice — through a repair prompt naming the omission — and killed the run.
ASKED = {"asked": True}


# ---------------------------------------------------------------------------
# Pass 1a — the story bible
# ---------------------------------------------------------------------------


class World(_Strict):
    setting: str = Field(max_length=900)
    #: 8, not 6: the prompt asks for two to four and a measured bible wrote
    #: four, too close to a cap it is never shown (`TestEveryHiddenBound`).
    rules: list[str] = Field(default_factory=list, max_length=8)
    #: Floored at the contract's `Style.visual_identity` minimum: copied
    #: verbatim at bundle write, which is after every paid call.
    visual_identity: str = Field(
        min_length=10,
        max_length=700,
        description=(
            "Palette, light, weather, architecture — a few comma-separated "
            "visual phrases. Copied verbatim into the contract and used to "
            "condition every generated image."
        ),
    )


class PowerSystem(_Strict):
    """The escalation ladder, in machine-checkable form.

    `tiers` being an ordered list is what turns "the stakes should rise" into
    something the escalation gate can verify rather than hope for. It survived
    the shortening for exactly that reason.
    """

    name: str = Field(max_length=150)
    tiers: list[str] = Field(
        max_length=14,
        description="Ordered weakest to strongest. This is the escalation ladder.",
    )
    cost_of_power: str = Field(
        max_length=600,
        description="What advancement costs. A ladder with no price has no tension.",
    )

    @model_validator(mode="after")
    def _tiers_are_short_unique_labels(self) -> PowerSystem:
        if len(self.tiers) != len(set(self.tiers)):
            raise ValueError(f"power_system.tiers has duplicates: {self.tiers}")
        for tier in self.tiers:
            if len(tier) > MAX_TIER_LABEL or "\n" in tier:
                raise ValueError(
                    f"power_system.tiers entry {tier[:60]!r}... is a description, "
                    "not a label. Each tier must be a short name of one to three "
                    f"words, at most {MAX_TIER_LABEL} characters, because later "
                    "passes repeat it verbatim as an identifier. Put the "
                    "explanation in cost_of_power instead."
                )
        return self


class BibleCharacter(_Strict):
    """A cast member.

    `character_id` and `tier` are deliberately absent: the model is bad at
    inventing slugs that satisfy a regex, and a pattern violation costs a whole
    regeneration. Both are derived after parsing (`StoryBible.finalise`), which
    removes an entire class of structured-output failure.
    """

    #: Described because a title in the name is a name the prose drops. A
    #: measured run cast "Guildmistress <given> <surname>"; the chapters
    #: called her by given name and surname, and she went undrawn in the
    #: chapter she dominated. `resolve_character` now matches that short form,
    #: but a name the narration actually says is the one that cannot miss.
    name: str = Field(
        min_length=2,
        max_length=120,
        description="Given name and surname only, no title or rank.",
    )
    role: Role
    appearance: str = Field(
        min_length=20,
        max_length=900,
        description=(
            "Immutable physical traits and signature outfit ONLY: age band, "
            "build, hair colour and style, eye colour, skin tone, clothing. "
            "No pose, action, expression, setting, or lighting — this is "
            "rendered as a neutral reference portrait, not as a scene."
        ),
    )
    identity_cue: str = Field(
        default="",
        max_length=250,
        description="Short form for scene prompts: name plus one or two visual features.",
    )
    want: str = Field(max_length=400, description="What they chase.")
    flaw: str = Field(max_length=400, description="What makes them fail.")

    #: Filled by `StoryBible.finalise`, never by the model.
    character_id: str = ""
    tier: Tier = "recurring"


#: The fewest characters a freshly generated hook may hold (AC9). Ten is far
#: inside any honest sentence; it catches an empty or blank one.
MIN_HOOK_CHARS = 10
_FRESH_KEY = "fresh_bible"
#: The validation context of a bible a model has just written:
#: `StoryBible.model_validate(data, context=FRESH_BIBLE)`. Floors that are
#: new since bibles were first saved hold here and nowhere else, so every
#: stored bible goes on loading.
FRESH_BIBLE: dict[str, bool] = {_FRESH_KEY: True}


class StoryBible(_Strict):
    """The story blueprint. Deliberately small.

    An earlier, larger version of this model could not be satisfied by the
    Claude CLI's structured output: it exhausted its five internal retries and
    returned `error_max_structured_output_retries` after eight turns and three
    minutes. Field count, nesting depth, and constraint count all feed that
    failure, so this model keeps only what a later pass genuinely consumes.

    Note what is *not* here: there is no scripted ending. The trajectory is
    fixed one pass later, by the arc outline, which still pins every arc's
    climax and tier before a word of prose is written.
    """

    schema_version: Literal[1] = 1
    #: The contract's bounds (`Script.title`, 10-100), enforced here where a
    #: repair costs one bible call. At 200 with no floor, a title outside the
    #: contract passed every pass and died building the first `Script` — after
    #: every chapter of the invocation was bought — as a traceback, not an
    #: error (reproduced offline). The description asks for less than the cap
    #: on purpose, because a model told a limit writes up to it.
    title: str = Field(
        min_length=10,
        max_length=100,
        description="20 to 60 characters, carrying the hook.",
    )
    logline: str = Field(max_length=700)
    #: AC9: the bible's hook is populated. With no floor an empty or blank
    #: hook (whitespace is stripped first) validated, and the story's first
    #: scene had nothing to open on; `_hook_is_populated` makes the bible's
    #: repair ask for one. The floor holds only for a freshly generated bible
    #: (`FRESH_BIBLE`): a checkpoint or `story_bible.json` written before it
    #: still loads, or a resume or `show` of that story would raise.
    hook: str = Field(
        max_length=700,
        description=(
            "The cold open. A concrete image or question in one or two "
            "sentences that makes someone keep watching past ten seconds."
        ),
    )
    central_conflict: str = Field(
        max_length=900,
        description="The pressure that keeps generating scenes. Not a summary of events.",
    )
    narration_voice: str = Field(
        max_length=800,
        description=(
            "Register held steady across the whole script: tense, person, "
            "sentence rhythm, and at least one thing to avoid. Injected into "
            "every chapter call."
        ),
    )
    world: World
    power_system: PowerSystem
    characters: list[BibleCharacter] = Field(max_length=MAX_CAST)
    #: Capped at 5 with nothing said about it, and a measured run returned
    #: exactly 5 — one more would have bought a bible repair for a limit no
    #: prompt mentioned.
    tone_guardrails: list[str] = Field(
        default_factory=list,
        max_length=10,
        description="Three to five things the narration must never do.",
    )

    @field_validator("hook")
    @classmethod
    def _hook_is_populated(cls, value: str, info: ValidationInfo) -> str:
        """AC9's floor, for a bible the bible pass has just been sent."""
        fresh = bool(info.context and info.context.get(_FRESH_KEY))
        if fresh and len(value) < MIN_HOOK_CHARS:
            raise ValueError(
                f"the hook is empty or under {MIN_HOOK_CHARS} characters: write the "
                "cold open, a concrete image or question in one or two sentences"
            )
        return value

    @model_validator(mode="after")
    def _at_least_one_character(self) -> StoryBible:
        if not self.characters:
            raise ValueError("bible has no characters")
        return self

    @model_validator(mode="after")
    def _exactly_one_protagonist(self) -> StoryBible:
        leads = [c.name for c in self.characters if c.role == "protagonist"]
        if len(leads) != 1:
            raise ValueError(f"expected exactly one protagonist, found {len(leads)}: {leads}")
        return self

    def finalise(self) -> StoryBible:
        """Derive the fields the model was not asked to invent.

        Slugs and cast tiers are mechanical. Asking a model for a regex-shaped
        id risks a failed generation for no benefit. The tier set here is the
        plan's: when a tier holds more than its cap, `generate` demotes the
        least-seen members by their scene appearances before the bundle is
        written (`gates.plan_demotions`), and promotes one seen in a large
        share of the scenes (`gates.plan_promotions`, PRD 6.8 gate 10).
        """
        used: set[str] = set()
        for character in self.characters:
            character.character_id = _unique_slug(character.name, used)
            used.add(character.character_id)
            character.tier = (
                "principal" if character.role in ("protagonist", "antagonist") else "recurring"
            )
            # Below the contract's floor counts as blank: a two-character
            # cue would pass here and fail at bundle write.
            if len(character.identity_cue.strip()) < MIN_CUE:
                character.identity_cue = _derive_cue(character)
        return self

    @property
    def protagonist(self) -> BibleCharacter:
        return next(c for c in self.characters if c.role == "protagonist")

    def proper_nouns(self) -> list[str]:
        """Every invented name, for the originality name gate (PRD 6.2.1)."""
        names = [self.title, self.power_system.name]
        names += [c.name for c in self.characters]
        names += self.power_system.tiers
        return [n for n in names if n]

    def running_text(self) -> list[str]:
        """The prose the bible writes, for the name gate (PRD 6.2.1 layer 3).

        Places and artefacts have no field of their own: they are named here,
        in the logline, hook, conflict, setting, rules, the cost of power and
        the cast's descriptions, and searched as running text. Style strings
        (`visual_identity`, `narration_voice`) and `tone_guardrails` are not
        — the name gate is deliberately not applied to style (PRD 6.2.1).
        """
        texts = [self.logline, self.hook, self.central_conflict, self.world.setting]
        texts += self.world.rules
        texts.append(self.power_system.cost_of_power)
        for c in self.characters:
            texts += [c.appearance, c.identity_cue, c.want, c.flaw]
        return [t for t in texts if t]


def _unique_slug(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", name.casefold()).strip("_")[:32] or "character"
    if not base[0].isalpha():
        base = f"c_{base}"[:32]
    candidate, n = base, 2
    while candidate in taken:
        suffix = f"_{n}"
        candidate = base[: 32 - len(suffix)] + suffix
        n += 1
    return candidate


#: `Character.identity_cue`'s floor in the contract.
MIN_CUE = 3


def _derive_cue(character: BibleCharacter) -> str:
    """Fallback identity cue: the name plus the first visual clause."""
    first = character.appearance.split(",")[0].strip()
    return f"{character.name}, {first}"[:120] if first else character.name


# ---------------------------------------------------------------------------
# Pass 1a' — originality audit
# ---------------------------------------------------------------------------

OverlapType = Literal["none", "tropes_only", "structural", "specific_expression"]


class OriginalityVerdict(_Strict):
    """The audit's finding. `overlap_type` is the field that drives behaviour;
    the prose fields are for the operator's report and are bounded loosely."""

    overlap_type: OverlapType
    risk: Literal["low", "medium", "high"]
    verdict: str = Field(default="", max_length=600, description="One-line judgement.")
    closest_known_work: str = Field(
        default="",
        max_length=400,
        description="The title of the closest known work only, or empty.",
    )
    specific_overlaps: list[str] = Field(default_factory=list, max_length=10)

    @property
    def is_blocking(self) -> bool:
        return self.overlap_type == "specific_expression"

    @property
    def is_warning(self) -> bool:
        return self.overlap_type == "structural"


# ---------------------------------------------------------------------------
# Pass 1b — arc outline
# ---------------------------------------------------------------------------


class Arc(_Strict):
    """One movement of the story.

    `arc_id` is absent for the same reason `character_id` is absent from
    BibleCharacter: a regex-shaped identifier is something the pipeline can
    derive for free and the model can only get wrong. `Outline.finalise`
    assigns it by position.

    Thread bookkeeping is absent too. It lives once, in `thread_registry`,
    keyed by arc position. Holding it in both places gave the model two ways
    to name the same thread and no way to reconcile a mismatch.
    """

    title: str = Field(max_length=200)
    goal: str = Field(max_length=400)
    antagonist: str = Field(max_length=250)
    #: 500, not 400: a measured outline wrote 254, which is too close to a
    #: cap the model is never shown (`test_schemas.TestEveryHiddenBound`).
    escalation: str = Field(max_length=500)
    climax: str = Field(max_length=500)
    payoff: str = Field(max_length=400)
    tier_start: str = Field(max_length=80)
    tier_end: str = Field(max_length=80)
    stakes_start: int = Field(ge=1, le=10, description="On a scale of 1 to 10.")
    stakes_end: int = Field(ge=1, le=10, description="On a scale of 1 to 10.")
    chapter_count: int = Field(ge=1, le=8, description="From 1 to 8 chapters in this arc.")

    #: Filled by `Outline.finalise`, never by the model.
    arc_id: str = ""

    @model_validator(mode="after")
    def _stakes_rise(self) -> Arc:
        if self.stakes_end <= self.stakes_start:
            raise ValueError(
                f"{self.arc_id}: stakes_end ({self.stakes_end}) must exceed "
                f"stakes_start ({self.stakes_start}); an arc that does not raise "
                "the stakes is where viewers leave"
            )
        return self


class ThreadRegistryEntry(_Strict):
    """An open question the story owes the viewer an answer to.

    Arc references are given as 1-based positions rather than `arc_N` strings.
    An integer the model cannot misformat beats a pattern it can.
    """

    label: str = Field(max_length=120, description="Short name, e.g. 'what the system wants'.")
    question: str = Field(max_length=400, description="The question left open.")
    importance: Literal["major", "minor"]
    opened_in_arc: int = Field(ge=1, le=12, description="Arc position, counting from 1.")
    must_close_by_arc: int = Field(ge=1, le=12, description="Arc position, counting from 1.")

    #: Derived from `label` by `Outline.finalise`.
    thread_id: str = ""


class Outline(_Strict):
    arcs: list[Arc] = Field(max_length=12)
    thread_registry: list[ThreadRegistryEntry] = Field(
        default_factory=list,
        max_length=20,
        description="Open questions the story owes the viewer. At least one; "
        "usually three to six, with staggered deadlines.",
        json_schema_extra=ASKED,
    )

    @model_validator(mode="after")
    def _enough_arcs(self) -> Outline:
        if len(self.arcs) < 2:
            raise ValueError("outline needs at least two arcs")
        return self

    def finalise(self) -> Outline:
        """Assign the identifiers the model was not asked to invent."""
        for i, arc in enumerate(self.arcs, start=1):
            arc.arc_id = f"arc_{i}"
        used: set[str] = set()
        for thread in self.thread_registry:
            thread.thread_id = _unique_slug(thread.label or thread.question, used)
            used.add(thread.thread_id)
        return self

    @property
    def arc_ids(self) -> list[str]:
        return [a.arc_id for a in self.arcs]

    @property
    def total_chapters(self) -> int:
        return sum(a.chapter_count for a in self.arcs)

    def arc_id_for(self, position: int) -> str:
        """Map a 1-based arc position to its id, clamped into range."""
        return f"arc_{min(max(position, 1), len(self.arcs))}"

    def threads_due_in(self, arc_id: str) -> list[ThreadRegistryEntry]:
        """Registry entries this arc must answer, by the closure gate's mapping.

        Derived, never asked for: the registry already holds the deadline,
        and neither chapter pass used to be told it — so the prose was asked
        not to resolve "a thread the outline assigns to a later arc" without
        ever seeing the assignment.
        """
        return [
            t for t in self.thread_registry if self.arc_id_for(t.must_close_by_arc) == arc_id
        ]

    def threads_opening_in(self, arc_id: str) -> list[ThreadRegistryEntry]:
        return [t for t in self.thread_registry if self.arc_id_for(t.opened_in_arc) == arc_id]

    def assign_parts(self, parts: int) -> list[list[Arc]]:
        """Split the arcs into parts, cutting only on arc boundaries.

        A part is a video, and a video that stops in the middle of an arc
        stops in the middle of a thought. Arc payoffs are the story's natural
        act breaks, so every cut lands on one and each part ends on a beat
        that was built to land.

        Chapter counts per part therefore come out slightly uneven, which is
        the right trade: a part running a chapter long is a far smaller
        problem than a part that ends mid-arc. The target is derived from the
        arcs rather than taken as an argument, because a caller passing a
        per-part figure that disagrees with the outline silently produces a
        lopsided split.
        """
        if parts < 1:
            raise ValueError(f"parts must be at least 1, got {parts}")
        if parts == 1:
            return [list(self.arcs)]
        if parts > len(self.arcs):
            raise ValueError(
                f"cannot split {len(self.arcs)} arcs across {parts} parts; each "
                "part needs at least one arc so it can end on a payoff"
            )

        total = self.total_chapters
        buckets: list[list[Arc]] = [[] for _ in range(parts)]
        index = 0
        taken = 0

        for position, arc in enumerate(self.arcs):
            arcs_left = len(self.arcs) - position
            # Cut when this part has reached its share, but never take so many
            # arcs that a later part is left without one.
            ideal = total * (index + 1) / parts
            if index < parts - 1 and taken >= ideal and arcs_left > parts - index - 1:
                index += 1
            if arcs_left <= parts - index - 1:
                index = parts - arcs_left
            buckets[index].append(arc)
            taken += arc.chapter_count
        return buckets


# ---------------------------------------------------------------------------
# Pass 1c — chapter outline
# ---------------------------------------------------------------------------


class ChapterPlan(_Strict):
    """One chapter's shape, decided before its prose exists.

    `chapter_id` and `target_words` are derived: position gives the first, the
    duration plan gives the second. Neither is worth a failed generation.
    """

    # Mirrors mnp_core.models.script.Chapter. Kept identical on purpose:
    # see test_contract_alignment.py.
    title: str = Field(min_length=3, max_length=200)
    summary: str = Field(
        max_length=1600, description="What happens, in two or three sentences."
    )
    beats: list[str] = Field(
        max_length=10, description="Four to six ordered moments the chapter must hit."
    )
    #: Capped by the contract's 400, which a measured plan reached 346 of with
    #: no length stated. Asked in words, well inside the cap, because the cap
    #: cannot move.
    cliffhanger: str = Field(
        default="",
        max_length=400,
        description=(
            "The hook it ends on, at most 40 words. Required for every chapter "
            "except the final chapter of the whole story — including the last "
            "chapter of an arc."
        ),
        json_schema_extra=ASKED,
    )
    #: Asked, because a model told the list was optional returned it empty
    #: while the summary named someone, and an empty list hides that name
    #: from the cast check in `chapters._outline_problems`.
    characters_present: list[str] = Field(
        default_factory=list,
        max_length=MAX_CAST,
        description=(
            "Every named person on the page in this chapter, spelled exactly as "
            "in the blueprint cast. The cast is closed: nobody outside it is "
            "named here or in the summary, beats or cliffhanger."
        ),
        json_schema_extra=ASKED,
    )
    tier_at_chapter: str = Field(
        max_length=MAX_TIER_LABEL,
        description=(
            "The protagonist's tier at the end of this chapter. One of the ladder "
            "strings; the arc's last chapter is at the arc's end tier."
        ),
    )

    #: Filled by `ChapterOutline.finalise`.
    chapter_id: str = ""
    arc_id: str = ""

    @model_validator(mode="after")
    def _has_beats(self) -> ChapterPlan:
        if not self.beats:
            raise ValueError(f"chapter {self.title!r} has no beats")
        return self


class ChapterOutline(_Strict):
    """The chapter plans for one arc."""

    chapters: list[ChapterPlan] = Field(max_length=8)

    @model_validator(mode="after")
    def _not_empty(self) -> ChapterOutline:
        if not self.chapters:
            raise ValueError("arc produced no chapters")
        return self

    def finalise(self, *, arc_id: str, first_index: int) -> ChapterOutline:
        for offset, chapter in enumerate(self.chapters):
            chapter.arc_id = arc_id
            chapter.chapter_id = f"ch_{first_index + offset:02d}"
        return self


# ---------------------------------------------------------------------------
# Pass 1d — chapter prose
# ---------------------------------------------------------------------------


class DraftScene(_Strict):
    """One narrated beat, before scene ids are allocated.

    Characters are named, not keyed: the model is given names in its prompt and
    should answer with names. Resolution to `character_id` happens in the
    pipeline, where a typo can be matched leniently instead of failing a call.
    """

    narration: str = Field(
        min_length=10,
        max_length=600,
        description="Spoken text. 25-50 words. No scene numbers, labels, or stage directions.",
    )
    #: A measured run peaked at 355 of the contract's 500 with no length
    #: stated, and one scene over it fails the whole chapter — the most
    #: expensive repair in the pipeline. Asked in words, inside the cap.
    image_prompt: str = Field(
        min_length=20,
        max_length=500,
        description=(
            "At most 45 words. Visual nouns and adjectives only: subject, "
            "action, setting, camera angle, lighting. Refer to a character by "
            "their short identity cue, never by restating their full appearance."
        ),
    )
    #: The whole cast, not the conditioning cap: `assemble_chapter` truncates
    #: to the contract's four, so a bound of four here could only turn a
    #: crowd frame into a full chapter repair.
    characters_present: list[str] = Field(
        default_factory=list,
        max_length=MAX_CAST,
        description="Cast NAMES visible in frame, most prominent first. Empty for scenery.",
    )
    beat_index: int = Field(default=0, ge=0, description="Which outline beat this serves.")
    emphasis: Literal["hook", "build", "climax", "resolution"] = "build"

    @property
    def word_count(self) -> int:
        return len(self.narration.split())


class DraftChapter(_Strict):
    #: Floored at the contract's five (`Chapter.scenes`). A shorter draft used
    #: to pass here and fail in `assemble_chapter`, after the call was paid
    #: for and outside the repair loop that could have fixed it.
    scenes: list[DraftScene] = Field(min_length=5, max_length=120)

    @property
    def word_count(self) -> int:
        return sum(s.word_count for s in self.scenes)


# ---------------------------------------------------------------------------
# Pass 1e — continuity ledger
# ---------------------------------------------------------------------------

#: How many facts extraction is asked for, stated in the field description
#: because that is the only place the model can see a count. With none stated
#: a 49-scene chapter returned 13 facts, five of them plot summary, against a
#: hidden cap of 10, and paid a repair call on most chapters of two live runs.
#: The description teaches the count; the bound only catches runaway output.
LEDGER_FACTS_ASKED = 8

#: How many injuries, abilities or pieces of knowledge one chapter may add to
#: one character, stated in each field's description.
STATE_ITEMS_ASKED = 6

#: How many of a character's items, per list, a prompt shows as written. The
#: record is cumulative — every chapter carries it forward — and a measured
#: protagonist's `knows` passed forty in chapter eight. Past it the oldest
#: are shown merged (`mnp_story.compaction`, PRD 6.6), or, when no merge
#: covers them, held back from the prompt with a warning. Nothing is dropped
#: from the record at forty: that used to happen here, and a permanent
#: injury from chapter one was gone by chapter nine.
MAX_STATE_ITEMS = 40

#: How many a character's record holds, per list, before the oldest go: the
#: cap moved from the record to the prompt (`MAX_STATE_ITEMS`), and this is
#: only the fallback that keeps a record bounded. Six a chapter, the most
#: one chapter is asked for, over a forty-chapter story. `merge_state` drops
#: the oldest past it, and says so, rather than failing a paid extraction.
MAX_RECORD_ITEMS = 240


class CharacterState(_Strict):
    """A character as the record holds them, carried forward chapter to chapter.

    Not what extraction is asked for — that is `CharacterUpdate`, which says
    only what one chapter changed. The two used to be one model replaced
    wholesale, so a character's state was whatever their latest chapter
    happened to restate: a measured run's protagonist reached chapter ten
    with none of the five permanent injuries of the first five, and paid
    three ledger repairs on the way to a hidden cap of six injuries.
    """

    name: str = Field(max_length=120)
    alive: bool = True
    tier: str = Field(default="", max_length=MAX_TIER_LABEL)
    location: str = Field(default="", max_length=300)
    injuries: list[str] = Field(default_factory=list, max_length=MAX_RECORD_ITEMS)
    abilities: list[str] = Field(default_factory=list, max_length=MAX_RECORD_ITEMS)
    knows: list[str] = Field(default_factory=list, max_length=MAX_RECORD_ITEMS)


#: A chapter's additions, bounded at two and a half times what is asked.
_STATE_ITEMS_BOUND = 15


class CharacterUpdate(CharacterState):
    """What one chapter changed about one character. Merged by `Ledger.apply`.

    Changes, not a restatement, because a restatement is only as complete as
    the model's recall of a record it was never shown. The recorded state is
    now shown to extraction and carried forward in code; `no_longer` is the
    one way anything leaves it, so an injury nobody mentions is still there.
    """

    name: str = Field(max_length=120, description="Spelled exactly as in the cast.")
    location: str = Field(
        default="",
        max_length=300,
        description="Where they are at the end of the chapter. Blank if unchanged.",
    )
    injuries: list[str] = Field(
        default_factory=list,
        max_length=_STATE_ITEMS_BOUND,
        description=(
            "Injuries this chapter leaves them with that outlast it. At most "
            f"{STATE_ITEMS_ASKED}, most severe first, merging related ones into one "
            "line. Recorded injuries carry forward on their own: do not repeat them."
        ),
    )
    abilities: list[str] = Field(
        default_factory=list,
        max_length=_STATE_ITEMS_BOUND,
        description=(
            f"What this chapter shows they can newly do. At most {STATE_ITEMS_ASKED}, "
            "one short phrase each. Recorded abilities carry forward on their own."
        ),
    )
    knows: list[str] = Field(
        default_factory=list,
        max_length=_STATE_ITEMS_BOUND,
        description=(
            f"What they learn in this chapter. At most {STATE_ITEMS_ASKED}, one "
            "sentence each. Recorded knowledge carries forward on its own."
        ),
    )
    no_longer: list[str] = Field(
        default_factory=list,
        max_length=_STATE_ITEMS_BOUND,
        description=(
            "Recorded injuries, abilities or knowledge, copied exactly as shown, "
            f"that this chapter heals, takes away or proves false. At most "
            f"{STATE_ITEMS_ASKED}. Never list one only because the chapter does "
            "not mention it."
        ),
    )


#: How many looks a bundle lets one character carry (`Character.variants`),
#: the blueprint's own (v1) among them. Read from the contract. The record
#: holds every look (`Ledger.appearances`); which of them a bundle carries is
#: chosen at assembly (`appearance.select_looks`), read from here at call time.
MAX_VARIANTS = _contract_bound(Character, "variants", "max_length")

#: How many later looks one character's record can hold: a look's id is its
#: place in the story, `v2` onwards, and the contract's `VARIANT_ID_RE`
#: (`^v[0-9]{1,2}$`) names no look past `v99`. A change past that is not
#: recorded, and later scenes stay in an earlier look — never a later one.
MAX_RECORDED_LOOKS = 98

#: How many changes of look one chapter is asked for at most, stated in the
#: field's description. Most chapters change nobody's look.
LOOK_CHANGES_ASKED = 3

#: `Variant.appearance_delta`'s bound: a look a bundle carries after skipping
#: others joins their deltas to its own and is cut to this (`ledger.join_deltas`).
MAX_LOOK_DELTA = _contract_bound(Variant, "appearance_delta", "max_length")


class AppearanceChange(_Strict):
    """A permanent, visible change to how a cast member looks. PRD 8.3.

    Each one becomes an appearance variant: a new reference portrait that
    every later image of the character is drawn from. The model reports only
    what it read — who, the scene, what changed and the look that results.
    The variant's id and the chapter it starts in are derived by the ledger
    (`Ledger.apply`), never asked for, and the scene is checked against the
    chapter as a thread closure's is.

    `appearance` and `appearance_delta` are copied into the contract's
    `Variant` verbatim, so they carry its bounds (`test_contract_alignment`),
    and the lengths asked for sit well inside them (`TestEveryHiddenBound`).
    `identity_cue` is not a verbatim copy: blank, or under the contract's
    floor, the previous look's cue stands.
    """

    name: str = Field(max_length=120, description="Spelled exactly as in the cast.")
    #: 20, not 5: `normalise_scene_id` reads "scene 0068a" back, as it does
    #: for a thread closure's citation.
    scene_id: str = Field(
        max_length=20,
        description=(
            "The scene the change happens in, from the [NNNN] marker before it: "
            "the bare number, such as 0068."
        ),
    )
    appearance_delta: str = Field(
        max_length=MAX_LOOK_DELTA,
        description="What changed, in at most 15 words: 'a jagged scar across the left cheek'.",
    )
    appearance: str = Field(
        min_length=_contract_bound(Variant, "appearance", "min_length"),
        max_length=_contract_bound(Variant, "appearance", "max_length"),
        description=(
            "Their whole appearance from that scene on, as a neutral reference "
            "portrait would show it: the current look you were shown with the "
            "change applied and everything else kept. Physical traits and "
            "clothing only, at most 80 words."
        ),
    )
    identity_cue: str = Field(
        default="",
        max_length=_contract_bound(Variant, "identity_cue", "max_length"),
        description=(
            "Short form for image prompts from now on: the name plus one or two "
            "features of the new look, at most 20 words."
        ),
        json_schema_extra=ASKED,
    )


@dataclass(frozen=True)
class Look:
    """How a cast member looks at one point in the story.

    The blueprint's appearance (v1) until the record holds a change, then the
    latest change (`ledger.current_looks`). Shown to the chapter prose and to
    extraction, so prose and image prompts follow the look that production
    will draw.
    """

    appearance: str
    identity_cue: str
    variant_id: str = "v1"
    #: The chapter the look began in, and what changed; blank for the blueprint's.
    since: str = ""
    delta: str = ""


class ThreadState(_Strict):
    #: `thread_id`, `last_touched` and `resolved_in_chapter` are filled by the
    #: ledger, never by the model, and are hidden from the prompted schema
    #: (see `schemas._drop_derived`). They were visible until the registry was
    #: seeded into the ledger; once the prompt showed real threads the model
    #: began echoing them back, and a wordy `last_touched` failed a call.
    thread_id: str = Field(default="", max_length=60, json_schema_extra=DERIVED)
    label: str = Field(max_length=120)
    question: str = Field(
        default="",
        max_length=400,
        description="The open question itself. Shown to the next chapter, so keep it concrete.",
    )
    status: Literal["open", "closed"] = "open"
    last_touched: str = Field(default="", max_length=20, json_schema_extra=DERIVED)
    resolved_in_chapter: str = Field(default="", max_length=20, json_schema_extra=DERIVED)
    #: 20, not 10: `normalise_scene_id` accepts "scene 0068a", eleven
    #: characters, and a bound tighter than the forms it accepts fails the
    #: call before the normaliser can see it.
    resolved_by_scene_id: str = Field(
        default="",
        max_length=20,
        description=(
            "Required when status is closed. The scene where the answer is "
            "actually given in the narration — not merely mentioned."
        ),
    )


class LedgerUpdate(_Strict):
    """What one chapter established. Extracted from the prose, not the plan.

    That distinction is the whole point: a thread may only be marked closed
    together with the scene that closes it, so thread-closure becomes checkable
    against what was written rather than what was intended.
    """

    protagonist_tier: str = Field(max_length=MAX_TIER_LABEL)
    character_states: list[CharacterUpdate] = Field(default_factory=list, max_length=12)
    established_facts: list[str] = Field(
        default_factory=list,
        max_length=20,
        description=(
            "Durable rules, revelations, and changed circumstances that later "
            "chapters must respect. Not plot summary and not what someone did. "
            f"At most {LEDGER_FACTS_ASKED}, most important first, one sentence each."
        ),
    )
    #: One entry per open question extraction is shown, plus any the chapter
    #: opens. The registry alone may hold 20 and a measured record held 21 by
    #: chapter ten, so a bound of 20 was reachable by doing as asked.
    threads: list[ThreadState] = Field(default_factory=list, max_length=40)
    deaths: list[str] = Field(
        default_factory=list,
        max_length=MAX_CAST,
        description="Cast NAMES who died in this chapter.",
    )
    #: Asked, so a model told the list is optional does not skip a change the
    #: prose made: an unrecorded scar is drawn away in every later image.
    appearance_changes: list[AppearanceChange] = Field(
        default_factory=list,
        max_length=10,
        description=(
            "Permanent, visible changes to how a cast member looks that this "
            f"chapter shows on the page. Most chapters have none; at most "
            f"{LOOK_CHANGES_ASKED}."
        ),
        json_schema_extra=ASKED,
    )
    elapsed: str = Field(
        default="",
        max_length=200,
        description=(
            "Time passed in this chapter, as a short phrase such as 'one night' "
            "or 'three days'."
        ),
    )
    #: A measured run recorded 58 distinct labels over ten chapters, nearly
    #: six a chapter, against a cap of 8 it was never told.
    set_pieces: list[str] = Field(
        default_factory=list,
        max_length=12,
        description=(
            "Distinctive scene types used, so later chapters avoid repeating "
            "them. At most 6, a few words each."
        ),
    )


# ---------------------------------------------------------------------------
# Pass 1g — cast discipline
# ---------------------------------------------------------------------------


class CastDemotion(BaseModel):
    """One cast member moved down a tier by the cast-discipline gate. PRD 6.8.

    Not prompted: decided in code from scene appearances
    (`gates.plan_demotions`), recorded in the checkpoint so a resume reports
    it, and in `quality_report.json`. The tier is a contract field production
    reads — a principal gets a full reference-sheet set, a recurring
    character a bust, a minor one none — so a demotion changes what
    production draws.
    """

    model_config = ConfigDict(extra="forbid")

    character_id: str
    name: str
    from_tier: Tier
    to_tier: Tier
    #: Scenes the character appears in across the story written so far.
    scenes: int
    #: The cap of `from_tier` that was exceeded — or, for a member a
    #: promotion displaced (`displaced_by`), the cap it was at.
    cap: int
    #: The character a promotion moved into `from_tier` in its place, when
    #: that tier was at its cap (`gates.plan_promotions`); None for a
    #: demotion of a tier over its cap. Left out of every report when None,
    #: so a demotion reads exactly as it always has.
    displaced_by: str | None = None


class CastPromotion(BaseModel):
    """One cast member moved up a tier by the cast-discipline gate. PRD 6.8, 8.2.

    Decided in code from scene appearances (`gates.plan_promotions`), like a
    demotion, and recorded beside them: the checkpoint, `quality_report.json`
    `cast_promotions`, `run.finish`. The blueprint gives every character but
    the protagonist and antagonists the recurring tier; one the story then
    keeps on screen in a large share of its scenes is drawn as the tier its
    screen time calls for — a principal with a full reference-sheet set and
    consistency QA, a recurring character with a bust.
    """

    model_config = ConfigDict(extra="forbid")

    character_id: str
    name: str
    from_tier: Tier
    to_tier: Tier
    #: Scenes the character appears in, of `of_scenes`.
    scenes: int
    #: The scenes counted: the story written so far for `generate`, the
    #: bundle's own for `validate`'s note.
    of_scenes: int
    #: The share of `of_scenes` at which `to_tier` is earned
    #: (`gates.PROMOTION_SHARE`).
    share: float
    #: The cap of `to_tier`, which the promotion kept to.
    cap: int
    #: Whoever it took the place of, moved down one tier, when `to_tier` was
    #: at its cap; empty when the tier had room.
    displaced: list[str] = Field(default_factory=list)
