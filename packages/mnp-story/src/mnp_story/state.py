"""Run state for `--resume`. PRD section 11.2.

A fifteen-chapter story is roughly two and a quarter hours and eleven dollars
of model calls, written strictly in sequence because each chapter is composed
against the ledger the one before it produced. Losing that to a dropped
connection at chapter twelve is not a small annoyance, it is the whole run.

So the expensive work is checkpointed as it completes: after the blueprint,
after the arc outline, after the chapter plans, and after every finished
chapter. The unit is the chapter because the chapter is the unit that costs
money — prose, audit, and ledger extraction together are about seventy cents.

**A resume must be the same run, or it must refuse.** Restarting with a
different premise, duration, or model set against half-written chapters would
produce a story assembled out of two different intentions, and nothing
downstream could detect it. The fingerprint below covers every input that
decides what the story is; if it does not match, the state is not reused and
the operator is told which field changed. Models are checked per pass, for
the passes the checkpoint already holds (`held_passes`): an `outline`'s
checkpoint holds a blueprint and an arc outline, and the passes it has not
run are chosen when `generate` continues it.

**A checkpoint also records what was agreed** (`Agreement`): the scope the
run was confirmed for and its `--max-cost` ceiling. A resume skips the cost
confirmation because its spend was agreed when the run began — so a resume
that would buy more than that is not covered by it, and a resume that does
not restate the ceiling runs under the one agreed.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import ConfigError
from mnp_core.infra.files import write_text
from mnp_core.infra.hashing import content_hash
from mnp_core.models.script import Chapter
from pydantic import BaseModel, ConfigDict, Field

from mnp_story.audit import AuditReport
from mnp_story.bible import BibleResult
from mnp_story.duration import DurationPlan, plan_duration
from mnp_story.ledger import Digest, Ledger
from mnp_story.models import (
    CastDemotion,
    CastPromotion,
    ChapterPlan,
    LedgerUpdate,
    OriginalityVerdict,
    Outline,
    StoryBible,
)
from mnp_story.reconcile import ArcReconciliation

log = logging.getLogger(__name__)

#: 2 added the per-chapter ledger updates and the record of which parts are
#: gated. A version-1 checkpoint still loads — `adopt_legacy` brings it
#: forward — because refusing it would strand a half-written run, and the
#: only thing it lacks is the ability to rewrite its older chapters safely.
#: Appearance variants and cast demotions added fields with empty defaults
#: and no version: a version-2 checkpoint without them is the same run, and
#: needs nothing brought forward. So did compaction's digests and the
#: reconciliation record (PRD 6.6, 6.9): a checkpoint without them has
#: compacted and reconciled nothing yet.
STATE_VERSION = 2
READABLE_VERSIONS = (1, 2)
STATE_FILE = "story_state.json"


def identity(
    premise: str, plan: DurationPlan, arcs_range: tuple[int, int]
) -> dict[str, object]:
    """What the fingerprint is a hash of, as a checkpoint now records it
    (`StoryState.identity`), so a refused resume can say which one changed."""
    return {
        "premise": premise.strip(),
        "target_duration_s": plan.target_duration_s,
        "words_per_minute": plan.words_per_minute,
        "chapter_count": plan.chapter_count,
        "scenes_per_chapter": plan.scenes_per_chapter,
        "total_words": plan.total_words,
        "arcs_range": list(arcs_range),
        "parts": plan.parts,
    }


@dataclass(frozen=True)
class RecordedShape:
    """The plan a checkpoint's run was written to, recovered from its identity."""

    plan: DurationPlan
    #: As the run clamped it: what the fingerprint covers.
    arcs_range: tuple[int, int]
    #: A `--chapter-length`, in seconds, that plans the same chapters. The
    #: identity records the chapter count it came to, not the flag.
    chapter_length_s: int


