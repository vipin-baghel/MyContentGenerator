"""Duration planning. PRD section 3.4.

The finished file is not the narration length. Assembly pads every scene,
prepends a title card per chapter, and removes crossfade overlap between
scenes. All three must be in the arithmetic or G2 is measured against the
wrong number.

The story side cannot see production config, so it plans against an estimate of
that overhead and records the estimate in the bundle. mnp-produce recomputes it
from real config and warns on drift.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

from mnp_core.infra.errors import ConfigError
from mnp_core.models.script import SCENE_ID_RE, Chapter, Plan, Script
from pydantic import BaseModel

from mnp_story.models import Arc, DraftChapter, Outline

_DURATION_RE = re.compile(
    r"^\s*(?:(?P<h>\d+(?:\.\d+)?)\s*h)?\s*"
    r"(?:(?P<m>\d+(?:\.\d+)?)\s*m(?:in)?)?\s*"
    r"(?:(?P<s>\d+(?:\.\d+)?)\s*s(?:ec)?)?\s*$",
    re.IGNORECASE,
)


def field_bound(model: type[BaseModel], name: str, bound: str) -> int:
    """One bound of a model field — `ge`, `le`, `min_length` or `max_length` —
    read from the model itself.

    Every limit a plan is held to below comes from here rather than being
    copied, so the day the contract moves one, the plan moves with it
    instead of drifting into the gap CLAUDE.md warns about: a plan the story
    side accepts, pays for, and the contract then refuses.
    """
    for meta in model.model_fields[name].metadata:
        value = getattr(meta, bound, None)
        if value is not None:
            return value
    raise LookupError(f"{model.__name__}.{name} declares no {bound}")


#: One part is one video, and `Plan.target_duration_s` is what a bundle holds.
MIN_DURATION_S = field_bound(Plan, "target_duration_s", "ge")
MAX_DURATION_S = field_bound(Plan, "target_duration_s", "le")

# -- what the contract and the outline can hold --------------------------------

#: The narration rates a bundle may declare (`Plan.words_per_minute`).
WPM_RANGE = (
    field_bound(Plan, "words_per_minute", "ge"),
    field_bound(Plan, "words_per_minute", "le"),
)
#: Chapters one part — one bundle — may hold: `Plan.chapter_count` and
#: `Script.chapters`, whichever is tighter at each end.
PART_CHAPTERS = (
    max(
        field_bound(Plan, "chapter_count", "ge"), field_bound(Script, "chapters", "min_length")
    ),
    min(
        field_bound(Plan, "chapter_count", "le"), field_bound(Script, "chapters", "max_length")
    ),
)
#: Scenes one part may hold (`Plan.total_scenes`).
PART_SCENES = (
    field_bound(Plan, "total_scenes", "ge"),
    field_bound(Plan, "total_scenes", "le"),
)
#: Scenes one chapter may hold: the contract's `Chapter.scenes`, which the
#: draft the model answers with mirrors (`DraftChapter.scenes`).
CHAPTER_SCENES = (
    max(
        field_bound(Chapter, "scenes", "min_length"),
        field_bound(DraftChapter, "scenes", "min_length"),
    ),
    min(
        field_bound(Chapter, "scenes", "max_length"),
        field_bound(DraftChapter, "scenes", "max_length"),
    ),
)
#: The highest scene number a scene id can carry: ids run through every part
#: of a story, and `SCENE_ID_RE` is four digits and an optional letter.
MAX_SCENE_NUMBER = max(
    n for n in (10**digits - 1 for digits in range(1, 10)) if SCENE_ID_RE.fullmatch(f"{n:04d}")
)
#: The most arcs an outline holds, and the most chapters in one arc.
MAX_ARCS = field_bound(Outline, "arcs", "max_length")
MAX_ARC_CHAPTERS = field_bound(Arc, "chapter_count", "le")
#: The most chapters a whole story can be outlined into.
MAX_STORY_CHAPTERS = MAX_ARCS * MAX_ARC_CHAPTERS

#: Parts are videos, cut on arc boundaries, and each needs an arc of its own,
#: so a story can have no more parts than an outline has arcs. It can be no
#: longer than `MAX_STORY_CHAPTERS` either (`check_plan`): twelve parts are
#: parts of at most eight chapters, and three-hour parts stop at six.
MAX_PARTS = MAX_ARCS

#: How far the arc outline's chapter total may land from the plan's
#: (`outline.validate_outline`). An arc is a story unit, not an arithmetic
#: one; drifting further moves the runtime outside what G2 measures against.
CHAPTER_COUNT_TOLERANCE = 0.25

#: A bound a model is never shown must sit well clear of what it is asked
#: for (CLAUDE.md, `test_schemas.TestEveryHiddenBound`): the scene count a
#: chapter is asked for may be at most this share of the most it may hold.
HIDDEN_BOUND_SHARE = 0.6

#: How far a chapter's draft may run past its scene target, at least: the
#: room every plan must leave under the most scenes a draft may hold
#: (`scene_ceiling`). A measured run's drafts came back up to 4% over.
DRAFT_SCENE_OVERRUN = 0.10

#: Scene ids reserved per chapter, as a multiple of its target. The parallel
#: path lays out a block this wide per chapter so arcs written at once cannot
#: collide; no draft may hold more than it.
SCENE_ROOM = 2


def parse_duration(text: str | int | float) -> int:
    """Parse `3h`, `210m`, `12600s`, `1h30m`, or a bare number of seconds."""
    if isinstance(text, (int, float)):
        return int(text)

    raw = str(text).strip()
    if not raw:
        raise ConfigError("duration is empty")

    if raw.isdigit():
        return int(raw)

    match = _DURATION_RE.match(raw)
    if not match or not any(match.group(g) for g in ("h", "m", "s")):
        raise ConfigError(
            f"cannot parse duration {text!r}; use forms like '3h', '210m', '1h30m', or '12600s'"
        )

    hours = float(match.group("h") or 0)
    minutes = float(match.group("m") or 0)
    seconds = float(match.group("s") or 0)
    return round(hours * 3600 + minutes * 60 + seconds)


def format_duration(seconds: float) -> str:
    """Render seconds as `2h 58m 12s`, dropping empty leading units."""
    total = round(seconds)
    sign = "-" if total < 0 else ""
    total = abs(total)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{sign}{h}h {m:02d}m {s:02d}s"
    if m:
        return f"{sign}{m}m {s:02d}s"
    return f"{sign}{s}s"


@dataclass(frozen=True)
class DurationPlan:
    """Everything the generation passes need to hit a requested runtime.

    Every field describes **one part**, which is one bundle and one video.
    A single-part story is the ordinary case and every number below means what
    it always meant. `parts` above 1 says the same shape repeats, and the
    `story_*` properties give the whole across all of them.

    The duration bounds stay per part on purpose: they exist because a single
    video has a practical ceiling, and splitting a long story into parts is
    exactly how you get past it without producing a nine-hour file.
    """

    target_duration_s: int
    words_per_minute: int
    chapter_count: int
    scenes_per_chapter: int
    total_scenes: int
    total_words: int
    words_per_chapter: int
    narration_s: float
    assembly_overhead_s: float
    estimated_final_s: float
    parts: int = 1

    @property
    def delta_from_target(self) -> float:
        """Signed fraction by which the projection misses the request."""
        return (self.estimated_final_s - self.target_duration_s) / self.target_duration_s

    @property
    def story_chapter_count(self) -> int:
        """Chapters across every part — what the arc outline must cover."""
        return self.chapter_count * self.parts

    @property
    def story_duration_s(self) -> int:
        return self.target_duration_s * self.parts

    @property
    def story_words(self) -> int:
        return self.total_words * self.parts


def assembly_overhead_s(
    *,
    chapter_count: int,
    scenes_per_chapter: int,
    total_scenes: int,
    lead_in_ms: int = 120,
    tail_out_ms: int = 350,
    title_cards: bool = True,
    title_card_s: float = 3.5,
    crossfade: bool = True,
    crossfade_s: float = 0.4,
) -> float:
    """Seconds assembly adds to (or removes from) raw narration.

    Adds: per-scene lead-in/tail-out padding, and one title card per chapter.
    Removes: crossfade overlap between consecutive scenes within a chapter.

    At defaults the padding dominates and the total is POSITIVE — roughly
    +109 s on a three-hour video, so the finished file runs about two minutes
    longer than its narration and the narration must be planned shorter than
    the target. The padding is easy to underestimate: 0.47 s per scene looks
    negligible until it is multiplied by 720 scenes, at which point it is 5.6
    minutes and outweighs the 4.7 minutes the crossfades give back.
    """
    padding = total_scenes * (lead_in_ms + tail_out_ms) / 1000.0
    cards = chapter_count * title_card_s if title_cards else 0.0
    # Crossfade overlaps only occur between scenes, so a chapter of n scenes
    # has n-1 of them. The title card joins with a cut, not a crossfade.
    overlaps = max(scenes_per_chapter - 1, 0) * chapter_count
    fades = -(overlaps * crossfade_s) if crossfade else 0.0
    return padding + cards + fades


def plan_duration(
    target_duration_s: int,
    *,
    words_per_minute: int = 150,
    chapter_target_s: int = 720,
    # Mirrors GateConfig.words_per_scene, and must keep the same mean: every
    # count below is derived from the midpoint, so widening the band for
    # pacing variance must not quietly change scene counts or cost.
    words_per_scene: tuple[int, int] = (25, 50),
    overhead_s: float | None = None,
    parts: int = 1,
    **overhead_kwargs: object,
) -> DurationPlan:
    """Derive chapter, scene, and word counts for a requested runtime.

    `target_duration_s` is the length of **one part**, which is one bundle and
    one video. `parts` says how many the story runs to, so `3h` across `3`
    parts is a nine-hour story delivered as three three-hour videos rather
    than one unwatchable file.

    `overhead_s` lets a caller pin the assembly estimate (mnp-story reads it
    from `story.assembly_overhead_s`); otherwise it is computed from the
    production defaults via `assembly_overhead_s`.
    """
    if not MIN_DURATION_S <= target_duration_s <= MAX_DURATION_S:
        raise ConfigError(
            f"target_duration_s={target_duration_s} outside "
            f"[{MIN_DURATION_S}, {MAX_DURATION_S}]. The bound is per part, "
            "because it is a single video's practical ceiling — use --parts "
            "to tell a longer story across several of them."
        )
    if not 1 <= parts <= MAX_PARTS:
        raise ConfigError(f"parts={parts} outside [1, {MAX_PARTS}]")
    if chapter_target_s <= 0:
        raise ConfigError("chapter_target_s must be positive")

    lo, hi = words_per_scene
    if not 0 < lo < hi:
        raise ConfigError(f"words_per_scene must be an increasing pair, got {words_per_scene}")

    chapter_count = max(2, round(target_duration_s / chapter_target_s))
    mean_words_per_scene = (lo + hi) / 2

    # Solve narration length against the overhead. The overhead depends on
    # scene count, which depends on narration length, so estimate once from the
    # raw target and then recompute — one iteration is enough because the
    # overhead is ~2% of the total and the second-order term is seconds.
    def scenes_for(narration_seconds: float) -> tuple[int, int]:
        words = narration_seconds / 60.0 * words_per_minute
        per_chapter = max(
            CHAPTER_SCENES[0], round(words / chapter_count / mean_words_per_scene)
        )
        return per_chapter, per_chapter * chapter_count

    scenes_per_chapter, total_scenes = scenes_for(target_duration_s)

    if overhead_s is None:
        overhead = assembly_overhead_s(
            chapter_count=chapter_count,
            scenes_per_chapter=scenes_per_chapter,
            total_scenes=total_scenes,
            **overhead_kwargs,  # type: ignore[arg-type]
        )
    else:
        overhead = float(overhead_s)

    narration_s = target_duration_s - overhead
    scenes_per_chapter, total_scenes = scenes_for(narration_s)

    total_words = round(narration_s / 60.0 * words_per_minute)
    words_per_chapter = round(total_words / chapter_count)

    return DurationPlan(
        target_duration_s=target_duration_s,
        words_per_minute=words_per_minute,
        chapter_count=chapter_count,
        scenes_per_chapter=scenes_per_chapter,
        total_scenes=total_scenes,
        total_words=total_words,
        words_per_chapter=words_per_chapter,
        narration_s=narration_s,
        assembly_overhead_s=overhead,
        estimated_final_s=narration_s + overhead,
        parts=parts,
    )


def most_part_chapters(plan: DurationPlan, part_chapters: Sequence[int] | None = None) -> int:
    """The most chapters one part of this plan can come to hold.

    `part_chapters` is the outline's split, once there is one. Before it,
    the planned count as far over as the arc outline's tolerance lets it
    land (`CHAPTER_COUNT_TOLERANCE`), since that outline is accepted.
    """
    if part_chapters:
        return max(part_chapters)
    return math.floor(plan.chapter_count * (1 + CHAPTER_COUNT_TOLERANCE))


def most_story_chapters(plan: DurationPlan, part_chapters: Sequence[int] | None = None) -> int:
    """The most chapters the whole story can come to hold, likewise."""
    if part_chapters:
        return sum(part_chapters)
    return min(
        MAX_STORY_CHAPTERS,
        math.floor(plan.story_chapter_count * (1 + CHAPTER_COUNT_TOLERANCE)),
    )


def scene_ceiling(plan: DurationPlan, part_chapters: Sequence[int] | None = None) -> int:
    """The most scenes one chapter's draft may hold (`generate_chapter`).

    The tightest of four limits: the contract's own per chapter; the ids the
    parallel path reserves a chapter (`SCENE_ROOM`); a part's scene cap
    shared over the most chapters a part can hold; and the scene-id space
    shared over the most chapters the story can hold. Every draft held to
    it, no part the pipeline accepts can overflow `Plan.total_scenes` and
    no story can run out of four-digit ids — which used to be discovered at
    the first gating, a traceback after the whole part's prose was bought.
    """
    return min(
        CHAPTER_SCENES[1],
        SCENE_ROOM * plan.scenes_per_chapter,
        PART_SCENES[1] // max(1, most_part_chapters(plan, part_chapters)),
        MAX_SCENE_NUMBER // max(1, most_story_chapters(plan, part_chapters)),
    )


def plan_problems(
    plan: DurationPlan,
    part_chapters: Sequence[int] | None = None,
    *,
    held: bool = False,
) -> list[str]:
    """Everything about `plan` the bundle contract or the arc outline cannot hold.

    Empty when every output the pipeline would accept from it fits: an
    outline anywhere inside its chapter tolerance, split however its arcs
    fall, and drafts as long as `scene_ceiling` lets them run — which must
    leave `DRAFT_SCENE_OVERRUN` over each chapter's target. `part_chapters`
    is the outline's split once there is one (`Outline.assign_parts`), and
    replaces the tolerance with what the outline actually holds; the arc
    outline's validation asks exactly this of every outline it accepts.

    `held` is for an outline already bought — a checkpoint's, which a resume
    continues, or the one the run just accepted — with `part_chapters` its
    split. Only what cannot fit is refused then: headroom is a rule for
    choosing a new plan, and an earlier build accepted plans without it
    (six hours at 200 wpm), so holding a checkpoint to it stranded a
    half-bought story no flag could rescue. Each draft is still held to
    `scene_ceiling`, which keeps every part inside the contract.

    Phrased to be acted on, by an operator choosing flags and by a model
    repairing an outline alike.
    """
    problems: list[str] = []
    lo, hi = WPM_RANGE
    if not lo <= plan.words_per_minute <= hi:
        problems.append(
            f"words_per_minute={plan.words_per_minute} is outside [{lo}, {hi}], the "
            "narration rates a bundle may declare"
        )
    if plan.total_scenes < PART_SCENES[0]:
        problems.append(
            f"a part plans {plan.total_scenes} scenes, and a bundle holds at least "
            f"{PART_SCENES[0]}; use a longer --duration"
        )

    asked = plan.scenes_per_chapter
    stated = math.floor(HIDDEN_BOUND_SHARE * CHAPTER_SCENES[1])
    if held:
        # Nothing hidden to stay clear of any more: only the contract's own.
        stated = CHAPTER_SCENES[1]
    if asked > stated:
        problems.append(
            f"a chapter of this length is asked for {asked} scenes, and one may be "
            f"asked for at most {stated}, well inside the {CHAPTER_SCENES[1]} a "
            "chapter holds, or a draft runs into a limit the model never sees; "
            "use a shorter --chapter-length or a lower --wpm"
        )

    parts = list(part_chapters) if part_chapters else None
    fewest, most_allowed = PART_CHAPTERS
    if parts is None and plan.story_chapter_count > MAX_STORY_CHAPTERS:
        fit = max(1, MAX_STORY_CHAPTERS // max(1, plan.chapter_count))
        problems.append(
            f"the story plans {plan.story_chapter_count} chapters, and an arc outline "
            f"holds at most {MAX_STORY_CHAPTERS} ({MAX_ARCS} arcs of up to "
            f"{MAX_ARC_CHAPTERS}); at {plan.chapter_count} chapters a part that is at "
            f"most {fit} part(s) — use fewer --parts, a shorter --duration or a "
            "longer --chapter-length"
        )
    most = most_part_chapters(plan, parts)
    if parts is None:
        if most > most_allowed:
            problems.append(
                f"a part plans {plan.chapter_count} chapters and its arc outline may "
                f"land {CHAPTER_COUNT_TOLERANCE:.0%} over, {most} chapters, where a "
                f"part — one bundle — holds at most {most_allowed}; use a longer "
                "--chapter-length or a shorter --duration"
            )
    else:
        for number, count in enumerate(parts, start=1):
            if not fewest <= count <= most_allowed:
                problems.append(
                    f"part {number} of {len(parts)} has {count} chapter(s), and a part "
                    f"— one bundle — holds {fewest} to {most_allowed}; move chapters "
                    "between the arcs on either side of it"
                )

    room = asked if held else math.ceil(asked * (1 + DRAFT_SCENE_OVERRUN))
    allowed = "" if held else f" and allowed {DRAFT_SCENE_OVERRUN:.0%} more"
    if scene_ceiling(plan, parts) < room and asked <= stated:
        per_part = PART_SCENES[1] // max(1, most)
        story = most_story_chapters(plan, parts)
        before = len(problems)
        if per_part < room:
            where = (
                f"{most} chapters in one part"
                if parts is None
                else f"a part of {most} chapters"
            )
            if parts is None:
                advice = "; use a lower --wpm or a shorter --duration"
            elif len(parts) > 1:
                advice = "; move chapters out of the longest part"
            else:
                # One part, its outline already bought: nothing to move.
                advice = "; start a new story with a lower --wpm or a shorter --duration"
            problems.append(
                f"{where}, each asked for {asked} scenes{allowed}, can come to "
                f"{most * room} scenes, and a part holds at most {PART_SCENES[1]}" + advice
            )
        if MAX_SCENE_NUMBER // max(1, story) < room:
            problems.append(
                f"{story} chapters of about {asked} scenes{allowed}, can need "
                f"{story * room} scene ids, and a scene id holds at most "
                f"{MAX_SCENE_NUMBER}; use fewer --parts or a lower --wpm"
            )
        if len(problems) == before:
            problems.append(
                f"a chapter is asked for {asked} scenes{allowed}, and a draft may "
                f"hold at most {scene_ceiling(plan, parts)}; use a shorter "
                "--chapter-length or a lower --wpm"
            )
    return problems


def check_plan(
    plan: DurationPlan,
    part_chapters: Sequence[int] | None = None,
    *,
    held: bool = False,
) -> None:
    """Refuse a plan the bundle contract or the outline cannot hold. Free.

    Called by `estimate`, both dry runs and both paid commands before any
    call, and by the runner once the outline is known. Without it a plan the
    contract refuses — `--wpm 250`, forty-five chapters a part — passed
    every pre-flight, bought a whole part's prose, and died building the
    first bundle, where a resume at the same settings died again. `held`:
    see `plan_problems`.
    """
    problems = plan_problems(plan, part_chapters, held=held)
    if problems:
        raise ConfigError("this plan cannot be delivered as bundles: " + "; ".join(problems))


def narration_seconds(word_count: int, words_per_minute: int = 150) -> float:
    """Spoken length of a body of text at the configured rate."""
    return word_count / words_per_minute * 60.0
