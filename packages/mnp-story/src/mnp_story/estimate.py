"""What a run will cost and how long it will take, before it starts.

A three-part story is roughly eighty dollars and the better part of a day.
Finding that out from the invoice is not a workflow, so both `estimate` and
`generate --dry-run` project it up front from this one model.

**The figures are measured, not modelled, and they are measured on a run that
went wrong in the ordinary ways.** An earlier version of this table came from
two untroubled chapters and ran two to three times low, which turned a
seventy-seven dollar story into a thirty-four dollar promise. The numbers
below are averages over two ten-chapter runs that spent six and five
regenerations, so they already carry the cost of a normal amount of trouble. A
projection that assumes nothing goes wrong is not an estimate, it is a best
case wearing an estimate's clothes.

**They hold for one configuration.** Effort alone moved a chapter call from
3.6 to 15 minutes on the same prompt, so a figure measured at one model and
effort says little about another. `measured` is true only for the one below.

**Two passes are not measured yet**, and every line says which it is
(`Line.basis`): ledger compaction (PRD 6.6) is priced from token arithmetic,
and the reconciliation audit of arcs written in parallel (PRD 6.9) at the
measured per-chapter audit call. No measured run has made either.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from mnp_story.compaction import LIST_ITEMS_ASKED, LIST_KEEP
from mnp_story.duration import DurationPlan, format_duration
from mnp_story.ledger import COMPACTION_TARGET, LEDGER_TOKEN_BUDGET
from mnp_story.models import MAX_STATE_ITEMS

#: What the tables below were measured on. Kept equal to the runner's
#: defaults by test_estimate.py, so a new default cannot quietly inherit
#: numbers measured on something else.
MEASURED_BACKEND = "claude_cli"
MEASURED_MODEL = "claude-opus-5-5"
MEASURED_EFFORT = "high"

#: Per-call cost in USD: the average of two measured 10-chapter two-part
#: stories (five arcs) on `claude_cli`, every pass on Opus 5.5 at effort
#: high. lamplighter_opus_high cost $19.53 across 49 calls, including six
#: regenerations; courier_of_secrets $22.25 across 49 calls, including five.
#: Each figure is the mean of the two runs' per-unit costs. Per-chapter
#: figures are a stage total over ten chapters, so audit rewrites and
#: gate-round rewrites are in them; ledger includes its repair calls.
MEASURED_USD = {
    "bible": 0.22,
    "originality": 0.13,
    "outline": 0.23,
    "chapter_outline": 0.12,
    "chapter": 1.45,
    "ledger": 0.24,
    "audit": 0.28,
}

#: Regenerations those runs spent per chapter: six and five over ten, 0.55 on
#: average. Already inside the per-chapter figures above, so never added on
#: top — it is what the runner's default regeneration budget is sized from,
#: so the repairs an estimate prices in are repairs the run is allowed to
#: make. A fixed six priced twenty-seven into a forty-five-chapter quote and
#: allowed six.
MEASURED_REGENERATIONS_PER_CHAPTER = 0.55

#: Wall-clock seconds per unit, first run: 1 h 52 min (the second took about
#: as long, so these were not re-averaged). Bible and originality
#: were timed together (66 s), and so were a chapter's prose, ledger and
#: audit including every rewrite (639 s a chapter); those two totals are
#: measured and their split is apportioned. A chapter's JSON is under 10k
#: tokens, and the rest of a call's output is reasoning, which is why effort
#: moves this figure more than anything else does.
MEASURED_SECONDS = {
    "bible": 46.0,
    "originality": 20.0,
    "outline": 65.0,
    "chapter_outline": 37.0,
    "chapter": 540.0,
    "ledger": 40.0,
    "audit": 60.0,
}

#: Cost and time against the measured `claude_cli` figures. **The `anthropic`
#: factors are derived, not measured**: no run has been made through that
#: backend, so `measured` is false for it wherever it is shown.
#:
#: Cost, 0.85. The measured average call — 683,219 output tokens over 49
#: calls, with the run's cache mix — was 13,943 output tokens, 22,797 written
#: to cache and 7,870 read: $0.394 at Opus 5.5 list, $0.279 of it output.
#: Output is the same on either backend for the same model, effort and
#: prompt; the prompt is what differs. The CLI's 30,667 prompt tokens a call
#: include Claude Code's own system prompt (~24,700 on a fresh default call,
#: fewer with its tools off). The API is sent only the story's prompt, ~11k
#: tokens a call as reckoned from the pass prompts, with the system prompt a
#: cache breakpoint and the user message at the full input rate: about
#: $0.045, so $0.324 a call, 0.82. Rounded up to 0.85 because the story's
#: prompt is reckoned, not counted; the factor cannot fall below 0.71 (a
#: free prompt) and would be ~1.02 if Claude Code's prompt were no part of
#: the measured calls at all.
#:
#: Time, 0.95. Wall clock is reasoning and output, the same on both; the CLI
#: adds a process start and the prefill of its own prompt — seconds, on
#: calls that averaged 137 s.
BACKEND_FACTORS = {
    "claude_cli": (1.0, 1.0),
    "anthropic": (0.85, 0.95),
    # `antigravity_cli` — agy reports tokens and no dollars, and no run has
    # been made through it, so it is priced at the measured `claude_cli`
    # figures, unscaled, and says `measured: false`. Its calls are booked as
    # of unknown cost and assumed at these same figures against --max-cost
    # (`assumed_call_usd`), so a quote and the ceiling count alike. Replace
    # with measured figures once a run has made them.
    "antigravity_cli": (1.0, 1.0),
    "codex_cli": (1.0, 1.0),  # unmeasured, same fallback as agy
}

#: Per-call cost and time of the passes no measured run has made, and how
#: each was reached (`BASIS`), which every rendering of a line carries.
#:
#: **Compaction (PRD 6.6) is derived from token arithmetic**, at Opus 5.5
#: list: $4 a million in, $20 out, $5 a cache write, $0.20 a cache read.
#: Its input side is taken as the measured average call's, $0.115 — Claude
#: Code's own prompt written to cache plus the story's prompt — since a
#: compaction's prompt, the oldest facts and lists, is about the average
#: story prompt's ~5k tokens. Its output is ~1.5k tokens of merged lines and
#: ~4.5k of reasoning at effort high: 6,000 x $20/M = $0.12. So $0.235 a
#: call, rounded up; and about 60 s at the measured output rate (13,943
#: tokens in 137 s).
#:
#: **The reconciliation audit (PRD 6.9) is approximated** by the measured
#: per-chapter audit call: its prompt carries an arc's record rather than a
#: chapter's prose, which is of the same order. The rewrites it buys come
#: from the shared regeneration budget, which the per-chapter figures
#: already carry.
DERIVED_USD = {"compaction": 0.24, "reconcile": MEASURED_USD["audit"]}
DERIVED_SECONDS = {"compaction": 60.0, "reconcile": MEASURED_SECONDS["audit"]}
BASIS = {"compaction": "derived", "reconcile": "approximated"}

#: How fast the rendered record grows, which decides when compaction is due.
#: Derived from the live ten-chapter run that passed the budget: ~6,270
#: tokens after nine chapters. The first compaction is due once the record
#: passes `LEDGER_TOKEN_BUDGET`; each brings it back to `COMPACTION_TARGET`
#: of the budget, and the next is due once growth refills the gap — about
#: every third chapter after the ninth. Linear growth over-counts, which is
#: the right way to be wrong in a quote: threads close. Nor does it count a
#: compaction made again after a gate rewrite changed what an earlier one
#: covered, which is rare.
RECORD_TOKENS_PER_CHAPTER = 6270 / 9

#: How fast a living character's list grows, which decides when a list is
#: compacted (PRD 6.6): the same live run's protagonist's `knows` passed the
#: forty a prompt shows (`MAX_STATE_ITEMS`) in chapter eight — five a
#: chapter. A list is compacted once it passes forty, down to its newest
#: `LIST_KEEP` as written and at most `LIST_ITEMS_ASKED` merged, and again
#: once growth passes forty again: after the ninth chapter, then about every
#: fourth. It is the same call as the facts' when both are due at one
#: chapter boundary, and a call of its own when not (`compactions_between`).
LIST_ITEMS_PER_CHAPTER = 40 / 8


@dataclass(frozen=True)
class Line:
    """One pass, and what the whole run spends on it."""

    pass_name: str
    calls: int
    usd: float
    seconds: float
    #: `measured`, or how an unmeasured figure was reached (`BASIS`).
    basis: str = "measured"


@dataclass(frozen=True)
class RunEstimate:
    lines: list[Line]
    measured: bool
    #: Chapter regenerations the figures price in, for the chapters in scope.
    regenerations: int = 0
    #: Chapters whose prose is priced — fewer than the story under
    #: `--through-part`, which is the whole point of the flag.
    chapters: int = 0

    @property
    def calls(self) -> int:
        return sum(line.calls for line in self.lines)

    @property
    def usd(self) -> float:
        return sum(line.usd for line in self.lines)

    @property
    def seconds(self) -> float:
        return sum(line.seconds for line in self.lines)

    @property
    def wall_clock(self) -> str:
        return format_duration(self.seconds)


def is_measured(
    backend: str, models: Mapping[str, str] | None = None, effort: str | None = None
) -> bool:
    """Whether these figures were measured on this configuration.

    `None` for models or effort means the defaults, which is what was measured.
    """
    return (
        backend == MEASURED_BACKEND
        and all(m == MEASURED_MODEL for m in (models or {}).values())
        and (effort or MEASURED_EFFORT) == MEASURED_EFFORT
    )


def estimate_run(
    plan: DurationPlan,
    *,
    arcs: int,
    backend: str = "claude_cli",
    run_audit: bool = True,
    run_originality: bool = True,
    through_part: int | None = None,
    models: Mapping[str, str] | None = None,
    effort: str | None = None,
    chapter_workers: int = 1,
) -> RunEstimate:
    """Project a full `generate`, pass by pass.

    `through_part` narrows the prose to the parts that will actually be
    written. The blueprint, outline and every chapter plan still cover the
    whole story, because that is what the runner does — only the prose, which
    is nearly the whole bill, is bought a part at a time.

    The figures are the measured configuration's whatever `models` and
    `effort` say; those only decide whether the result may call itself
    measured. Compaction and, with `chapter_workers` above 1, the
    reconciliation audit are priced as `DERIVED_USD` says.
    """
    chapters = chapters_in_scope(plan, through_part)
    counts = {
        "bible": 1,
        "originality": 1 if run_originality else 0,
        "outline": 1,
        # Planned for the whole story even when only some parts are written:
        # the trajectory is decided end to end before any prose exists.
        "chapter_outline": arcs,
        "chapter": chapters,
        "ledger": chapters,
        "audit": chapters if run_audit else 0,
        "compaction": compactions_between(0, chapters),
        "reconcile": reconcile_calls(
            arcs_written(plan, arcs, chapters),
            chapter_workers=chapter_workers,
            run_audit=run_audit,
        ),
    }
    return estimate_passes(counts, backend=backend, models=models, effort=effort)


def compactions_between(written: int, upto: int) -> int:
    """Compactions due before the prompts of chapters `written`+1 to `upto`.

    One call is due before a chapter's prompt when the record through the
    chapter before it has outgrown the budget (`RECORD_TOKENS_PER_CHAPTER`):
    first after the ninth chapter, then about every third — or when a
    character's list has passed what a prompt shows (`LIST_ITEMS_PER_CHAPTER`):
    first after the ninth, then about every fourth. One call merges both
    when both are due at the same boundary. For a resume, only the ones in
    the stretch it writes.
    """
    facts_first = math.floor(LEDGER_TOKEN_BUDGET / RECORD_TOKENS_PER_CHAPTER) + 1
    facts_step = max(
        1,
        math.ceil(LEDGER_TOKEN_BUDGET * (1 - COMPACTION_TARGET) / RECORD_TOKENS_PER_CHAPTER),
    )
    # A list is compacted once it holds more than a prompt shows, down to
    # what one keeps; the next once growth passes the prompt's cap again.
    lists_first = math.floor(MAX_STATE_ITEMS / LIST_ITEMS_PER_CHAPTER) + 1
    refill = MAX_STATE_ITEMS - LIST_KEEP - LIST_ITEMS_ASKED + 1
    lists_step = max(1, math.ceil(refill / LIST_ITEMS_PER_CHAPTER))
    # The boundaries crossed are the records through `written` .. `upto - 1`.
    low, high = max(written, 0), upto - 1
    due = {
        b
        for first, step in ((facts_first, facts_step), (lists_first, lists_step))
        for b in range(first, high + 1, step)
        if b >= low
    }
    return len(due)


def arcs_written(plan: DurationPlan, arcs: int, chapters: int) -> int:
    """The arcs whose prose `chapters` of the story cover, before an outline
    has said how they fall: the story's share, rounded up."""
    story = plan.story_chapter_count
    if not story or chapters >= story:
        return arcs
    return max(1, min(arcs, math.ceil(arcs * chapters / story)))