def recorded_shape(identity: Mapping[str, object]) -> RecordedShape | None:
    """The plan `identity` describes, or None when it cannot be told.

    For the commands that read a run's settings from its checkpoint rather
    than from flags: `regen-chapter`, and `show --what checkpoint`, whose
    answer fills a resume form. The chapter length is the one that plans the
    recorded chapter count, and the plan is checked against every figure the
    identity holds, so a shape that would not fingerprint alike is None, never
    a near miss. Empty in a checkpoint an earlier build wrote.
    """
    try:
        target = int(identity["target_duration_s"])  # type: ignore[arg-type]
        wpm = int(identity["words_per_minute"])  # type: ignore[arg-type]
        count = int(identity["chapter_count"])  # type: ignore[arg-type]
        parts = int(identity.get("parts", 1) or 1)  # type: ignore[arg-type]
        low, high = (int(n) for n in identity["arcs_range"])  # type: ignore[union-attr]
    except (KeyError, TypeError, ValueError):
        return None
    if count <= 0:
        return None
    length = max(1, round(target / count))
    try:
        plan = plan_duration(target, words_per_minute=wpm, chapter_target_s=length, parts=parts)
    except ConfigError:
        return None
    for key, value in identity_of_plan(plan).items():
        if key in identity and identity[key] != value:
            return None
    return RecordedShape(plan=plan, arcs_range=(low, high), chapter_length_s=length)


def identity_of_plan(plan: DurationPlan) -> dict[str, object]:
    """The figures of `identity` a plan decides."""
    return {
        "target_duration_s": plan.target_duration_s,
        "words_per_minute": plan.words_per_minute,
        "chapter_count": plan.chapter_count,
        "scenes_per_chapter": plan.scenes_per_chapter,
        "total_words": plan.total_words,
        "parts": plan.parts,
    }


#: Each identity field in a refusal's words, with the flags that move it.
IDENTITY_LABELS = {
    "premise": "the premise",
    "target_duration_s": "the running time (--duration)",
    "words_per_minute": "the words a minute (--wpm)",
    "chapter_count": "the chapter count (--duration, --chapter-length)",
    "scenes_per_chapter": "the scenes a chapter (--chapter-length, --wpm)",
    "total_words": "the word count (--duration, --wpm)",
    "arcs_range": "the arc range (--arcs)",
    "parts": "the part count (--parts)",
}


def fingerprint(
    premise: str,
    plan: DurationPlan,
    models: Mapping[str, str] | None,
    arcs_range: tuple[int, int],
    *,
    legacy: bool = False,
) -> str:
    """Identity of the run, over everything that decides what gets written.

    Deliberately excludes budgets, timeouts, and log level: raising
    `--max-cost` and resuming is exactly the documented recovery from a budget
    stop, so it must not invalidate the work already paid for.

    The part count is in it because `parts_gated` is keyed by part number:
    `--parts 3` and `--parts 2` of one duration fingerprinted alike, and the
    resume re-split the story, kept "part 1" as delivered though it now held
    another arc, and bought that arc's chapters into no bundle. `legacy` is
    the identity as it was computed before, which `load_state` still accepts.

    `models=None` is the identity a checkpoint is written with now: the
    models are recorded per pass instead (`StoryState.models`) and checked
    only for the passes a checkpoint holds, so an `outline`'s checkpoint can
    be continued by a `generate` that chooses the chapter passes' models.
    With models, it is the identity every earlier build wrote, which
    `open_checkpoint` still accepts.
    """
    fields: dict[str, object] = identity(premise, plan, arcs_range)
    parts = fields.pop("parts")
    if models is not None:
        fields["models"] = dict(sorted(models.items()))
    if not legacy:
        fields["parts"] = parts
    return content_hash(fields)


def assumed_usd_of(costs: Mapping | None) -> float:
    """The price a checkpoint's `costs` assume for its calls of unknown cost.

    `assumed_usd` where the record has it. A checkpoint written before it was
    kept counted those calls (`unknown_cost_calls`) and priced them at
    nothing, so a resume's ceiling, the dry run's counted spend and the
    checkpoint view would go on treating every timeout before the upgrade as
    free: each is assumed at the measured average call
    (`estimate.MEASURED_AVERAGE_CALL_USD`), its stage unknown. The one rule
    for reading it, so the resume, the pre-flights and `show --what
    checkpoint` agree.
    """
    record = costs or {}
    if "assumed_usd" in record:
        return float(record.get("assumed_usd") or 0.0)
    unknown = int(record.get("unknown_cost_calls") or 0)
    if unknown <= 0:
        return 0.0
    from mnp_story.estimate import MEASURED_AVERAGE_CALL_USD

    return unknown * MEASURED_AVERAGE_CALL_USD


