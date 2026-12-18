"""Passes 1c and 1d — chapter outline and chapter prose. PRD sections 6.4, 6.5.

1c runs once per arc and is parallelisable; 1d runs once per chapter and is
strictly sequential, because each chapter is written against the ledger the
previous one produced.

Character references cross these passes as **names**, not ids. The model is
given names and answers with names; resolution happens here, leniently, where
a near-miss can be matched instead of failing a paid call.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from difflib import get_close_matches
from pathlib import Path

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.script import Chapter, Scene

from mnp_story.duration import HIDDEN_BOUND_SHARE
from mnp_story.gates import find_names, name_key
from mnp_story.generate import generate_validated
from mnp_story.models import (
    Arc,
    ChapterOutline,
    ChapterPlan,
    DraftChapter,
    Look,
    Outline,
    StoryBible,
    ThreadRegistryEntry,
)
from mnp_story.providers.llm.base import LLMProvider

log = logging.getLogger(__name__)
PROMPT_DIR = Path(__file__).parent / "prompts"

#: Scene ids are allocated once and never reassigned (PRD 5.3), so generation
#: hands out the next free number and nothing renumbers afterwards.
FIRST_SCENE_ID = 1


def _prompt(name: str) -> str:
    return (PROMPT_DIR / name).read_text(encoding="utf-8")


#: Words two names can share without being the same person.
_FILLER_TOKENS = frozenset({"the", "a", "an", "of", "and"})


def _tokens(name: str) -> list[str]:
    return re.findall(r"[\w'-]+", name.casefold())


def _is_run_of(short: list[str], full: list[str]) -> bool:
    """Whether `short` appears in `full` as consecutive tokens."""
    size = len(short)
    return 0 < size <= len(full) and any(
        full[i : i + size] == short for i in range(len(full) - size + 1)
    )


def _is_titled_surname(short: list[str], full: list[str]) -> bool:
    """Whether `short` is `full` with inner words left out, ending on its last.

    "Warden Dask" for "Warden Oren Dask": title and surname, given name dropped.
    """
    if len(short) < 2 or not full or short[-1] != full[-1]:
        return False
    rest = iter(full)
    return all(word in rest for word in short)


def resolve_character(name: str, bible: StoryBible, *, among: Sequence[str] = ()) -> str | None:
    """Map a name the model wrote to a `character_id`, tolerantly.

    Exact match, then case-insensitive, then a unique first name, then a
    unique run of the cast name's words, then closest match above a high
    similarity bar. A model that writes "Ora" for "Ora Kessel" or drops a
    diacritic should not cost a regeneration; a genuinely new name should not
    be silently bound to the wrong character, so the fuzzy bar stays high.

    **The run rule is for names that carry a title.** A measured run cast
    "Guildmistress" plus a given name and surname, and the prose called her by
    the last two. The first-name rule compared her given name with the title,
    the fuzzy score was 0.65, and she was dropped from every scene of the
    chapter she dominated — reported as a character nobody had cast. A surname
    alone, or a name with its title dropped, is a run of consecutive words in
    exactly one cast name; a new person who merely shares a surname
    ("Brannoc Varne" against "Isel Varne") is not, and stays unresolved.

    `among` is the chapter's planned cast. A short form two cast members share
    is ambiguous across the story and usually not within one chapter, so it is
    tried again against the names the plan put on the page.

    Title and surname with the given name dropped resolves too. Two cast
    members sharing a title made the first-name rule ambiguous, and the run
    rule never matched across the missing word, so "Warden Dask" was dropped
    from the scenes of the one warden it could mean. No rule binds through a
    filler word: "the night clerk" matched a cast "The ..." by its first word.
    """
    if not name or not name.strip():
        return None
    wanted = name.strip()

    by_exact = {c.name: c.character_id for c in bible.characters}
    if wanted in by_exact:
        return by_exact[wanted]

    lowered = {c.name.casefold(): c.character_id for c in bible.characters}
    if wanted.casefold() in lowered:
        return lowered[wanted.casefold()]

    tokens = _tokens(wanted)
    if not set(tokens) - _FILLER_TOKENS:
        return None
    planned = {n.casefold() for n in among}
    in_chapter = [c for c in bible.characters if c.name.casefold() in planned]
    for pool in (bible.characters, in_chapter):
        # A bare first name is the common case and is unambiguous when only
        # one cast member answers to it.
        if tokens[0] not in _FILLER_TOKENS:
            firsts = [c.character_id for c in pool if _tokens(c.name)[:1] == tokens[:1]]
            if len(firsts) == 1:
                return firsts[0]
        for rule in (_is_run_of, _is_titled_surname):
            hits = [c.character_id for c in pool if rule(tokens, _tokens(c.name))]
            if len(hits) == 1:
                return hits[0]

    close = get_close_matches(wanted.casefold(), list(lowered), n=1, cutoff=0.85)
    return lowered[close[0]] if close else None


def cast_name(name: str, bible: StoryBible, *, among: Sequence[str] = ()) -> str:
    """The blueprint's spelling of `name`, or `name` itself if nobody matches.

    For records keyed by name. The ledger stores character state under the
    name extraction wrote, so "Isel" one chapter and "Isel Varne" the next
    would be two records, each missing what the other carries forward.

    Stricter than `resolve_character`, because a record filed under the
    wrong person is worse than one filed under the name as written: through
    the first-name rule an uncast "Oren Brask" who died was recorded as cast
    member Oren Dask, who was then dead to every later chapter and audit.
    Every word written, bar "the" and its like, must be in the cast name,
    and one cast name alone may hold them all — or, failing that, one of
    `among`, the chapter's own cast.
    """
    wanted = name.strip()
    exact = {c.name.casefold(): c.name for c in bible.characters}
    if wanted.casefold() in exact:
        return exact[wanted.casefold()]
    words = set(_tokens(wanted)) - _FILLER_TOKENS
    if not words:
        return wanted
    planned = {n.casefold() for n in among}
    in_chapter = [c for c in bible.characters if c.name.casefold() in planned]
    for pool in (bible.characters, in_chapter):
        hits = [c.name for c in pool if words <= set(_tokens(c.name))]
        if len(hits) == 1:
            return hits[0]
    return wanted


def partial_matches(name: str, bible: StoryBible) -> list[str]:
    """Cast names sharing a word with `name`, for a name that did not resolve.

    An unresolved name that shares nothing is someone invented. One that
    shares a surname or a given name is either a cast member the resolver
    could not pin down — two of them answer to it — or a new relation of one,
    and the repair has to say which names were meant rather than tell the
    model to write a cast member out of the chapter.
    """
    wanted = set(_tokens(name)) - _FILLER_TOKENS
    return [c.name for c in bible.characters if wanted & set(_tokens(c.name))]


# ---------------------------------------------------------------------------
# Pass 1c — chapter outline
# ---------------------------------------------------------------------------


def generate_chapter_outline(
    bible: StoryBible,
    outline: Outline,
    arc: Arc,
    *,
    provider: LLMProvider,
    model: str,
    first_chapter_index: int,
    words_per_chapter: int,
    is_final_arc: bool = False,
    costs: CostTracker | None = None,
    retry: RetryConfig | None = None,
    protected_names: Sequence[str] = (),
    allowed_names: Sequence[str] = (),
) -> ChapterOutline:
    """Break one arc into chapters.

    `protected_names` and `allowed_names` are the script gate's
    (`GateConfig`): a plan's title and cliffhanger are held to them here.
    """
    costs = costs or CostTracker()
    system = _prompt("chapter_outline_system.md")
    user = _chapter_outline_prompt(
        bible,
        arc,
        words_per_chapter,
        is_final_arc,
        outline=outline,
        opens_story=first_chapter_index == 1,
    )
    protected = frozenset(n for n in (name_key(p) for p in protected_names) if n)
    allowed = frozenset(n for n in (name_key(a) for a in allowed_names) if n)

    plans, _ = generate_validated(
        ChapterOutline,
        provider=provider,
        model=model,
        system=system,
        user=user,
        stage="chapter_outline",
        costs=costs,
        retry=retry,
        finalise=lambda o: o.finalise(arc_id=arc.arc_id, first_index=first_chapter_index),
        validate=lambda o: _outline_problems(
            o,
            arc,
            is_final_arc=is_final_arc,
            bible=bible,
            protected=protected,
            allowed=allowed,
        ),
        what=f"{arc.arc_id} chapter outline",
    )
    _clamp_tiers(plans, bible, arc)
    _canonical_cast(plans, bible)
    return plans


def _outline_problems(
    plans: ChapterOutline,
    arc: Arc,
    *,
    is_final_arc: bool = False,
    bible: StoryBible | None = None,
    protected: frozenset[str] = frozenset(),
    allowed: frozenset[str] = frozenset(),
) -> list[str]:
    """Only what a regeneration can fix. Tier labels are clamped, not rejected.

    `protected` and `allowed` are already `gates.name_key`ed.
    """
    problems: list[str] = []
    if len(plans.chapters) != arc.chapter_count:
        problems.append(
            f"produced {len(plans.chapters)} chapters but this arc gets exactly "
            f"{arc.chapter_count}."
        )
    for chapter in plans.chapters:
        if len(chapter.beats) < 3:
            problems.append(
                f"chapter {chapter.title!r} has only {len(chapter.beats)} beats; "
                "give each chapter four to six concrete moments."
            )

    # Checked here because this is where the value is created and where a
    # repair is cheap. `Chapter.cliffhanger` is copied from the plan and is
    # never written by the prose pass, so a plan that omits one produces a
    # chapter the cliffhanger gate fails and no amount of prose regeneration
    # can fix — a measured run spent three chapter rewrites discovering that.
    # One chapter-outline call is $0.06; three chapter rewrites are $1.62.
    for position, chapter in enumerate(plans.chapters, start=1):
        is_story_end = is_final_arc and position == len(plans.chapters)
        if not is_story_end and not (chapter.cliffhanger or "").strip():
            problems.append(
                f"chapter {chapter.title!r} has no cliffhanger. Every chapter "
                "but the story's last one must end on a hook."
            )

    # Same reason: a chapter's title (a title card, PRD 9.3) and its
    # cliffhanger are copied into the script from this plan and no prose
    # rewrite touches them. The script gate reports a protected name there
    # (PRD 6.8 gate 3) but can queue nothing that would change it, so it is
    # caught here, where a repair is one chapter-outline call, or it ships.
    # Through `gates.find_names`, the script gate's own matcher and
    # allowlist, so the two cannot disagree about what a name is.
    if protected:
        for chapter in plans.chapters:
            # A cliffhanger is running text, held to proper nouns as the
            # script gate holds it; a title is matched in any case.
            for where, text, prose in (
                ("title", chapter.title, False),
                ("cliffhanger", chapter.cliffhanger, True),
            ):
                for name in find_names(text or "", protected, allowed, proper_nouns=prose):
                    problems.append(
                        f"chapter {chapter.title!r} uses {name!r} in its "
                        f"{where}, a name from a published work. Rewrite the "
                        f"{where} without it: use a name the blueprint invented, "
                        "or describe it instead."
                    )

    # The cast is closed at the blueprint (PRD 6.4), and this is where an
    # invented person enters: the plan names them, the prose follows the
    # plan, and assembly drops the name from `characters_in_scene` while the
    # narration keeps it — someone the images never draw. A measured run
    # named one in 30 of 192 scenes. Resolved with the matcher assembly
    # uses, so the two cannot disagree about who is in the cast.
    if bible is not None:
        cast = ", ".join(c.name for c in bible.characters)
        unknown: dict[str, list[str]] = {}
        for chapter in plans.chapters:
            if not chapter.characters_present:
                problems.append(
                    f"chapter {chapter.title!r} lists nobody in characters_present; "
                    "name every cast member who appears."
                )
            for name in chapter.characters_present:
                if resolve_character(name, bible) is None:
                    unknown.setdefault(name, []).append(repr(chapter.title))
        for name, titles in unknown.items():
            where = f"{name!r} (in {', '.join(titles)})"
            # A name sharing a word with the cast is most likely a cast member
            # written short. Telling the model to write it out "by role" would
            # delete someone who belongs in the chapter, so this repair asks
            # for the exact spelling instead.
            if near := partial_matches(name, bible):
                problems.append(
                    f"{where} does not pin down one cast member: it shares a "
                    f"name with {' and '.join(near)}. In characters_present, "
                    "write the cast member you mean exactly as the blueprint "
                    "spells them. If it is someone else, remove it and refer to "
                    "that person by role, never by a new name."
                )
                continue
            problems.append(
                f"{where} is not in the blueprint cast "
                f"({cast}). Use one of those names, or remove {name!r} from "
                "characters_present, the summary, the beats and the cliffhanger "
                "and refer to that person by role (the rival, the night clerk), "
                "never by an invented name."
            )
    return problems


def _canonical_cast(plans: ChapterOutline, bible: StoryBible) -> None:
    """Rewrite each plan's cast to the blueprint's exact spelling.

    `_cast_block` matches names exactly, so a plan that wrote a first name
    left that person out of the chapter's own cast in the prose prompt.
    """
    names = {c.character_id: c.name for c in bible.characters}
    for plan in plans.chapters:
        ids = [resolve_character(n, bible) for n in plan.characters_present]
        plan.characters_present = [names[i] for i in dict.fromkeys(i for i in ids if i)]


def _tier_note(plan: ChapterPlan, bible: StoryBible, previous_tier: str) -> str:
    """Tell the prose which rung this chapter sits on, and when it crosses one.

    The plan has always known `tier_at_chapter` and never passed it on, so a
    chapter written to depict the protagonist crossing into the story's final
    tier was written by a model that had not been told. The extraction pass
    then honestly read the lower tier out of the prose, and the escalation
    gate failed the arc — after the prose was paid for, for a fact nobody had
    shared with the writer.

    Only stated when it is actionable: a chapter that holds its tier gets one
    line of context, a chapter that crosses gets an instruction.
    """
    tier = (plan.tier_at_chapter or "").strip()
    if not tier:
        return ""

    ladder = " < ".join(bible.power_system.tiers)
    if not previous_tier or previous_tier == tier:
        return (
            f"POWER\nThe protagonist is at {tier} throughout this chapter and "
            f"does not cross to the next rung.\nLadder: {ladder}"
        )
    # "Name the rung" because the extraction pass reads what is said: every
    # measured crossing that named its new tier was recorded correctly, and
    # both that did not were read one rung low.
    return (
        f"POWER\nThis chapter is where the protagonist crosses from "
        f"{previous_tier} to {tier}. Show the crossing on the page — what it "
        "costs, what it changes, what he can do after that he could not "
        f"before. Do not leave it implied. Name the new rung, {tier}, in the "
        f"narration at the moment he reaches it.\nLadder: {ladder}"
    )


def _threads_note(owed: Sequence[ThreadRegistryEntry], chapters_left: int) -> str:
    """What this arc still owes the viewer, and how much room is left to pay.

    The registry has always held every question's deadline, and neither
    chapter pass was told it. The prose saw open questions only as an undated
    list, so a question due in arc 3 closed in arc 6 and two others never
    closed at all — found by the closure gate after the prose was paid for.
    """
    if not owed:
        return ""
    lines = [
        "OWED BY THE END OF THIS ARC",
        *(f"- {t.label}: {t.question}" for t in owed),
    ]
    if chapters_left == 1:
        lines.append(
            "\nThis is the arc's last chapter. Answer each of these on the page "
            "in this chapter, in a scene that states the answer plainly, not a "
            "hint that one is coming."
        )
    elif chapters_left > 1:
        lines.append(
            f"\n{chapters_left} chapters left in this arc, including this one. "
            "Answer them here if the beats allow; otherwise set them up so the "
            "arc's last chapter can."
        )
    else:
        lines.append("\nAnswer each of these on the page before the arc ends.")
    return "\n".join(lines)


def _clamp_tiers(plans: ChapterOutline, bible: StoryBible, arc: Arc) -> None:
    """Pull any off-ladder, out-of-arc or backward tier back into range.

    Plans come out non-decreasing within the arc: a step back is raised to
    the plan before it.

    A wrong tier here would fail the escalation gate much later, after the
    prose is paid for. Correcting it costs nothing and is logged, which beats
    spending a regeneration on a label.

    The arc's last chapter is set to `tier_end`, because the gate holds the
    arc to it. A last chapter planned a rung short — "his tier during this
    chapter" read as the one the climax starts from — was told it "does not
    cross", recorded exactly what it was told, and failed the gate
    structurally with no repair path. Aimed here, the tier note, the crossing
    repair and the gate all name the same rung.
    """
    tiers = bible.power_system.tiers
    index = {t: i for i, t in enumerate(tiers)}
    lo = index.get(arc.tier_start, 0)
    hi = index.get(arc.tier_end, len(tiers) - 1)

    for plan in plans.chapters:
        if plan.tier_at_chapter not in index:
            # Read the offending value before overwriting it, or the warning
            # names the replacement and reads as "tier 'F' is not on the
            # ladder; using F".
            rejected = plan.tier_at_chapter
            plan.tier_at_chapter = arc.tier_start
            log.warning(
                "%s: tier %r is not on the ladder; using %s",
                plan.chapter_id,
                rejected,
                arc.tier_start,
            )
            continue
        clamped = min(max(index[plan.tier_at_chapter], lo), hi)
        if clamped != index[plan.tier_at_chapter]:
            log.warning(
                "%s: tier %r is outside arc range %s..%s; clamped to %s",
                plan.chapter_id,
                plan.tier_at_chapter,
                arc.tier_start,
                arc.tier_end,
                tiers[clamped],
            )
            plan.tier_at_chapter = tiers[clamped]

    # PRD 6.4 / AC10: the tier never goes down. Clamping kept a step back
    # inside the arc, and `_tier_note` then told the prose to "cross" down a
    # rung, which the escalation gate fails after the prose is paid for.
    floor = lo
    for plan in plans.chapters:
        rank = index.get(plan.tier_at_chapter)
        if rank is None:  # an arc whose own tier is off the ladder
            continue
        if rank < floor:
            log.warning(
                "%s: tier %r steps back from %s, an earlier plan's; raised to %s",
                plan.chapter_id,
                plan.tier_at_chapter,
                tiers[floor],
                tiers[floor],
            )
            plan.tier_at_chapter = tiers[floor]
        floor = max(floor, index[plan.tier_at_chapter])

    if plans.chapters and arc.tier_end in index:
        last = plans.chapters[-1]
        if last.tier_at_chapter != arc.tier_end:
            log.warning(
                "%s: tier %r is short of where %s ends; the arc's last chapter "
                "is planned at %s",
                last.chapter_id,
                last.tier_at_chapter,
                arc.arc_id,
                arc.tier_end,
            )
            last.tier_at_chapter = arc.tier_end


def _arc_threads(outline: Outline | None, arc: Arc) -> str:
    """The registry questions this arc must answer and the ones it opens.

    Plans used to be drawn up without the registry, so an arc's last chapter
    had no beat answering a question due in that arc and the prose had
    nothing to dramatise.
    """
    if outline is None:
        return ""
    due = outline.threads_due_in(arc.arc_id)
    opens = outline.threads_opening_in(arc.arc_id)
    lines: list[str] = []
    if due:
        lines += [
            "This arc must answer, on the page:",
            *(f"- {t.label}: {t.question}" for t in due),
            "Give each its own beat in which the answer is stated, normally in "
            "the arc's last chapter where the climax lands.",
        ]
    if opens:
        lines += [
            *([""] if lines else []),
            "This arc opens:",
            *(f"- {t.label}: {t.question}" for t in opens),
        ]
    return "\nTHREADS\n\n" + "\n".join(lines) + "\n" if lines else ""


def _chapter_outline_prompt(
    bible: StoryBible,
    arc: Arc,
    words_per_chapter: int,
    is_final_arc: bool,
    *,
    outline: Outline | None = None,
    opens_story: bool = False,
) -> str:
    cast = "\n".join(f"- {c.name} ({c.role})" for c in bible.characters)
    opening = _opening_plan_note(bible) if opens_story else ""
    # Stated both ways. Silence on non-final arcs let "the last chapter" read
    # as the last of *this* arc — where the climax lands, so it looks like an
    # ending — and a live run lost arc_4 to two blank cliffhangers in a row.
    final_note = (
        "\nThis is the story's final arc. Its last chapter needs no cliffhanger; "
        "every earlier chapter still does."
        if is_final_arc
        else "\nThe story continues after this arc, so every chapter here needs "
        "a cliffhanger — its last one too. Land the arc's climax, then open the "
        "question the next arc answers."
    )
    return f"""\