def reconcile_calls(arcs: int, *, chapter_workers: int, run_audit: bool) -> int:
    """One reconciliation audit per written arc after the first, when arcs
    are written in parallel and the audit is on (PRD 6.9)."""
    if chapter_workers <= 1 or not run_audit:
        return 0
    return max(0, arcs - 1)


def estimate_passes(
    counts: Mapping[str, int],
    *,
    backend: str = "claude_cli",
    models: Mapping[str, str] | None = None,
    effort: str | None = None,
) -> RunEstimate:
    """Price any number of calls per pass, at the measured per-call figures.

    What a resume buys is not a whole run: some passes are done, and so are
    some chapters. Pricing it as one quoted the blueprint, the outline and
    every chapter plan again, and a ten-chapter run that stopped at chapter
    nine was quoted $19.50 for a resume that buys about $1.80. The caller
    counts what is left (`mnp_story.runner.work_left`); this prices it.
    """
    cost_factor, time_factor = BACKEND_FACTORS.get(backend, (1.0, 1.0))
    usd = {**MEASURED_USD, **DERIVED_USD}
    seconds = {**MEASURED_SECONDS, **DERIVED_SECONDS}
    lines = [
        Line(
            pass_name=name,
            calls=n,
            usd=n * usd[name] * cost_factor,
            seconds=n * seconds[name] * time_factor,
            basis=BASIS.get(name, "measured"),
        )
        for name, n in counts.items()
        if n
    ]
    chapters = int(counts.get("chapter", 0))
    return RunEstimate(
        lines=lines,
        measured=is_measured(backend, models, effort),
        regenerations=math.ceil(MEASURED_REGENERATIONS_PER_CHAPTER * chapters),
        chapters=chapters,
    )