#: The passes a checkpoint can hold, as `held_passes` names them and as the
#: runner's model table keys them, with what to call each in a refusal.
PASS_LABELS = {
    "bible": "blueprint",
    "outline": "arc outline",
    "chapter_outline": "chapter plans",
    "chapter": "chapter prose",
    "ledger": "ledger extraction",
    "audit": "consistency audit",
}


class Agreement(BaseModel):
    """What a run was confirmed for: the scope it may buy, and its ceiling.

    Recorded in the checkpoint because a resume skips the confirmation on the
    grounds that its spend was agreed when the run began. It used to skip it
    whatever the resume bought: `--through-part 1` confirmed part one's
    prose, and the `--resume --through-part 2` the CLI itself suggested next
    bought part two with no prompt; so did dropping `--through-part`, and so
    did continuing an `outline`, which agreed to about fifty cents.
    """

    model_config = ConfigDict(extra="forbid")

    #: `outline`: the blueprint and the arc outline only (`mnp-story outline`).
    #: `prose`: chapter plans for the whole story and prose as far as
    #: `through_part` says.
    scope: Literal["outline", "prose"] = "prose"
    #: The last part whose prose was agreed; None for every part.
    through_part: int | None = None
    #: Whether the per-chapter consistency audit was agreed.
    audit: bool = True
    #: The `--max-cost` ceiling the run runs under; 0 for none. A resume that
    #: does not name one inherits it.
    max_cost: float = 0.0

    def widened(self, other: Agreement) -> Agreement:
        """This agreement and `other` together: what a resume has agreed to.

        A resume within this agreement leaves the scope as it is; one that
        buys more has been confirmed for it, so the scope grows. The ceiling
        is always `other`'s, the one the resume runs under.
        """
        if self.scope == "outline":
            return other.model_copy()
        if other.scope == "outline":
            return self.model_copy(update={"max_cost": other.max_cost})
        through = (
            None
            if self.through_part is None or other.through_part is None
            else max(self.through_part, other.through_part)
        )
        return Agreement(
            scope="prose",
            through_part=through,
            audit=self.audit or other.audit,
            max_cost=other.max_cost,
        )

    def as_json(self) -> dict[str, object]:
        return {
            "scope": self.scope,
            "through_part": self.through_part,
            "audit": self.audit,
            "max_cost": self.max_cost or None,
        }


class Regeneration(BaseModel):
    """One `mnp-story regen-chapter`, as the checkpoint keeps it (PRD 11.2).

    Kept or discarded, because either way it was paid for: a discarded one's
    reason is why the draft still stands. Its spend is in the checkpoint's
    `costs` like every other call; here it is this regeneration's alone.
    """

    model_config = ConfigDict(extra="forbid")

    chapter_id: str
    at: datetime
    kept: bool
    #: Why the replacement was discarded (`runner._rejection`), or ''.
    reason: str = ""
    #: What this regeneration spent, every call and failed attempt included.
    spent_usd: float = 0.0
    #: The operator's notes, as the prompt was given them; '' for none.
    notes: str = ""


