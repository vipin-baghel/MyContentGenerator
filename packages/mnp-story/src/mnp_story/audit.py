"""Pass 1f — the adversarial consistency audit. PRD section 6.7.

Runs against the ledger rather than the accumulated prose, so its cost stays
flat as the story grows: auditing chapter 15 costs the same as chapter 2.

A `major` finding earns a regeneration, capped. A model that keeps producing
the same contradiction after two attempts gets the finding recorded and the
run continues — one flagged scene is a better outcome than stalling seven
hours of work over a detail nobody may notice. A `minor` finding, like a
continuity warning, is logged and reported and never regenerated.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Literal

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.script import Chapter
from pydantic import BaseModel, ConfigDict, Field

from mnp_story.generate import generate_validated
from mnp_story.providers.llm.base import LLMProvider

log = logging.getLogger(__name__)
PROMPT_DIR = Path(__file__).parent / "prompts"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Contradiction(_Strict):
    """One finding. Every text bound is generous and every field described.

    The prompted schema carries no lengths, so a bound the model cannot see
    has to sit well clear of what an honest answer writes. These sat at 10
    and 400 with nothing stated, and the audit failed schema validation on
    five chapters across two live runs, each failure buying a repair. The
    likeliest culprit is `scene_id`: findings cite spans, and the one
    repaired finding on disk had its id blanked. It is display-only —
    nothing resolves it — so a span such as `0107-0109` is a legitimate value.
    """

    severity: Literal["major", "minor"]
    scene_id: str = Field(
        default="",
        max_length=40,
        description=(
            "Where the claim is made: the bare id from that scene's [NNNN] "
            "marker, e.g. 0068. For a span, first-last, e.g. 0107-0109."
        ),
    )
    claim: str = Field(
        max_length=600,
        description=(
            "What the chapter asserts, in one or two sentences, quoting only "
            "the words that conflict."
        ),
    )
    conflicts_with: str = Field(
        max_length=600,
        description="What the record or a world rule says, in one or two sentences.",
    )
    suggested_fix: str = Field(
        default="",
        max_length=600,
        description="The smallest change that removes the conflict, in one sentence.",
    )

    def __str__(self) -> str:
        where = f"[{self.scene_id}] " if self.scene_id else ""
        return f"{where}{self.claim} — conflicts with: {self.conflicts_with}"


class AuditReport(_Strict):
    contradictions: list[Contradiction] = Field(default_factory=list, max_length=12)
    continuity_warnings: list[str] = Field(default_factory=list, max_length=12)

    @property
    def major(self) -> list[Contradiction]:
        return [c for c in self.contradictions if c.severity == "major"]

    @property
    def minor(self) -> list[Contradiction]:
        return [c for c in self.contradictions if c.severity == "minor"]

    @property
    def clean(self) -> bool:
        return not self.major

    def as_instructions(self) -> list[str]:
        """Major findings phrased for a regeneration prompt."""
        return [
            f"{c}{f' Fix: {c.suggested_fix}' if c.suggested_fix else ''}" for c in self.major
        ]


def audit_chapter(
    chapter: Chapter,
    ledger_text: str,
    *,
    provider: LLMProvider,
    model: str,
    world_rules: list[str] | None = None,
    costs: CostTracker | None = None,
    retry: RetryConfig | None = None,
) -> AuditReport:
    """Check one chapter against the record and the world rules.

    Empty findings is the good case.

    The record is only half of what is checked. A chapter can contradict the
    world's own rules without contradicting anything written before it, and
    that is the more damaging kind: chapter one establishes the world every
    later chapter is written against, so a rule broken there propagates
    silently. The call is skipped only when there is nothing at all to check
    against — no record *and* no rules.
    """
    rules_text = "\n".join(f"- {r}" for r in (world_rules or []))
    if not ledger_text.strip() and not rules_text:
        return AuditReport()

    system = (PROMPT_DIR / "audit_system.md").read_text(encoding="utf-8")
    prose = "\n\n".join(f"[{s.scene_id}] {s.narration}" for s in chapter.scenes)
    rules = rules_text or "- none stated"
    record = ledger_text.strip() or (
        "Nothing yet — this is the opening chapter. Check it against the "
        "world rules above and for contradictions within itself."
    )

    user = f"""\
WORLD RULES
{rules}

THE RECORD SO FAR
{record}

NEW CHAPTER {chapter.chapter_id}: {chapter.title}

{prose}

Find contradictions between this chapter and the world rules or the record.
Where the two disagree, the world rules win.
"""
    report, _ = generate_validated(
        AuditReport,
        provider=provider,
        model=model,
        system=system,
        user=user,
        stage="audit",
        costs=costs,
        retry=retry,
        what=f"{chapter.chapter_id} audit",
    )

    for finding in report.major:
        log.warning("%s contradiction: %s", chapter.chapter_id, finding)
    # Logged and reported, never regenerated (PRD 6.7).
    for finding in report.minor:
        log.info("%s minor contradiction: %s", chapter.chapter_id, finding)
    for warning in report.continuity_warnings:
        log.info("%s continuity note: %s", chapter.chapter_id, warning)

    return report