def estimate_outline(
    backend: str = "claude_cli",
    *,
    run_originality: bool = True,
    models: Mapping[str, str] | None = None,
    effort: str | None = None,
) -> RunEstimate:
    """Project the `outline` command: blueprint, originality audit, arcs."""
    cost_factor, time_factor = BACKEND_FACTORS.get(backend, (1.0, 1.0))
    names = ["bible", "originality", "outline"] if run_originality else ["bible", "outline"]
    return RunEstimate(
        lines=[
            Line(n, 1, MEASURED_USD[n] * cost_factor, MEASURED_SECONDS[n] * time_factor)
            for n in names
        ],
        measured=is_measured(backend, models, effort),
    )


#: The measured average call, in USD: 13,943 output tokens, 22,797 written to
#: cache and 7,870 read, at Opus 5.5 list (the arithmetic is in the
#: `BACKEND_FACTORS` comment above). What a call of a stage no table names is
#: assumed to cost.
MEASURED_AVERAGE_CALL_USD = 0.394

#: Each stage `generate.call_counted` books under, and the entry of
#: `MEASURED_USD` / `DERIVED_USD` its call is priced at. A repair call
#: (`<stage>_repair`, from `generate_validated` and the outline's own loop)
#: is priced as its stage's call.
ASSUMED_STAGES = {
    "bible": "bible",
    "bible_repair": "bible",
    "originality_audit": "originality",
    "outline": "outline",
    "chapter_outline": "chapter_outline",
    "chapter": "chapter",
    "ledger": "ledger",
    "audit": "audit",
    "compaction": "compaction",
    "reconcile": "reconcile",
}


