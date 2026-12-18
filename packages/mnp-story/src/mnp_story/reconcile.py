"""The reconciliation audit for arcs written in parallel. PRD 6.9.

With `--chapter-workers` above 1, arc 3 is written before arc 2 exists: each
arc sees the blueprint, the outline and its own record, and nothing else.
Each chapter's own audit reads only its own arc's record, and the gates check
escalation and thread closure, not contradictions — so a detail established
in one arc and contradicted in the next was caught by nothing.

This is the check that closes that gap. Once every arc is written and the
per-arc records are merged, each arc after the first has its contribution to
the record — the facts it established, its deaths, the questions it
answered, what it changed about each character, the looks it changed, and
who is on its pages — audited against the merged record of every arc before
it, adversarially, in the per-chapter audit's shape. The runner rewrites a
chapter a major finding names (`StoryRunner._reconcile_arcs`).

It reads the record, not the prose: an arc's prose is tens of thousands of
tokens, and the record is what the story extracted from it — a contradiction
in what was established is what later chapters and the gates would inherit.
The chapter of a finding is echoed from the headings the prompt shows, and
derived from its scene when it is blank (`place_findings`).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.script import Chapter
from pydantic import BaseModel, ConfigDict, Field

from mnp_story.audit import Contradiction
from mnp_story.generate import generate_validated
from mnp_story.ledger import normalise_scene_id
from mnp_story.models import Arc, LedgerUpdate, Look, StoryBible
from mnp_story.providers.llm.base import LLMProvider

log = logging.getLogger(__name__)
PROMPT_DIR = Path(__file__).parent / "prompts"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CrossArcFinding(_Strict):
    """One contradiction between a later arc's record and the earlier arcs'."""

    severity: Literal["major", "minor"]
    chapter_id: str = Field(
        default="",
        max_length=20,
        description=(
            "The chapter of the arc under review whose record makes the claim, "
            "exactly as its heading shows it, such as ch_07."
        ),
    )
    scene_id: str = Field(
        default="",
        max_length=40,
        description=(
            "The scene the claim cites, from its (scene NNNN) marker, when it has "
            "one: the bare number, such as 0068. Blank for a fact."
        ),
    )
    claim: str = Field(
        max_length=600,
        description=(
            "What the later arc's record says, quoting only what conflicts, in at "
            "most 50 words."
        ),
    )
    conflicts_with: str = Field(
        max_length=600,
        description=(
            "What the earlier arcs' record or a world rule says, and in which "
            "chapter, in at most 50 words."
        ),
    )
    suggested_fix: str = Field(
        default="",
        max_length=600,
        description=(
            "The smallest change to that chapter that removes the conflict, in at "
            "most 50 words."
        ),
    )

    def as_contradiction(self) -> Contradiction:
        """The finding in the per-chapter audit's shape, for a rewrite's
        instructions and for `quality_report.json`."""
        return Contradiction(
            severity=self.severity,
            scene_id=self.scene_id,
            claim=self.claim,
            conflicts_with=f"an earlier arc: {self.conflicts_with}",
            suggested_fix=self.suggested_fix,
        )

    def __str__(self) -> str:
        return str(self.as_contradiction())


class ReconciliationReport(_Strict):
    contradictions: list[CrossArcFinding] = Field(
        default_factory=list,
        max_length=12,
        description=(
            "Every contradiction found, most serious first; at most 6. None is the "
            "expected result."
        ),
    )
    continuity_warnings: list[str] = Field(
        default_factory=list,
        max_length=12,
        description=(
            "Softer inconsistencies between the arcs, each starting with its "
            "chapter id, such as 'ch_07: ...'; at most 6."
        ),
    )

    @property
    def major(self) -> list[CrossArcFinding]:
        return [c for c in self.contradictions if c.severity == "major"]

    @property
    def minor(self) -> list[CrossArcFinding]:
        return [c for c in self.contradictions if c.severity == "minor"]


class PlacedFinding(BaseModel):
    """A finding pinned to a chapter of the arc it was raised on.

    The form it is recorded in: `StoryState.reconciled` and
    `quality_report.json`'s `reconciliation.unresolved`.
    """

    model_config = ConfigDict(extra="forbid")

    arc_id: str
    chapter_id: str
    severity: Literal["major", "minor"]
    scene_id: str = ""
    claim: str
    conflicts_with: str
    suggested_fix: str = ""

    def as_contradiction(self) -> Contradiction:
        return Contradiction(
            severity=self.severity,
            scene_id=self.scene_id,
            claim=self.claim,
            conflicts_with=f"an earlier arc: {self.conflicts_with}",
            suggested_fix=self.suggested_fix,
        )

    def __str__(self) -> str:
        return str(self.as_contradiction())


class ArcReconciliation(BaseModel):
    """One arc's reconciliation, as the checkpoint keeps it.

    `key` is the hash of every chapter update from the story's first arc
    through this one, as they stood when it was checked
    (`reconciliation_key`): a resume skips an arc whose key still matches,
    and checks one again whose record, or an earlier arc's, has changed.
    """

    model_config = ConfigDict(extra="forbid")

    key: str
    #: The arcs its record was checked against.
    against: list[str] = Field(default_factory=list)
    #: Chapters rewritten for a major finding and kept.
    rewritten: list[str] = Field(default_factory=list)
    #: Major findings no rewrite fixed: the budget, the policy, the ceiling,
    #: or a rewrite `_rejection` discarded.
    unresolved: list[PlacedFinding] = Field(default_factory=list)


def contribution(
    chapters: Sequence[Chapter],
    updates: Mapping[str, LedgerUpdate],
    bible: StoryBible,
) -> str:
    """What an arc added to the record, chapter by chapter, as prompt text.

    From each chapter's update exactly as it was folded in, and who is on
    its pages from the scenes' cast (computed, never asked). Open threads
    an update merely restates are left out; a closure is kept with the
    scene that answers it.
    """
    names = {c.character_id: c.name for c in bible.characters}
    blocks: list[str] = []
    for chapter in chapters:
        update = updates.get(chapter.chapter_id)
        present = list(
            dict.fromkeys(
                names.get(cid, cid) for s in chapter.scenes for cid in s.characters_in_scene
            )
        )
        lines = [f"{chapter.chapter_id} — {chapter.title}"]
        if present:
            lines.append("On the page: " + ", ".join(present))
        if update is None:
            lines.append("(no record kept for this chapter)")
            blocks.append("\n".join(lines))
            continue
        if update.protagonist_tier:
            lines.append(f"Protagonist tier at its end: {update.protagonist_tier}")
        if update.established_facts:
            lines.append("Established:")
            lines += [f"- {fact}" for fact in update.established_facts]
        if update.deaths:
            lines.append("Died: " + ", ".join(update.deaths))
        answered = [t for t in update.threads if t.status == "closed"]
        for thread in answered:
            lines.append(
                f"Answered: {thread.question or thread.label} "
                f"(scene {normalise_scene_id(thread.resolved_by_scene_id)})"
            )
        for state in update.character_states:
            bits = []
            if not state.alive:
                bits.append("dead")
            if state.location:
                bits.append(f"at {state.location}")
            if state.tier:
                bits.append(f"tier {state.tier}")
            if state.injuries:
                bits.append("injured: " + "; ".join(state.injuries))
            if state.abilities:
                bits.append("can: " + "; ".join(state.abilities))
            if state.knows:
                bits.append("learns: " + "; ".join(state.knows))
            no_longer = getattr(state, "no_longer", [])
            if no_longer:
                bits.append("no longer: " + "; ".join(no_longer))
            if bits:
                lines.append(f"{state.name}: " + ", ".join(bits))
        for change in update.appearance_changes:
            # The whole look too: it is what production draws from here on,
            # and an earlier arc's lasting change missing from it is undone
            # although the two deltas never contradict (PRD 6.9).
            lines.append(
                f"Look changed for good: {change.name} — "
                f"{change.appearance_delta or 'a new look'} "
                f"(scene {normalise_scene_id(change.scene_id)}). Drawn from here on as: "
                f"{change.appearance}"
            )
        if update.elapsed:
            lines.append(f"Time passed: {update.elapsed}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def reconcile_arc(
    arc: Arc,
    chapters: Sequence[Chapter],
    updates: Mapping[str, LedgerUpdate],
    earlier_record: str,
    *,
    earlier: Sequence[str],
    bible: StoryBible,
    provider: LLMProvider,
    model: str,
    costs: CostTracker | None = None,
    retry: RetryConfig | None = None,
    earlier_looks: Mapping[str, Look] | None = None,
) -> ReconciliationReport:
    """Audit one arc's contribution against the record of the arcs before it.

    One call through the generate-validate-repair loop, booked under
    `reconcile`. Empty findings is the good case.

    `earlier_looks` is each cast member's look as the earlier arcs left it
    (`ledger.current_looks` of their merged record). A look an arc written
    in parallel records is whole — the blueprint's look, since that is what
    its own record showed its extraction, plus its own change — and it
    replaces the earlier arcs' latest when the arcs are merged. So for every
    character whose look this arc changes, the prompt shows both whole
    looks: a scar an earlier arc gave and this arc's look lacks is undone
    from here on, which the two changes alone never show.
    """
    system = (PROMPT_DIR / "reconcile_system.md").read_text(encoding="utf-8")
    rules = "\n".join(f"- {r}" for r in bible.world.rules) or "- none stated"
    user = f"""\