class StoryState(BaseModel):
    """Everything needed to pick a run back up where it stopped."""

    model_config = ConfigDict(extra="forbid")

    state_version: int = STATE_VERSION
    fingerprint: str = ""
    #: What `fingerprint` hashes (`identity`), so a resume refused for being
    #: another run's can name what changed. Empty in a checkpoint an earlier
    #: build wrote, whose refusal can only list the candidates.
    identity: dict = Field(default_factory=dict)
    premise: str = ""
    updated_at: datetime | None = None
    stage: str = "start"

    # Pass 1a, flattened: `BibleResult` is a dataclass wrapping a model plus
    # the audit findings, and keeping the parts here avoids a second schema.
    bible: StoryBible | None = None
    originality: OriginalityVerdict | None = None
    bible_attempts: int = 1
    name_collisions: list[str] = Field(default_factory=list)
    bible_warnings: list[str] = Field(default_factory=list)

    outline: Outline | None = None
    plans: list[ChapterPlan] = Field(default_factory=list)
    chapters: list[Chapter] = Field(default_factory=list)
    ledger: Ledger = Field(default_factory=Ledger)
    #: Per-arc records, written as each arc finishes. Only populated by a
    #: parallel run, where arcs complete out of order and there is no single
    #: sequential point to save. Their keys are the arcs already done, which
    #: is what a resumed parallel run skips.
    arc_ledgers: dict[str, Ledger] = Field(default_factory=dict)
    #: What each chapter contributed to the record, exactly as it was folded
    #: in. The running ledger is only ever the sum of these, so it can be
    #: rebuilt — and a gate rewrite can swap one chapter's contribution for
    #: its replacement's while every later chapter's stays as it was. Kept as
    #: updates rather than per-chapter snapshots because a snapshot carries
    #: the whole phrase count, half a megabyte after ten chapters.
    chapter_updates: dict[str, LedgerUpdate] = Field(default_factory=dict)
    audits: dict[str, AuditReport] = Field(default_factory=dict)
    chapter_warnings: list[str] = Field(default_factory=list)
    #: Parts whose gate rounds have finished, with the verdict they reached.
    #: A resume leaves these exactly as they are: a part the operator has
    #: read, edited or produced is not re-gated, rewritten or re-stamped
    #: because the next part was bought.
    parts_gated: dict[int, str] = Field(default_factory=dict)
    #: Cast members the cast-discipline gate moved down a tier (PRD 6.8 gate
    #: 10). The new tier itself is in `bible`, saved with it; this is the
    #: record of why, so a resume still reports it. Additive, like the looks
    #: in `chapter_updates` and `ledger`: a checkpoint written before either
    #: loads with none, and resumes introducing looks only for the chapters it
    #: writes from then on.
    cast_demotions: list[CastDemotion] = Field(default_factory=list)
    #: Cast members it moved up a tier by their share of the scenes (PRD 6.8
    #: gate 10, 8.2), recorded the same way; whoever one displaced is in
    #: `cast_demotions` with `displaced_by`. Additive: a checkpoint written
    #: before promotion existed loads with none, and its cast is judged for
    #: promotion when its next part is gated.
    cast_promotions: list[CastPromotion] = Field(default_factory=list)
    #: Compaction's merged views of the oldest record (PRD 6.6), by the hash
    #: of exactly what each covers (`ledger.Digest`). A derived cache, never
    #: the record: `chapter_updates` stay whole, and a digest whose covered
    #: facts a rewrite changed simply stops matching. Kept across resumes so
    #: a compaction is not bought twice; entries no record matches any more
    #: are left, since the record before an earlier chapter still may.
    digests: dict[str, Digest] = Field(default_factory=dict)
    #: Compaction passes that succeeded, story-wide.
    compactions: int = 0
    #: The reconciliation audit of arcs written in parallel (PRD 6.9), per
    #: arc after the first: what it was checked against, what was rewritten
    #: and what stayed unresolved. An arc missing here was not reconciled.
    reconciled: dict[str, ArcReconciliation] = Field(default_factory=dict)
    #: Every `regen-chapter` on this story, oldest first, kept or discarded
    #: (PRD 11.2). Additive like the fields above: a checkpoint without it
    #: has had no chapter regenerated. Never counted against the
    #: regeneration budget: a regeneration is its own confirmed spend.
    regenerated: list[Regeneration] = Field(default_factory=list)

    regenerations_used: int = 0
    #: Every repair the budget or the ceiling refused, so the bundle can say
    #: so. The log was the only place they appeared.
    regenerations_skipped: list[str] = Field(default_factory=list)
    #: `CostTracker.record()`: the spend providers reported, and
    #: `assumed_usd`, the price assumed for calls of unknown cost, which a
    #: resume's ceiling counts too. A checkpoint from before it has none, and
    #: its calls of unknown cost are read at the average call
    #: (`assumed_usd_of`).
    costs: dict = Field(default_factory=dict)
    #: The model each pass the checkpoint holds was run on (`held_passes`).
    #: Empty in a checkpoint an earlier build wrote, whose fingerprint
    #: covered every model instead.
    models: dict[str, str] = Field(default_factory=dict)
    #: What the run was confirmed for. None in a checkpoint an earlier build
    #: wrote, which is therefore not known to cover anything it has not
    #: already bought.
    agreed: Agreement | None = None
    #: Set by a `--force` run until it has written its story: the earlier
    #: story's files it removes then, as paths relative to the bundle
    #: (`cli._stale_outputs`). Removed when the new story is written, not
    #: before the first paid call — a run that failed, stopped at its
    #: ceiling or was interrupted used to leave neither story — and kept
    #: here so the resume that finishes it removes them too. While it is
    #: set nothing in the folder is this run's: a part it gated is not
    #: "delivered" by an earlier story's `script.json` there. None
    #: otherwise.
    force_cleanup: list[str] | None = None

    # -- reads -------------------------------------------------------------

    @property
    def completed_chapter_ids(self) -> set[str]:
        return {c.chapter_id for c in self.chapters}

    @property
    def held_passes(self) -> list[str]:
        """The passes whose output this checkpoint holds, by model-table key.

        A resume must use the model each of these was run on; the others are
        chosen by whoever continues it. The originality audit is not among
        them: it is a verdict on a blueprint already held, and the `audit`
        key it shares is the chapters' consistency audit, not yet run.
        """
        held = []
        if self.bible is not None:
            held.append("bible")
        if self.outline is not None:
            held.append("outline")
        if self.plans:
            held.append("chapter_outline")
        if self.chapters:
            held += ["chapter", "ledger"]
        if self.audits:
            held.append("audit")
        return held

    @property
    def next_scene_number(self) -> int:
        """Continue the scene numbering rather than restart it.

        Scene ids are identities that later assets are keyed on (PRD 5.3), so
        a resumed chapter must not reuse a number an earlier one already
        spent. The leading four digits are the number; a letter suffix marks
        an insertion and is not part of it.
        """
        if not self.chapters or not self.chapters[-1].scenes:
            return 1
        return int(self.chapters[-1].scenes[-1].scene_id[:4]) + 1

    def bible_result(self) -> BibleResult:
        assert self.bible is not None
        return BibleResult(
            bible=self.bible,
            originality=self.originality,
            attempts=self.bible_attempts,
            name_collisions=list(self.name_collisions),
            warnings=list(self.bible_warnings),
        )

    def restore_costs(self, costs: CostTracker) -> None:
        """Fold prior spend into this process's tracker.

        Without this a resumed run reports the cost of its own calls only, and
        a `--max-cost` ceiling would silently reset — the second half of a run
        could spend the whole budget again. The price assumed for calls of
        unknown cost is restored too (`assumed_usd`; in a checkpoint written
        before it, those calls at the measured average, `assumed_usd_of`):
        the ceiling counts it, and a resume that forgot it could buy again
        what timed-out calls already spent.
        """
        prior = self.costs or {}
        costs.total_usd += float(prior.get("total_usd", 0.0))
        costs.assumed_usd += assumed_usd_of(prior)
        costs.calls += int(prior.get("calls", 0))
        for field_name in (
            "input_tokens",
            "output_tokens",
            "cached_input_tokens",
            "cache_write_tokens",
            "failed_calls",
            "unknown_cost_calls",
        ):
            setattr(
                costs, field_name, getattr(costs, field_name) + int(prior.get(field_name, 0))
            )
        for stage, amount in (prior.get("by_stage") or {}).items():
            costs.by_stage[stage] += float(amount)
        for model, amount in (prior.get("by_model") or {}).items():
            costs.by_model[model] += float(amount)

    # -- writes ------------------------------------------------------------

    def record_bible(self, result: BibleResult) -> StoryState:
        self.bible = result.bible
        self.originality = result.originality
        self.bible_attempts = result.attempts
        self.name_collisions = list(result.name_collisions)
        self.bible_warnings = list(result.warnings)
        self.stage = "bible"
        return self

    def record_chapter(
        self,
        chapter: Chapter,
        *,
        ledger: Ledger,
        audit: AuditReport | None,
        warnings: list[str],
        regenerations_used: int,
        update: LedgerUpdate | None = None,
    ) -> StoryState:
        self.chapters.append(chapter)
        # A deep copy, not a reference: the ledger keeps mutating as later
        # chapters merge into it, and a checkpoint must be the state at the
        # moment it was taken.
        self.ledger = ledger.model_copy(deep=True)
        if update is not None:
            self.chapter_updates[chapter.chapter_id] = update
        if audit is not None:
            self.audits[chapter.chapter_id] = audit
        self.chapter_warnings = list(warnings)
        self.regenerations_used = regenerations_used
        self.stage = f"chapter:{chapter.chapter_id}"
        return self

    def adopt_legacy(self, parts: dict[int, list[str]]) -> None:
        """Bring a version-1 checkpoint forward. `parts` maps each part to its chapters.

        Version 1 gated every written part in one pass after the last chapter
        and then set `stage` to `gates`, so a checkpoint at that stage has
        gated, and bundled, every part whose chapters are all present. Their
        verdicts were not recorded, so they are adopted as unknown rather
        than guessed. Its chapters have no updates, and the runner declines
        to rewrite what it cannot rebuild the record around.
        """
        if self.stage == "gates":
            written = self.completed_chapter_ids
            for number, chapter_ids in parts.items():
                if chapter_ids and set(chapter_ids) <= written:
                    self.parts_gated.setdefault(number, "")
        self.state_version = STATE_VERSION

    def record_models(self, models: Mapping[str, str]) -> None:
        """Note the model of every pass now held that has none recorded."""
        for name in self.held_passes:
            if name not in self.models and name in models:
                self.models[name] = models[name]

    def save(self, path: Path, *, costs: CostTracker | None = None) -> None:
        if costs is not None:
            self.costs = costs.record()
        self.updated_at = datetime.now(UTC)
        _write_atomic(Path(path), self.model_dump_json(indent=2, exclude_none=False))
        log.debug("checkpoint %s -> %s", self.stage, path)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Through a temporary file created under a random name, never through a
    # link a bundle's `.work/` could hold at a guessable one.
    write_text(path, text)


