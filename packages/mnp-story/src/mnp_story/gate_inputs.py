"""Assemble the structural gates' inputs from story-side state.

The structural gates in `gates.py` take their evidence as plain dicts and
sequences so that module stays contract-only. Somebody has to gather that
evidence, and it has to be gathered identically in two places: during a run,
and again by `mnp-story validate` on a bundle that may have been hand-edited
since. Two copies of this join would drift, and the failure mode of drift here
is a gate that passes in one path and fails in the other.

The structural gates are skipped when their inputs are absent, so a missing
piece must be reported rather than quietly dropped — a bundle whose escalation
gate never ran is not a bundle whose escalation gate passed. `GateInputs.missing`
carries that, and `validate` prints it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from mnp_story.gates import _chapter_number
from mnp_story.ledger import Ledger
from mnp_story.models import ChapterPlan, Outline, StoryBible


def _slug(text: str) -> str:
    """Fold a thread label the way `Outline.finalise` derives `thread_id`.

    Not a call into that helper: this one matches, it does not allocate, so it
    must not apply the uniqueness suffixes that would make two labels that
    differ only by collision order fail to match.
    """
    base = re.sub(r"[^a-z0-9]+", "_", text.casefold()).strip("_")[:32]
    return base


@dataclass
class GateInputs:
    """Keyword arguments for `run_gates`, plus what could not be gathered."""

    tier_ladder: tuple[str, ...] = ()
    chapter_tiers: dict[str, str] = field(default_factory=dict)
    arc_of_chapter: dict[str, str] = field(default_factory=dict)
    threads: list[dict] = field(default_factory=list)
    arc_order: tuple[str, ...] = ()
    #: The arcs this script covers. Narrower than `arc_order` for one part of
    #: a multi-part story, and the difference is what lets thread closure be
    #: judged on what is owed by now rather than on the whole story.
    arcs_in_scope: tuple[str, ...] = ()
    #: The tier the last in-scope arc was planned to end on, and that arc.
    #: `gate_escalation` always had the check; nothing ever fed it, so a
    #: story that ended a rung short of its outline passed.
    expected_end_tier: str = ""
    expected_end_arc: str = ""
    #: The first in-scope arc's `tier_start`, the baseline for an arc with no
    #: chapter recorded before it — so a one-chapter opening arc is measured.
    opening_tier: str = ""
    #: Chapter id -> (the tier planned before it, its `tier_at_chapter`),
    #: from the chapter plans: what the escalation gate checks the prose
    #: against ("plan and prose agree", PRD 6.8 gate 1).
    planned_crossings: dict[str, tuple[str, str]] = field(default_factory=dict)
    #: The story goes on past the last arc in scope: this is an earlier part,
    #: whose last chapter owes a cliffhanger like every other (PRD 3.4).
    story_continues: bool = False
    #: Human-readable reasons a structural gate will be skipped.
    missing: list[str] = field(default_factory=list)

    def as_kwargs(self) -> dict:
        return {
            "tier_ladder": self.tier_ladder,
            "chapter_tiers": self.chapter_tiers,
            "arc_of_chapter": self.arc_of_chapter,
            "expected_end_tier": self.expected_end_tier or None,
            "expected_end_arc": self.expected_end_arc or None,
            "opening_tier": self.opening_tier or None,
            "planned_crossings": self.planned_crossings or None,
            "threads": self.threads,
            "arc_order": self.arc_order,
            "arcs_in_scope": self.arcs_in_scope,
            "story_continues": self.story_continues,
        }

    @property
    def escalation_will_run(self) -> bool:
        return bool(self.tier_ladder and self.chapter_tiers)

    @property
    def thread_closure_will_run(self) -> bool:
        return bool(self.threads)


def build_gate_inputs(
    *,
    bible: StoryBible | None,
    outline: Outline | None,
    ledger: Ledger | None,
    plans: list[ChapterPlan] | None = None,
    arcs_in_scope: Sequence[str] = (),
) -> GateInputs:
    """Join blueprint, outline, ledger and chapter plans into gate evidence.

    Every argument is optional because `validate` may be handed an incomplete
    bundle. Each absence disables exactly the gate it starves and says so.
    """
    inputs = GateInputs()

    if bible is not None:
        inputs.tier_ladder = tuple(bible.power_system.tiers)
    else:
        inputs.missing.append("story_bible.json: no tier ladder, escalation skipped")

    if ledger is not None:
        inputs.chapter_tiers = dict(ledger.chapter_tiers)
        if not inputs.chapter_tiers:
            inputs.missing.append(
                "continuity.json: no per-chapter tiers recorded, escalation skipped"
            )
    else:
        inputs.missing.append("continuity.json: absent, escalation skipped")

    if outline is not None:
        inputs.arc_order = tuple(outline.arc_ids)

    # Given explicitly by a multi-part run; otherwise the chapter plans say
    # which arcs are on the page, and failing those, the whole outline is.
    if arcs_in_scope:
        inputs.arcs_in_scope = tuple(arcs_in_scope)
    elif plans:
        inputs.arcs_in_scope = tuple(dict.fromkeys(p.arc_id for p in plans if p.arc_id))
    else:
        inputs.arcs_in_scope = inputs.arc_order

    # Scoped like thread closure: the whole story answers to the outline's
    # last tier, an earlier part to the tier its own last arc was built to
    # reach — that arc's payoff is the act break the part ends on.
    if outline is not None:
        rank = {a: i for i, a in enumerate(inputs.arc_order)}
        scoped = [rank[a] for a in inputs.arcs_in_scope if a in rank]
        if scoped:
            last = outline.arcs[max(scoped)]
            inputs.expected_end_tier = last.tier_end
            inputs.expected_end_arc = last.arc_id
            inputs.opening_tier = outline.arcs[min(scoped)].tier_start
            inputs.story_continues = max(scoped) < len(inputs.arc_order) - 1
    else:
        inputs.missing.append(
            "outline.json: absent, so escalation cannot check the final tier "
            "against the plan, or measure a one-chapter opening arc"
        )

    if plans:
        inputs.arc_of_chapter = {p.chapter_id: p.arc_id for p in plans if p.chapter_id}
        inputs.planned_crossings = _planned_crossings(outline, plans)
    elif outline is not None:
        inputs.missing.append(
            ".work/*.plan.json: absent, so per-arc escalation is not checked"
            + (
                ""
                if arcs_in_scope
                else ", and thread closure and the final tier are judged "
                "against the whole outline rather than the arcs on this page"
            )
        )

    # The registry is what the story promised the viewer. Without it there is
    # no telling a promised question from one the prose raised in passing,
    # nor which part owes which: the gate once ran anyway, counted every
    # thread as promised and due, and failed a bundle copied without its
    # `outline.json` for threads a later part answers. A gate that cannot
    # tell what is owed has not checked it — reported, never a failure.
    if outline is None or not outline.thread_registry:
        inputs.missing.append(
            (
                "outline.json: absent"
                if outline is None
                else "outline.json: its thread registry is empty"
            )
            + ", so which questions the story promised, and by when, is unknown — "
            "thread_closure not checked"
        )
        return inputs

    inputs.threads = _threads(outline, ledger, inputs.arc_of_chapter)
    if not inputs.threads:
        inputs.missing.append("no threads to check, thread_closure skipped")

    return inputs


def _planned_crossings(
    outline: Outline | None, plans: list[ChapterPlan]
) -> dict[str, tuple[str, str]]:
    """Each chapter's planned tier and the one planned before it.

    As the runner tells a chapter its context (`runner._chapter_context`):
    the previous plan's `tier_at_chapter`, and for the first plan here its
    arc's `tier_start`. A part's first chapter always opens an arc — parts
    cut on arc boundaries — so that is the rung the part was planned from.
    """
    ordered = sorted(
        (p for p in plans if p.chapter_id), key=lambda p: _chapter_number(p.chapter_id)
    )
    starts = {a.arc_id: a.tier_start for a in outline.arcs} if outline else {}
    out: dict[str, tuple[str, str]] = {}
    previous = starts.get(ordered[0].arc_id, "") if ordered else ""
    for plan in ordered:
        out[plan.chapter_id] = (previous, plan.tier_at_chapter)
        previous = plan.tier_at_chapter
    return out


def _threads(
    outline: Outline | None,
    ledger: Ledger | None,
    arc_of_chapter: dict[str, str],
) -> list[dict]:
    """Registry entries overlaid with what the prose actually did to them.

    Driven from the registry rather than the ledger. A thread the outline
    promised and no chapter ever touched is absent from the ledger entirely,
    and driving from the ledger would let exactly that case — the worst one —
    pass unnoticed. Threads the prose raised that the registry never knew
    about are appended, because they are open questions a viewer still sees.
    """
    ledger_threads = list(ledger.threads.values()) if ledger else []
    by_key: dict[str, object] = {}
    for thread in ledger_threads:
        for key in (thread.thread_id, _slug(thread.label), _slug(thread.question)):
            if key:
                by_key.setdefault(key, thread)

    rows: list[dict] = []
    claimed: set[int] = set()

    for entry in outline.thread_registry if outline else []:
        match = None
        for key in (entry.thread_id, _slug(entry.label), _slug(entry.question)):
            if key and key in by_key:
                match = by_key[key]
                break
        if match is not None:
            claimed.add(id(match))
        rows.append(
            _row(
                thread_id=entry.thread_id or _slug(entry.label),
                state=match,
                must_close_by_arc=(
                    outline.arc_id_for(entry.must_close_by_arc) if outline else ""
                ),
                arc_of_chapter=arc_of_chapter,
                registered=True,
            )
        )

    # Only ever called with a registry (`build_gate_inputs` reports the gate
    # as not checked without one), so a thread it does not hold was raised
    # in passing and never promised.
    rows.extend(
        _row(
            thread_id=t.thread_id or _slug(t.label),
            state=t,
            must_close_by_arc="",
            arc_of_chapter=arc_of_chapter,
            registered=False,
        )
        for t in ledger_threads
        if id(t) not in claimed
    )
    return rows


def _row(
    *,
    thread_id: str,
    state,
    must_close_by_arc: str,
    arc_of_chapter: dict[str, str],
    registered: bool,
) -> dict:
    """One thread as `gate_thread_closure` expects it.

    `resolved_in_arc` is derived from the chapter that closed it rather than
    asked for: the ledger records where the resolution was written, and the
    chapter plans record which arc that chapter belongs to. When either is
    unavailable the deadline check is skipped and only closure itself is
    required, which is the safe direction to fail.
    """
    resolved_in_chapter = state.resolved_in_chapter if state is not None else ""
    return {
        "thread_id": thread_id,
        # Whether the outline promised this question to the viewer. The
        # registry is the contract; a question the extraction pass invented in
        # passing was never owed to anyone, and failing a story for leaving
        # one open makes the structural gate fire on ordinary storytelling.
        "registered": registered,
        "status": state.status if state is not None else "open",
        "resolved_in_chapter": resolved_in_chapter,
        "resolved_in_arc": arc_of_chapter.get(resolved_in_chapter, ""),
        "resolved_by_scene_id": (state.resolved_by_scene_id if state is not None else ""),
        "must_close_by_arc": must_close_by_arc,
    }


__all__ = ["GateInputs", "build_gate_inputs"]