WORLD RULES
{rules}

THE RECORD OF THE EARLIER ARCS ({", ".join(earlier)})
{earlier_record.strip() or "Nothing recorded."}
{_looks_before(arc, chapters, updates, earlier_looks)}
WHAT {arc.arc_id} ("{arc.title}") ESTABLISHED, CHAPTER BY CHAPTER
It was written at the same time as the arcs above, without their record.

{contribution(chapters, updates, bible)}

Find where {arc.arc_id}'s record contradicts the earlier arcs' record or the
world rules. Where the record and a rule disagree, the rule wins.
"""
    report, _ = generate_validated(
        ReconciliationReport,
        provider=provider,
        model=model,
        system=system,
        user=user,
        stage="reconcile",
        costs=costs,
        retry=retry,
        what=f"{arc.arc_id} reconciliation",
    )
    for finding in report.major:
        log.warning("%s reconciliation: %s", arc.arc_id, finding)
    return report


def _looks_before(
    arc: Arc,
    chapters: Sequence[Chapter],
    updates: Mapping[str, LedgerUpdate],
    earlier_looks: Mapping[str, Look] | None,
) -> str:
    """The earlier arcs' latest whole look of every character this arc's
    record changes the look of, as a prompt section; '' when there is none."""
    if not earlier_looks:
        return ""
    changed = list(
        dict.fromkeys(
            change.name
            for chapter in chapters
            if (update := updates.get(chapter.chapter_id)) is not None
            for change in update.appearance_changes
        )
    )
    lines = []
    for name in changed:
        look = earlier_looks.get(name)
        if look is None:
            continue
        since = (
            f" ({look.variant_id} since {look.since}: {look.delta})"
            if look.since
            else " (the blueprint's)"
        )
        lines.append(f"- {name}{since}: {look.appearance}")
    if not lines:
        return ""
    return (
        f"\nHOW THE EARLIER ARCS LEFT THE CHARACTERS WHOSE LOOK {arc.arc_id} CHANGES\n"
        f"Each look {arc.arc_id} records below is drawn whole from then on, instead of "
        "this one. A lasting change here that it lacks is undone.\n" + "\n".join(lines) + "\n"
    )


_CHAPTER_RE = re.compile(r"ch_?0*(\d+)", re.IGNORECASE)


def place_findings(
    report: ReconciliationReport, arc_id: str, chapters: Sequence[Chapter]
) -> tuple[list[PlacedFinding], list[CrossArcFinding]]:
    """Each finding pinned to a chapter of the arc, or returned unplaced.

    The chapter the finding names, when it is one of this arc's; else the
    chapter holding the scene it cites — derived, since a scene id is unique
    in the story. A finding neither places cannot name a chapter to rewrite.
    """
    by_number = {}
    for chapter in chapters:
        match = _CHAPTER_RE.search(chapter.chapter_id)
        if match:
            by_number[int(match.group(1))] = chapter.chapter_id
    by_scene = {s.scene_id: c.chapter_id for c in chapters for s in c.scenes}
    placed: list[PlacedFinding] = []
    unplaced: list[CrossArcFinding] = []
    for finding in report.contradictions:
        chapter_id = ""
        match = _CHAPTER_RE.search(finding.chapter_id or "")
        if match:
            chapter_id = by_number.get(int(match.group(1)), "")
        scene = normalise_scene_id(finding.scene_id) if finding.scene_id else ""
        if not chapter_id and scene:
            chapter_id = by_scene.get(scene, "")
        if not chapter_id:
            unplaced.append(finding)
            continue
        placed.append(
            PlacedFinding(
                arc_id=arc_id,
                chapter_id=chapter_id,
                severity=finding.severity,
                scene_id=scene,
                claim=finding.claim,
                conflicts_with=finding.conflicts_with,
                suggested_fix=finding.suggested_fix,
            )
        )
    return placed, unplaced


__all__ = [
    "ArcReconciliation",
    "CrossArcFinding",
    "PlacedFinding",
    "ReconciliationReport",
    "contribution",
    "place_findings",
    "reconcile_arc",
]