def record_spend(
    path: Path,
    costs: CostTracker,
    *,
    regenerations_used: int,
    regenerations_skipped: Sequence[str],
) -> None:
    """Write the run's spend and repair budget into the checkpoint on disk, and
    nothing else.

    For a call that failed, or a run that stopped, between two checkpoints.
    The spend used to reach the file only with the next finished chapter, so
    everything a failing chapter bought — its billed error envelopes, its
    timeouts, the prose its audit rejected — vanished from the record when
    the run stopped, and a resume's ceiling counted none of it: a chapter
    failing the same way on every resume spent without limit.

    Only these fields, into the last good checkpoint as written. The state in
    memory may be mid-chapter — the ledger is committed before the chapter
    is recorded — and saving that would record a chapter's facts without
    the chapter.
    """
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    raw["costs"] = costs.record()
    raw["regenerations_used"] = regenerations_used
    raw["regenerations_skipped"] = list(regenerations_skipped)
    raw["updated_at"] = datetime.now(UTC).isoformat()
    _write_atomic(Path(path), json.dumps(raw, indent=2, ensure_ascii=False))


def record_digests(path: Path, digests: Mapping[str, Digest], compactions: int) -> None:
    """Write compaction's digests into the checkpoint on disk, and nothing else.

    A compaction happens at the start of a chapter, and the chapter's own
    checkpoint saves it minutes later; a chapter that fails in between would
    lose a compaction already paid for, and the resume would buy it again.
    Only these fields, into the last good checkpoint as written, as
    `record_spend` writes the spend: a digest is keyed by exactly what it
    covers, so adding one can never make that checkpoint inconsistent.
    """
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    raw["digests"] = {key: d.model_dump(mode="json") for key, d in digests.items()}
    raw["compactions"] = compactions
    raw["updated_at"] = datetime.now(UTC).isoformat()
    _write_atomic(Path(path), json.dumps(raw, indent=2, ensure_ascii=False))