def assumed_call_usd(stage: str, backend: str = "claude_cli") -> float:
    """The price assumed for one call of `stage` whose cost nobody reported —
    a timeout — so a `--max-cost` ceiling counts it (`CostTracker.assume`).

    From the tables `estimate` quotes: the stage's measured (or derived)
    figure, at `backend`'s factor; a stage no table names is the measured
    average call. The figures are Opus 5.5 at effort high, so this
    over-assumes for a cheaper model or a lower effort — the safe direction
    for a ceiling, which then stops a run of timeouts sooner, never later.
    The per-chapter prose figure carries a chapter's rewrites too, so a
    single prose call is over-assumed as well.
    """
    name = ASSUMED_STAGES.get(stage)
    if name is None and stage.endswith("_repair"):
        name = ASSUMED_STAGES.get(stage.removesuffix("_repair"))
    usd = {**MEASURED_USD, **DERIVED_USD}.get(name or "", MEASURED_AVERAGE_CALL_USD)
    cost_factor, _ = BACKEND_FACTORS.get(backend, (1.0, 1.0))
    return usd * cost_factor


def assume_for(backend: str) -> Callable[[str], float]:
    """`assumed_call_usd` for one backend: a tracker's `assume` hook."""

    def assume(stage: str) -> float:
        return assumed_call_usd(stage, backend)

    return assume


def chapters_in_scope(plan: DurationPlan, through_part: int | None) -> int:
    """Chapters whose prose a run through `through_part` writes, from the plan
    alone — before an outline has said how its arcs fall into parts."""
    if not through_part or plan.parts <= 1:
        return plan.story_chapter_count
    return plan.chapter_count * min(through_part, plan.parts)


__all__ = [
    "ASSUMED_STAGES",
    "BACKEND_FACTORS",
    "BASIS",
    "DERIVED_SECONDS",
    "DERIVED_USD",
    "MEASURED_AVERAGE_CALL_USD",
    "MEASURED_BACKEND",
    "MEASURED_EFFORT",
    "MEASURED_MODEL",
    "MEASURED_REGENERATIONS_PER_CHAPTER",
    "MEASURED_SECONDS",
    "MEASURED_USD",
    "RECORD_TOKENS_PER_CHAPTER",
    "Line",
    "RunEstimate",
    "arcs_written",
    "assume_for",
    "assumed_call_usd",
    "chapters_in_scope",
    "compactions_between",
    "estimate_outline",
    "estimate_passes",
    "estimate_run",
    "is_measured",
    "reconcile_calls",
]
