"""Pass 1b — the arc outline. PRD section 6.3.

Since the bible no longer scripts an ending (§6.2), this is the pass that fixes
the story's trajectory: every arc's climax, payoff, and tier are committed here
before a word of prose exists. That makes its validation load-bearing — a
broken escalation ladder caught here costs one LLM call, and caught after
generation costs the whole run.

Validation is cross-field and needs the bible and the duration plan, so it
cannot live on the Pydantic model. It returns problems as text rather than
raising, because the repair round-trip needs to tell the model exactly what to
fix.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import StoryGenerationError, StoryStructureError
from mnp_core.infra.retry import RetryConfig
from pydantic import ValidationError

from mnp_story.duration import CHAPTER_COUNT_TOLERANCE, DurationPlan, plan_problems
from mnp_story.generate import call_counted
from mnp_story.models import Outline, StoryBible
from mnp_story.providers.llm.base import LLMProvider
from mnp_story.schemas import json_schema_for

log = logging.getLogger(__name__)

PROMPT_DIR = Path(__file__).parent / "prompts"

#: `CHAPTER_COUNT_TOLERANCE`: chapter totals need not match the plan exactly —
#: an arc is a story unit, not an arithmetic one — but drifting far off target
#: moves the finished runtime outside the tolerance G2 is measured against.
#: Defined with the plan, which leaves room for it (`duration.plan_problems`).


@dataclass
class OutlineResult:
    outline: Outline
    attempts: int = 1
    warnings: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.warnings is None:
            self.warnings = []


def validate_outline(
    outline: Outline,
    bible: StoryBible,
    plan: DurationPlan,
    *,
    arcs_range: tuple[int, int] | None = None,
) -> list[str]:
    """Every structural problem, phrased so a model can act on it.

    Returns text rather than raising: the caller feeds these straight into a
    repair prompt, and a list beats an exception that stops at the first fault.

    `arcs_range` is the `story.arcs` the outline was asked for (PRD 6.3: arc
    count within it). Only a freshly generated outline is judged against it:
    `generate_outline` passes it, and a resume reads its checkpointed outline
    and never comes here, so a run already in flight is not stranded.
    """
    problems: list[str] = []
    tiers = bible.power_system.tiers
    index = {t: i for i, t in enumerate(tiers)}
    arcs = outline.arcs

    # -- the arc count -----------------------------------------------------
    # The range used to reach only the prompt, so two arcs asked for as five
    # to eight were accepted on the first attempt.
    if arcs_range is not None:
        lo, hi = arcs_range
        if not lo <= len(arcs) <= hi:
            wanted = f"exactly {lo}" if lo == hi else f"between {lo} and {hi}"
            problems.append(
                f"the outline has {len(arcs)} arcs; the story asks for {wanted}. "
                "Restructure it into that many arcs, keeping the tier ladder "
                "and the chapter total."
            )

    # -- the escalation ladder -------------------------------------------
    for arc in arcs:
        for field_name in ("tier_start", "tier_end"):
            value = getattr(arc, field_name)
            if value not in index:
                problems.append(
                    f"{arc.arc_id}: {field_name} is {value!r}, which is not one of "
                    f"the power system tiers {tiers}. Use one of those strings exactly."
                )

    ranked = [a for a in arcs if a.tier_start in index and a.tier_end in index]

    for arc in ranked:
        if index[arc.tier_end] < index[arc.tier_start]:
            problems.append(
                f"{arc.arc_id}: tier goes backwards, {arc.tier_start!r} -> "
                f"{arc.tier_end!r}. The protagonist may not weaken."
            )
        elif index[arc.tier_end] == index[arc.tier_start]:
            problems.append(
                f"{arc.arc_id}: starts and ends on tier {arc.tier_start!r}. Every "
                "arc must gain at least one tier."
            )

    for previous, following in pairwise(ranked):
        if previous.tier_end != following.tier_start:
            problems.append(
                f"{following.arc_id}: tier_start is {following.tier_start!r} but "
                f"{previous.arc_id} ended on {previous.tier_end!r}. Each arc must "
                "begin where the previous one finished."
            )

    if ranked and index[ranked[-1].tier_end] <= index[ranked[0].tier_start]:
        problems.append(
            f"the story ends on tier {ranked[-1].tier_end!r}, no higher than it "
            f"began ({ranked[0].tier_start!r}). There is no overall escalation."
        )

    # -- stakes ------------------------------------------------------------
    for arc in arcs:
        if arc.stakes_end <= arc.stakes_start:
            problems.append(
                f"{arc.arc_id}: stakes_end ({arc.stakes_end}) must exceed "
                f"stakes_start ({arc.stakes_start})."
            )

    # -- threads -----------------------------------------------------------
    arc_count = len(arcs)
    for thread in outline.thread_registry:
        if thread.opened_in_arc > arc_count or thread.must_close_by_arc > arc_count:
            problems.append(
                f"thread {thread.label!r} references an arc beyond the {arc_count} that exist."
            )
        elif thread.must_close_by_arc < thread.opened_in_arc:
            problems.append(
                f"thread {thread.label!r} must close in arc "
                f"{thread.must_close_by_arc} but does not open until arc "
                f"{thread.opened_in_arc}."
            )
    if not outline.thread_registry:
        problems.append(
            "thread_registry is empty. The story owes the viewer at least one "
            "open question to follow."
        )

    problems.extend(_part_payoff_problems(outline, plan))

    # -- length ------------------------------------------------------------
    total = outline.total_chapters
    # The whole story, not one part. The outline is generated once and then
    # split on arc boundaries, so validating it against a single part's
    # chapter count would reject every multi-part outline out of hand.
    target = plan.story_chapter_count
    if target and abs(total - target) / target > CHAPTER_COUNT_TOLERANCE:
        problems.append(
            f"chapter_count sums to {total} against a target of {target}. "
            f"Redistribute so the total is near {target}."
        )

    # Each part is one bundle, and the contract bounds what one holds. Cut on
    # arc boundaries, a part can land well past its share, and it used to be
    # found out building the bundle — after the part's prose was bought.
    try:
        split = outline.assign_parts(plan.parts)
    except ValueError:
        split = None  # reported by the payoff check, or unsplittable anyway
    if split:
        counts = [sum(a.chapter_count for a in arcs) for arcs in split]
        problems.extend(plan_problems(plan, part_chapters=counts))

    return problems


def generate_outline(
    bible: StoryBible,
    plan: DurationPlan,
    *,
    provider: LLMProvider,
    model: str,
    costs: CostTracker | None = None,
    retry: RetryConfig | None = None,
    arcs_range: tuple[int, int] = (5, 8),
) -> OutlineResult:
    """Produce a validated arc outline, with one repair round-trip."""
    costs = costs or CostTracker()
    schema = json_schema_for(Outline)
    system = (PROMPT_DIR / "outline_system.md").read_text(encoding="utf-8")
    user = _build_user_prompt(bible, plan, arcs_range)

    problems: list[str] = []
    outline: Outline | None = None
    schema_failed = False

    for attempt in (1, 2):
        prompt = user if attempt == 1 else _repair_prompt(user, problems)
        result = call_counted(
            lambda p=prompt: provider.complete_json(
                system=system, user=p, schema=schema, model=model
            ),
            costs=costs,
            stage="outline" if attempt == 1 else "outline_repair",
            retry=retry,
        )

        try:
            outline = Outline.model_validate(result.data).finalise()
        except ValidationError as exc:
            problems = [
                f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()[:12]
            ]
            schema_failed = True
            log.warning("outline attempt %d failed schema validation", attempt)
            continue

        schema_failed = False
        problems = validate_outline(outline, bible, plan, arcs_range=arcs_range)
        if not problems:
            return OutlineResult(outline=outline, attempts=attempt)

        # Named, not counted — see the same log line in `generate.py`. A
        # successful repair otherwise leaves no record of what was wrong.
        log.warning("outline attempt %d rejected: %s", attempt, "; ".join(problems))

    # PRD 10.1: a reply still schema-invalid after its repair is a generation
    # failure (exit 5), as the bible's is. Only an outline that parsed and
    # then broke a structural rule is a structure failure (exit 11).
    if schema_failed:
        raise StoryGenerationError(
            "arc outline failed schema validation after its repair. Last errors:\n"
            + "\n".join(f"- {p}" for p in problems)
        )
    raise StoryStructureError(
        "arc outline failed structural validation twice:\n"
        + "\n".join(f"- {p}" for p in problems)
    )


def _part_payoff_problems(outline: Outline, plan: DurationPlan) -> list[str]:
    """Every part must answer at least one of the questions it is carrying.

    A part is a whole video. One that opens questions and closes none of them
    is three hours of setup, and the viewer has no reason to believe the next
    one will be different. A measured nine-hour outline put every thread
    deadline in parts two and three and left part one paying off nothing.

    Checked here because it is repairable here: a regenerated outline is
    $0.23 against roughly $34 of prose built on a part that never lands.
    """
    if plan.parts <= 1 or not outline.thread_registry:
        return []

    try:
        buckets = outline.assign_parts(plan.parts)
    except ValueError as exc:
        return [str(exc)]

    part_of_arc = {
        arc.arc_id: number for number, arcs in enumerate(buckets, start=1) for arc in arcs
    }
    closes_in: dict[int, int] = {}
    for thread in outline.thread_registry:
        number = part_of_arc.get(outline.arc_id_for(thread.must_close_by_arc))
        if number:
            closes_in[number] = closes_in.get(number, 0) + 1

    problems: list[str] = []
    for number, arcs in enumerate(buckets, start=1):
        if closes_in.get(number):
            continue
        last = arcs[-1].chapter_count and sum(a.chapter_count for a in arcs)
        problems.append(
            f"part {number} of {plan.parts} (arcs "
            f"{', '.join(a.arc_id for a in arcs)}, {last} chapters) closes no "
            "thread. Every part is a whole video and must answer at least one "
            "of the questions it raised — move a must_close_by_arc into it, or "
            "register a question it can answer."
        )
    return problems


def _build_user_prompt(
    bible: StoryBible, plan: DurationPlan, arcs_range: tuple[int, int]
) -> str:
    lo, hi = arcs_range
    cast = "\n".join(
        f"- {c.name} ({c.role}): wants {c.want}; flaw: {c.flaw}" for c in bible.characters
    )
    rules = "\n".join(f"- {r}" for r in bible.world.rules) or "- none stated"
    # Parts are cut on arc boundaries, so the arcs themselves decide where
    # each video ends. Saying so gets arcs sized to carry a part's weight
    # instead of arcs that happen to be adjacent.
    parts_note = (
        ""
        if plan.parts <= 1
        else (
            f"\n\nThis story is delivered as {plan.parts} videos of about "
            f"{plan.target_duration_s // 60} minutes each. The split falls on "
            "arc boundaries, so each arc's payoff may be the last thing a "
            "viewer sees for a while — make every one of them land.\n"
            "Spread the thread deadlines across the parts. Every part must "
            "answer at least one registered question, or it is three hours of "
            "setup with nothing paid off."
        )
    )
    return f"""\
BLUEPRINT

Title: {bible.title}
Logline: {bible.logline}
Hook: {bible.hook}
Central conflict: {bible.central_conflict}

Setting: {bible.world.setting}
World rules:
{rules}

Power system: {bible.power_system.name}
Tiers, weakest to strongest (use these exact strings):
{" < ".join(bible.power_system.tiers)}
Cost of power: {bible.power_system.cost_of_power}

Cast:
{cast}

TARGET

Arcs: between {lo} and {hi}.
Chapters: {plan.story_chapter_count} in total, roughly {plan.words_per_chapter} words each.
Total runtime: about {plan.story_duration_s // 60} minutes.{parts_note}

Divide this story into arcs. Commit to where each one peaks and what it costs.
Do not write how the story ends.
"""


def _repair_prompt(user: str, problems: list[str]) -> str:
    return (
        f"{user}\n\nYOUR PREVIOUS OUTLINE HAD STRUCTURAL PROBLEMS\n"
        + "\n".join(f"- {p}" for p in problems)
        + "\n\nReturn a corrected outline. Fix exactly these; leave everything "
        "else as it was."
    )