class ResumeRefused(ConfigError):
    """State exists but does not belong to the run being asked for.

    A `ConfigError` (exit 2) rather than a generation failure: nothing went
    wrong with the story, the operator asked for two incompatible things.
    """


def load_state(
    path: Path,
    *,
    expect: str,
    legacy: str | Sequence[str] = "",
    models: Mapping[str, str] | None = None,
    expect_identity: Mapping[str, object] | None = None,
) -> StoryState:
    """Read a checkpoint, or return a fresh one if there is nothing to read.

    A state file that exists and will not parse is refused rather than
    discarded. Silently starting over would be a surprise measured in hours
    and dollars, and the operator can delete the file themselves if that is
    what they want.

    `legacy` is a fingerprint, or several, that an earlier build computed —
    before the part count, before the models moved out of it. Refusing one
    would strand every half-bought story, so it is accepted on the rest of
    the identity and pinned to `expect` from its next save on.

    `models`, when given, is the run's model table: a checkpoint written
    under `expect` must hold each of its passes at the model this run would
    use (`held_passes`). One matched on a legacy fingerprint covered every
    model already, so its passes are recorded at these.

    `expect_identity` is what `expect` hashes (`identity`): recorded when a
    legacy checkpoint is re-pinned, and compared with a checkpoint's own to
    say which setting changed when it belongs to another run.
    """
    path = Path(path)
    if not path.is_file():
        return StoryState(fingerprint=expect, identity=dict(expect_identity or {}))

    try:
        state = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ResumeRefused(
            f"{path} exists but could not be read ({exc}). Delete it to start "
            "over, or restore it from a copy."
        ) from exc

    if state.state_version not in READABLE_VERSIONS:
        raise ResumeRefused(
            f"{path} was written by state version {state.state_version}; this "
            f"build understands {', '.join(map(str, READABLE_VERSIONS))}. "
            "Delete it to start over."
        )
    older = {legacy} if isinstance(legacy, str) else set(legacy)
    older.discard("")
    if state.fingerprint != expect and state.fingerprint in older:
        state.fingerprint = expect
        if expect_identity:
            state.identity = dict(expect_identity)
        if models is not None:
            state.record_models(models)
    elif state.fingerprint != expect:
        raise ResumeRefused(
            f"{path} belongs to a different run — {_what_changed(state, expect_identity)} "
            "since it was written. Resuming would splice two different stories "
            "together. Give the settings it was started with, use a new --output "
            "directory, or delete the state file to start over."
        )
    elif models is not None:
        _check_models(path, state, models)
    if expect_identity and not state.identity:
        state.identity = dict(expect_identity)
    return state