BLUEPRINT

{bible.title}
{bible.logline}
Setting: {bible.world.setting}
Power ladder: {" < ".join(bible.power_system.tiers)}
Cost of power: {bible.power_system.cost_of_power}

Cast:
{cast}

These are the only named characters in this story. Anyone else, including this
arc's antagonist if it is not one of them, is referred to by role in every
field, never by a new name.

THIS ARC — {arc.arc_id}: {arc.title}

Goal: {arc.goal}
Antagonist: {arc.antagonist}
Escalation: {arc.escalation}
Climax: {arc.climax}
Payoff: {arc.payoff}
Tier: {arc.tier_start} -> {arc.tier_end}
Stakes: {arc.stakes_start} -> {arc.stakes_end}
{_arc_threads(outline, arc)}{opening}
TARGET

{arc.chapter_count} chapters, about {words_per_chapter} words of narration each.
{final_note}
Break this arc into exactly {arc.chapter_count} chapters.
"""


#: The id of the whole story's first chapter. Chapter ids run story-wide,
#: across parts (`first_chapter_index` counts every plan before the arc), so
#: a later part's first chapter is never this one.
STORY_OPENING_CHAPTER = "ch_01"


def is_story_opening(plan: ChapterPlan) -> bool:
    """Whether `plan` is the first chapter of the whole story (part 1's)."""
    return plan.chapter_id == STORY_OPENING_CHAPTER


def _opening_plan_note(bible: StoryBible) -> str:
    """The cold open, for the plans of the story's first arc.

    The blueprint's hook (PRD 6.2) was shown to the arc outline and to
    nothing after it, so the first chapter was planned and written without
    the image the story was designed to open on.
    """
    return (
        "\nOPENING\n\n"
        f"This arc opens the whole story. Its cold open: {bible.hook}\n"
        "Plan the first chapter's first beat as that hook: the specific image "
        "or question a viewer meets first, before any context.\n"
    )


def _opening_scene_note(bible: StoryBible) -> str:
    """How the story's first scene opens: on the hook, at full strength.

    PRD AC14 asks for a hook "under 25 words", while §6.5 holds every scene
    to 25-50. The operator decided that the hook's quality matters more than
    a word limit, so the scene keeps the normal band and is asked to be the
    most gripping thing in the story instead of the shortest.
    """
    return (
        "THE STORY'S OPENING SCENE\n"
        "This is the first chapter of the whole story, and its first scene is "
        "the first thing a viewer hears. Open scene 1 on the blueprint's hook:\n"
        f"{bible.hook}\n\n"
        "Make it the most gripping, specific image or question you can: "
        "concrete, strange, and asking something the viewer needs answered. "
        "No throat-clearing — no weather, no backstory, no introductions, no "
        "summary before it. Keep it within the normal scene length; what holds "
        "the viewer is the writing, not the brevity. Mark it emphasis hook."
    )


# ---------------------------------------------------------------------------
# Pass 1d — chapter prose
# ---------------------------------------------------------------------------


@dataclass
class ChapterResult:
    chapter: Chapter
    draft: DraftChapter
    next_scene_number: int
    unresolved_names: list[str] = field(default_factory=list)

    @property
    def word_count(self) -> int:
        return self.chapter.word_count


def generate_chapter(
    bible: StoryBible,
    arc: Arc,
    plan: ChapterPlan,
    *,
    provider: LLMProvider,
    model: str,
    scenes_target: int,
    words_target: int,
    first_scene_number: int = FIRST_SCENE_ID,
    ledger_text: str = "",
    previous_tail: str = "",
    banned_phrases: list[str] | None = None,
    fix_instructions: list[str] | None = None,
    fix_reason: str = "audit",
    previous_tier: str = "",
    threads_owed: Sequence[ThreadRegistryEntry] = (),
    chapters_left_in_arc: int = 0,
    costs: CostTracker | None = None,
    retry: RetryConfig | None = None,
    max_scenes: int | None = None,
    looks: Mapping[str, Look] | None = None,
    operator_notes: str = "",
) -> ChapterResult:
    """Write one chapter's narration and image prompts.

    `fix_instructions` carries contradictions the consistency audit found in a
    previous attempt at this same chapter. `threads_owed` is what this arc must
    still answer, and `chapters_left_in_arc` counts this chapter.

    `fix_reason="regen"` is `mnp-story regen-chapter`: the operator asked for
    the chapter again, and `operator_notes` is what they want changed, shown
    ahead of what the replaced draft must keep.

    `max_scenes` is the most the chapter may hold so that its part still fits
    one bundle (`duration.scene_ceiling`): checked here, where a repair can
    still fix it, and stated in the prompt when it is close to the target.

    `looks` is each cast member's look as the record stands before this
    chapter, by cast name (`ledger.current_looks`); a name it lacks is shown
    as the blueprint describes them.
    """
    costs = costs or CostTracker()
    system = _prompt("chapter_system.md")
    user = _chapter_prompt(
        bible,
        arc,
        plan,
        scenes_target=scenes_target,
        max_scenes=max_scenes,
        words_target=words_target,
        ledger_text=ledger_text,
        previous_tail=previous_tail,
        banned_phrases=banned_phrases or [],
        fix_instructions=fix_instructions or [],
        fix_reason=fix_reason,
        previous_tier=previous_tier,
        threads_owed=threads_owed,
        chapters_left_in_arc=chapters_left_in_arc,
        looks=looks,
        operator_notes=operator_notes,
    )

    draft, _ = generate_validated(
        DraftChapter,
        provider=provider,
        model=model,
        system=system,
        user=user,
        stage="chapter",
        costs=costs,
        retry=retry,
        validate=_scene_cap(max_scenes),
        cache_prefix=system,
        what=f"{plan.chapter_id} prose",
    )
    return assemble_chapter(draft, bible, plan, first_scene_number)


def _scene_cap(max_scenes: int | None):
    """A draft over `max_scenes`, as a problem a repair can act on."""
    if max_scenes is None:
        return None

    def check(draft: DraftChapter) -> list[str]:
        if len(draft.scenes) <= max_scenes:
            return []
        return [
            f"scenes: {len(draft.scenes)} scenes, and this chapter may hold at most "
            f"{max_scenes}. Tell the same chapter in fewer, longer scenes."
        ]

    return check


def assemble_chapter(
    draft: DraftChapter,
    bible: StoryBible,
    plan: ChapterPlan,
    first_scene_number: int,
) -> ChapterResult:
    """Turn a draft into a contract `Chapter`, allocating scene ids."""
    scenes: list[Scene] = []
    unresolved: list[str] = []
    number = first_scene_number

    for draft_scene in draft.scenes:
        present: list[str] = []
        for name in draft_scene.characters_present:
            resolved = resolve_character(name, bible, among=plan.characters_present)
            if resolved is None:
                if name not in unresolved:
                    unresolved.append(name)
                continue
            if resolved not in present:
                present.append(resolved)

        scenes.append(
            Scene(
                scene_id=f"{number:04d}",
                narration=draft_scene.narration,
                image_prompt=draft_scene.image_prompt,
                # Truncated to the conditioning cap: beyond two references the
                # identities blend and both faces degrade (PRD 8.5).
                characters_in_scene=present[:4],
                beat_index=draft_scene.beat_index,
                emphasis=draft_scene.emphasis,
            )
        )
        number += 1

    if unresolved:
        log.warning("%s: dropped unknown character names %s", plan.chapter_id, unresolved)
        # Worded apart from the invented ones: a name sharing a word with the
        # cast is a cast member these scenes will be drawn without.
        for name in unresolved:
            if near := partial_matches(name, bible):
                log.warning(
                    "%s: %r shares a name with %s but matches none of them "
                    "uniquely; scenes naming it are drawn without that portrait",
                    plan.chapter_id,
                    name,
                    " and ".join(near),
                )

    chapter = Chapter(
        chapter_id=plan.chapter_id,
        title=plan.title,
        arc_id=plan.arc_id or None,
        cliffhanger=plan.cliffhanger or None,
        scenes=scenes,
    )
    return ChapterResult(
        chapter=chapter,
        draft=draft,
        next_scene_number=number,
        unresolved_names=unresolved,
    )


def chapter_tail(chapter: Chapter, scenes: int = 2) -> str:
    """The last few scenes' narration, for a seamless handoff to the next call."""
    return "\n\n".join(s.narration for s in chapter.scenes[-scenes:])


def _cast_block(
    bible: StoryBible, plan: ChapterPlan, looks: Mapping[str, Look] | None = None
) -> str:
    """The chapter's cast, and the names it may use for anyone else: none.

    The plan narrows the cast to whoever the outline expects on the page, which
    keeps the prompt short but leaves the model without a name for a character
    it legitimately needs — and a model short of a name invents one. So the
    rest of the cast is listed too, by name only: enough to be reachable,
    not enough to crowd out the scene.

    The closing rule is the point. Names invented here are dropped by
    `assemble_chapter`, because the pipeline has no reference portrait for
    someone who is not in the blueprint, so the narration keeps a person the
    image never draws.

    Each character on the page is shown with the cue of the look they have
    now (PRD 8.3), and one whose look an earlier chapter changed for good is
    shown that look in full: production draws them from the active look's
    portrait, so prose and image prompts still written to the blueprint after
    a chapter-three scar would describe someone the images no longer show.
    A look still the blueprint's is carried by its cue alone, as it always
    was — sixty words of appearance per character crowd out the shot, and
    invite image prompts that restate it.
    """
    present = {n.casefold() for n in plan.characters_present}
    here = [c for c in bible.characters if not present or c.name.casefold() in present]
    if not here:
        here = list(bible.characters)
    elsewhere = [c for c in bible.characters if c not in here]
    looks = looks or {}

    lines = ["CAST IN THIS CHAPTER"]
    changed = False
    for character in here:
        look = looks.get(character.name) or Look(character.appearance, character.identity_cue)
        lines.append(f"- {character.name} — cue: {look.identity_cue}")
        if look.since:
            changed = True
            delta = f" ({look.delta})" if look.delta else ""
            lines.append(f"  looks, since {look.since}{delta}: {look.appearance}")
    if changed:
        lines.append(
            "\nA look given in full changed for good in an earlier chapter and is "
            "how they are drawn now. Keep the narration true to it; in image "
            "prompts use the cue, never the description."
        )
    if elsewhere:
        lines.append(
            "\nElsewhere in the cast, if one of them belongs in a scene: "
            + ", ".join(c.name for c in elsewhere)
        )
    lines.append(
        "\nThese are the only named characters in this story. Anyone else is "
        "referred to by role — the harbour clerk, the older guard — never by "
        "an invented name."
    )
    return "\n".join(lines)


def _chapter_prompt(
    bible: StoryBible,
    arc: Arc,
    plan: ChapterPlan,
    *,
    scenes_target: int,
    words_target: int,
    ledger_text: str,
    previous_tail: str,
    banned_phrases: list[str],
    fix_instructions: list[str],
    fix_reason: str = "audit",
    previous_tier: str = "",
    threads_owed: Sequence[ThreadRegistryEntry] = (),
    chapters_left_in_arc: int = 0,
    max_scenes: int | None = None,
    looks: Mapping[str, Look] | None = None,
    operator_notes: str = "",
) -> str:
    cast = _cast_block(bible, plan, looks)

    beats = "\n".join(f"{i}. {b}" for i, b in enumerate(plan.beats))
    guardrails = "\n".join(f"- {g}" for g in bible.tone_guardrails) or "- none"

    # The arc's goal and the cost of power are in PRD 6.5's prompt table and
    # were sent to the chapter plans but never to the prose: a chapter knew
    # where its arc peaks but not what it is for, and the ladder but not what
    # climbing it costs.
    blocks = [
        f"VOICE\n{bible.narration_voice}\n\nTone guardrails:\n{guardrails}",
        f"WORLD\n{bible.world.setting}\nRules: {'; '.join(bible.world.rules) or 'none'}\n"
        f"Cost of power: {bible.power_system.cost_of_power}",
        cast,
        f"ARC {arc.arc_id}: {arc.title}\nGoal of the arc: {arc.goal}\n"
        f"Climax of the arc: {arc.climax}",
        f"CHAPTER {plan.chapter_id}: {plan.title}\n{plan.summary}\n\nBeats:\n{beats}",
    ]
    # Only the story's first chapter: a later part's first chapter continues
    # the story and is never a cold open.
    if is_story_opening(plan):
        blocks.append(_opening_scene_note(bible))
    if tier_note := _tier_note(plan, bible, previous_tier):
        blocks.append(tier_note)
    if threads_note := _threads_note(threads_owed, chapters_left_in_arc):
        blocks.append(threads_note)
    if plan.cliffhanger:
        blocks.append(f"END ON\n{plan.cliffhanger}")
    if ledger_text:
        blocks.append(f"CONTINUITY SO FAR\n{ledger_text}")
    if previous_tail:
        blocks.append(
            f"PREVIOUS CHAPTER ENDED\n{previous_tail}\n\nContinue from there. No recap."
        )
    if banned_phrases:
        blocks.append(
            "ALREADY OVERUSED — do not use these\n"
            + "\n".join(f"- {p}" for p in banned_phrases[:20])
        )
    if fix_reason == "regen":
        # `regen-chapter`: asked for by a person, with their reason first.
        # The replaced draft's keeps follow — the chapters after it were
        # written against it — under a heading that does not call the draft
        # a failure it may never have been.
        said = [
            "THIS CHAPTER IS BEING WRITTEN AGAIN, AT THE OPERATOR'S REQUEST",
        ]
        if operator_notes.strip():
            said.append(f"What the operator wants changed:\n{operator_notes.strip()}")
        if fix_instructions:
            said.append(
                "Keep every point marked keep: — the chapters after this one were "
                "written against it — and fix every other point:\n"
                + "\n".join(f"- {f}" for f in fix_instructions)
            )
        said.append(
            "Write the chapter again as the operator asks. Keep everything the "
            "notes do not ask you to change."
        )
        blocks.append("\n\n".join(said))
    elif fix_instructions:
        # Placed last, immediately before the target, so the corrections are
        # the final thing read rather than buried above the world-building.
        # The heading has to match the fault: telling a model its chapter
        # "contradicted the record" when the real complaint is a missing
        # cliffhanger sends it looking for the wrong thing entirely.
        if fix_reason == "gates":
            heading = "A PREVIOUS DRAFT OF THIS CHAPTER FAILED REVIEW — MUST FIX"
            closing = (
                "Write the chapter again without those faults. Keep everything "
                "that was not at fault."
            )
        else:
            heading = "A PREVIOUS DRAFT OF THIS CHAPTER CONTRADICTED THE RECORD"
            closing = (
                "Write the chapter again without those contradictions. Keep "
                "everything that was not at fault."
            )
        blocks.append(
            heading + "\n" + "\n".join(f"- {f}" for f in fix_instructions) + "\n\n" + closing
        )
    # A cap the model is not shown must sit well clear of the target
    # (`duration.HIDDEN_BOUND_SHARE`); one close to it is said out loud.
    stated = (
        f" (never more than {max_scenes})"
        if max_scenes and scenes_target > HIDDEN_BOUND_SHARE * max_scenes
        else ""
    )
    blocks.append(
        f"TARGET\nAbout {scenes_target} scenes{stated}, {words_target} words of narration "
        f"in total.\n\nWrite this chapter."
    )
    return "\n\n".join(blocks)