def _what_changed(state: StoryState, wanted: Mapping[str, object] | None) -> str:
    """Which identity field differs, in words: named when the checkpoint
    recorded its identity, the candidates when it predates that record.

    Models are checked per pass (`_check_models`), so they are not among the
    candidates — except for a checkpoint from before per-pass model records
    (`StoryState.models` empty), whose fingerprint covered every model: a
    changed `--model` or `--audit-model` is refused here, and a list that left
    the models out named every setting but the one that had changed."""
    had = state.identity or {}
    if had and wanted:
        changed = [
            f"{IDENTITY_LABELS.get(key, key)} ({_shown(had.get(key))} then, "
            f"{_shown(wanted.get(key))} now)"
            for key in IDENTITY_LABELS
            if key in had and key in wanted and had.get(key) != wanted.get(key)
        ]
        if changed:
            verb = "has" if len(changed) == 1 else "have"
            return f"{'; '.join(changed)} {verb} changed"
    if not state.models:
        return (
            "the premise, running time, part count, chapter length, words a minute, "
            "arc range or the model of a pass (--model, --audit-model; this "
            "checkpoint predates per-pass model records, so every model is part of "
            "its identity) has changed"
        )
    return (
        "the premise, running time, part count, chapter length, words a minute or "
        "arc range has changed"
    )


def _shown(value: object) -> str:
    if not isinstance(value, str):
        return str(value)
    text = " ".join(value.split())
    return repr(text if len(text) <= 60 else text[:57] + "...")


def _check_models(path: Path, state: StoryState, models: Mapping[str, str]) -> None:
    wrong: list[tuple[str, str, str | None]] = []
    for name in state.held_passes:
        recorded, wanted = state.models.get(name), models.get(name)
        if recorded == wanted:
            continue
        label = PASS_LABELS.get(name, name)
        if not recorded:
            raise ResumeRefused(
                f"{path} holds the {label} with no record of the model it was "
                "written with, so a resume cannot tell it from another run's. "
                "Use a new --output directory, or delete the state file to "
                "start over."
            )
        wrong.append((name, recorded, wanted))
    if not wrong:
        return
    said = "; ".join(
        f"the {PASS_LABELS.get(name, name)} written with {recorded}, and this run would "
        f"use {wanted}"
        for name, recorded, wanted in wrong
    )
    raise ResumeRefused(
        f"{path} holds {said}. A pass the checkpoint already holds keeps the model "
        f"it was written with: resume with {_model_flags(state, wrong)}, or use a "
        "new --output directory."
    )


def _model_flags(state: StoryState, wrong: Sequence[tuple[str, str, str | None]]) -> str:
    """The flags that give every held pass its recorded model back.

    `--model` sets every pass and `--audit-model` then the audits, so an
    audit written with another model is put back by `--audit-model`, never
    `--model`: the refusal used to advise `--model <audit's model>` for an
    `--audit-model` change, which would only have moved the mismatch onto
    every other pass.
    """
    held = {name: state.models[name] for name in state.held_passes if state.models.get(name)}
    others = {model for name, model in held.items() if name != "audit"}
    flags: list[str] = []
    if any(name != "audit" for name, _, _ in wrong):
        if len(others) != 1:
            each = ", ".join(
                f"{PASS_LABELS.get(name, name)} {model}" for name, model in held.items()
            )
            return f"the model each was written with ({each})"
        flags.append(f"--model {next(iter(others))}")
    audit = held.get("audit")
    if audit and (
        any(name == "audit" for name, _, _ in wrong) or (flags and {audit} != others)
    ):
        flags.append(f"--audit-model {audit}")
    return " ".join(flags)


def check_write_mode(state: StoryState, chapter_workers: int) -> None:
    """Refuse to continue a checkpoint in the other write mode.

    The modes keep different records — one for the story, or one per arc
    — and neither continues from the other. Resuming a sequential
    checkpoint with `--chapter-workers 2` found no arc record, treated
    every arc as unwritten, and dropped the paid chapters from the
    checkpoint on its next save; part two was then written with no part
    one at all. The other way round started from an empty record.
    """
    if not state.chapters:
        return
    in_parallel = set(state.arc_ledgers)
    if chapter_workers > 1:
        alone = [c.chapter_id for c in state.chapters if c.arc_id not in in_parallel]
        if alone:
            raise ResumeRefused(
                f"{', '.join(alone)} were written one chapter at a time, and "
                "arcs written in parallel cannot continue from that record "
                "without buying them again. Resume with --chapter-workers 1."
            )
    elif in_parallel:
        raise ResumeRefused(
            "this run was written arcs at a time (--chapter-workers above "
            "1), which keeps a record per arc rather than one for the "
            "story. Resume with the --chapter-workers it was started with."
        )


def open_checkpoint(
    path: Path,
    *,
    premise: str,
    plan: DurationPlan,
    models: Mapping[str, str],
    arcs_range: tuple[int, int],
    chapter_workers: int = 1,
) -> StoryState:
    """The checkpoint a resume of this run continues, or a refusal.

    Every check a resume makes before it reuses anything — the file reads,
    its version, the run's identity, the model of every pass it holds, the
    write mode — in one place, because two callers make them: the runner,
    and `generate --dry-run --resume`, whose pre-flight once listed the
    checkpoint as passed while the run it was reviewing refused it.
    """
    state = load_state(
        path,
        expect=fingerprint(premise, plan, None, arcs_range),
        legacy=(
            fingerprint(premise, plan, models, arcs_range),
            fingerprint(premise, plan, models, arcs_range, legacy=True),
        ),
        models=models,
        expect_identity=identity(premise, plan, arcs_range),
    )
    check_write_mode(state, chapter_workers)
    return state


__all__ = [
    "PASS_LABELS",
    "READABLE_VERSIONS",
    "STATE_FILE",
    "STATE_VERSION",
    "Agreement",
    "RecordedShape",
    "Regeneration",
    "ResumeRefused",
    "StoryState",
    "assumed_usd_of",
    "check_write_mode",
    "fingerprint",
    "identity",
    "identity_of_plan",
    "load_state",
    "open_checkpoint",
    "record_digests",
    "record_spend",
    "recorded_shape",
]
