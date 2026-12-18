"""Stage 1 orchestration — drives 1a through 1g into a finished script.

The chapter loop is strictly sequential and that is not an implementation
detail: chapter N is written against the ledger chapter N-1 produced, which is
the whole mechanism preventing drift across 36,000 words.

Two budgets bound the work, shared rather than separate (PRD 6.8):

* `max_total_regenerations` caps every rewrite in the run, whether triggered
  by a contradiction or by a quality gate. Without one shared ceiling the two
  loops can hand work back and forth indefinitely. Sized to the story unless
  set (`default_regenerations`).
* `max_gate_rounds` caps the outer gate passes.

On exhaustion, structural gates still fail the run and soft gates degrade to
warnings. A story whose protagonist de-levels is not shippable; one with a
pacing blemish is.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import ConfigError, MnpError, ProviderError, StoryGenerationError
from mnp_core.infra.hashing import content_hash, image_hash
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.script import Chapter, Script, Variant
from pydantic import ValidationError

from mnp_story.appearance import (
    CARRY_SELECTED,
    CARRY_SPAN,
    FIRST_CHAPTER,
    select_looks,
    variant_maps,
)
from mnp_story.audit import AuditReport, audit_chapter
from mnp_story.bible import BibleResult, generate_bible
from mnp_story.chapters import (
    ChapterResult,
    chapter_tail,
    generate_chapter,
    generate_chapter_outline,
)
from mnp_story.compaction import CompactionPlan, compact, plan_compaction
from mnp_story.duration import (
    MAX_ARC_CHAPTERS,
    MAX_ARCS,
    MAX_SCENE_NUMBER,
    SCENE_ROOM,
    DurationPlan,
    check_plan,
    scene_ceiling,
)
from mnp_story.estimate import (
    MEASURED_REGENERATIONS_PER_CHAPTER,
    arcs_written,
    chapters_in_scope,
    compactions_between,
    reconcile_calls,
)
from mnp_story.gate_inputs import build_gate_inputs
from mnp_story.gates import (
    GateConfig,
    GateReport,
    Severity,
    describe_demotion,
    describe_promotion,
    plan_demotions,
    plan_promotions,
    run_gates,
)
from mnp_story.generate import summarise_errors
from mnp_story.ledger import (
    LEDGER_TOKEN_BUDGET,
    LEGACY_LOOK_FOLD_MARK,
    Digest,
    Ledger,
    _ngrams,
    current_looks,
    fold_update,
    is_capacity_notice,
    merge_looks,
    merge_state,
    normalise_scene_id,
    reconcile_update,
    thread_key,
)
from mnp_story.models import (
    Arc,
    CastDemotion,
    CastPromotion,
    ChapterPlan,
    LedgerUpdate,
    Look,
    Outline,
    StoryBible,
    ThreadRegistryEntry,
)
from mnp_story.originality import ProtectedNames
from mnp_story.outline import generate_outline
from mnp_story.providers.llm.base import LLMProvider
from mnp_story.reconcile import (
    ArcReconciliation,
    PlacedFinding,
    place_findings,
    reconcile_arc,
)
from mnp_story.state import (
    STATE_VERSION,
    Agreement,
    StoryState,
    fingerprint,
    identity,
    open_checkpoint,
    record_digests,
    record_spend,
)

log = logging.getLogger(__name__)


#: Gate policies under which the run buys no repair at all (PRD 6.8): `warn`
#: reports and continues, `fail` aborts on any gate failure. Only
#: `regenerate` spends on gate rounds, crossing repairs, audit rewrites and
#: reconciliation rewrites (`StoryRunner.repairs`).
NO_REPAIR_POLICIES = frozenset({"warn", "fail"})


# `MAX_ARC_CHAPTERS` is the upper bound on `Arc.chapter_count` and `MAX_ARCS`
# the one on `Outline.arcs`, both read from the models (`duration`), so the arc
# range is sized before an outline is paid for rather than after it is rejected.


def _clamp_arcs(
    requested: tuple[int, int], chapters: int, *, floor: int = 1
) -> tuple[int, int]:
    """Keep the arc range inside what the chapter budget can hold.

    A story cannot have more arcs than chapters — each arc owns at least one —
    so asking for five arcs of a two-chapter story makes the outline
    unsatisfiable and burns two calls discovering it. A short story simply has
    fewer movements.

    `floor` is the part count. Parts are cut on arc boundaries and each needs
    an arc of its own, so a three-part story cannot be told in two arcs.

    A long story also needs *enough* arcs: an arc holds at most
    `MAX_ARC_CHAPTERS`, so forty-five chapters cannot be five arcs however the
    range is written. Raising the floor here costs nothing; discovering it
    from a rejected outline costs two calls.

    Nor more than an outline holds (`MAX_ARCS`): the bound is hidden from the
    model, so `--arcs 5-20` asked for up to twenty and bought a repair, or a
    failure, when it wrote more than twelve. A story needing more than that
    is refused before this (`duration.check_plan`).
    """
    lo, hi = requested
    needed = -(-chapters // MAX_ARC_CHAPTERS)  # ceil
    bottom = max(2, floor, needed)
    hi = max(bottom, min(max(hi, bottom), max(chapters, bottom), MAX_ARCS))
    lo = max(bottom, min(lo, hi))
    if (lo, hi) != requested:
        log.info(
            "arc range %s does not fit %d chapters; using %s",
            requested,
            chapters,
            (lo, hi),
        )
    return lo, hi


#: Every pass on one model, at one effort. Opus 5.5 at `high` is the first
#: configuration to pass every gate on a real run: a ten-chapter two-part
#: story, $19.53 over 49 calls, 1 h 52 min, both parts on length. Sonnet at
#: the inherited `xhigh` took twice as long and failed escalation; Sonnet at
#: `medium` wrote 20% short. The estimate tables are measured on exactly this
#: configuration, so changing it means re-measuring them (test_estimate.py).
DEFAULT_MODEL = "claude-opus-5-5"
#: Sent by both backends (`--effort`); the API's own default on Opus 5.5 is
#: `medium`, so it is always sent explicitly.
DEFAULT_EFFORT = "high"

DEFAULT_MODELS = dict.fromkeys(
    ("bible", "outline", "chapter_outline", "chapter", "ledger", "audit"), DEFAULT_MODEL
)


def default_model_for(provider: str) -> str:
    """The model a run on `provider` uses unless told otherwise.

    `DEFAULT_MODEL` everywhere but a backend that offers its own models under
    its own ids: Antigravity's `agy` has no Opus 5.5, so it has a default of
    its own (`antigravity_cli.DEFAULT_MODEL`).
    """
    if provider == "codex_cli":
        return "codex-default"
    if provider == "antigravity_cli":
        from mnp_story.providers.llm.antigravity_cli import DEFAULT_MODEL as AGY_MODEL

        return AGY_MODEL
    return DEFAULT_MODEL


def default_models_for(provider: str) -> dict[str, str]:
    """Every pass on `default_model_for(provider)`."""
    return dict.fromkeys(DEFAULT_MODELS, default_model_for(provider))


#: Why a repair the ceiling refused was skipped. Named so the CLI can report a
#: ceiling stop from `skipped_repairs` without matching on prose.
CEILING_REASON = "the --max-cost ceiling has been reached"

#: Why an arc reconciled once no longer counts as checked (PRD 6.9): the
#: record it was checked on is not the record that ships.
STALE_REASON = "its record, or an earlier arc's, was rewritten after it was checked"

#: The floor the budget has always had: PRD 6.8 shipped a flat six, which the
#: measured ten-chapter story spent exactly. A shorter story keeps it.
MIN_REGENERATIONS = 6


def default_regenerations(chapters: int) -> int:
    """The regeneration budget a story of this many chapters gets unless set.

    Sized from the rate the estimate's per-chapter figures carry, so the
    repairs a quote prices in are repairs the run may make. A flat six is
    spent by chapter eleven at the measured rate: a forty-five-chapter story
    then skipped every audit rewrite, crossing repair and gate round after
    that, and a crossing missed late in the last part had no repair left.
    """
    return max(MIN_REGENERATIONS, math.ceil(MEASURED_REGENERATIONS_PER_CHAPTER * chapters))


@dataclass
class RunBudget:
    #: `None` sizes it to the story; the runner fills it in from the plan.
    #: A number is the operator's `--max-regenerations`, taken as given.
    max_total_regenerations: int | None = None
    max_gate_rounds: int = 3
    audit_attempts_per_chapter: int = 2
    used: int = 0
    #: Every repair refused, and why. A skipped gate rewrite used to be one
    #: log line, so a story that ran out of budget looked, from its bundle,
    #: exactly like one that never needed the repairs.
    skipped: list[str] = field(default_factory=list)
    #: Parallel arc workers spend from one budget, so the check and the
    #: increment must be one step or two workers can pass the ceiling at once.
    _lock: threading.Lock = field(
        default_factory=threading.Lock, init=False, repr=False, compare=False
    )

    @property
    def limit(self) -> int:
        if self.max_total_regenerations is None:
            return MIN_REGENERATIONS
        return self.max_total_regenerations

    @property
    def exhausted(self) -> bool:
        return self.used >= self.limit

    def spend(self, why: str) -> bool:
        """Take one regeneration if any remain. Returns whether it was granted."""
        with self._lock:
            if self.exhausted:
                self.skipped.append(f"{why}: regeneration budget exhausted ({self.used} used)")
                log.warning(
                    "regeneration budget exhausted (%d used); skipping: %s",
                    self.used,
                    why,
                )
                return False
            self.used += 1
            used = self.used
        log.info("regeneration %d/%d: %s", used, self.limit, why)
        return True

    def skip(self, why: str, reason: str) -> None:
        """Record a repair not attempted for a reason other than the count."""
        with self._lock:
            self.skipped.append(f"{why}: {reason}")
        log.warning("skipping %s: %s", why, reason)


@dataclass
class Part:
    """One part of the story: one bundle, one video.

    A single-part story has exactly one of these and nothing about it is
    special — the part is the unit of delivery, not an extra layer that only
    long stories pay for.
    """

    number: int
    arcs: list[Arc]
    plans: list[ChapterPlan] = field(default_factory=list)
    chapters: list[Chapter] = field(default_factory=list)
    gates: GateReport | None = None
    #: The continuity record as it stood when this part ended, not when the
    #: story did. Writing the final ledger into every part would put part
    #: three's answers in part one's bundle — spoilers in the sidecar, and
    #: worse, a `validate` of part one that sees its open questions already
    #: closed and passes a structural gate it should fail.
    ledger: Ledger | None = None
    #: Carried here so a part's verdict reads the same wherever it is asked.
    gate_policy: str = "regenerate"
    #: Gated, and bundled, by an earlier invocation. Left exactly as it is:
    #: not re-gated, not rewritten, its bundle neither rewritten nor
    #: re-stamped. `--through-part 2 --resume` used to re-gate part one
    #: against the whole story's record, spend fresh rewrites on it, and
    #: overwrite a `part_01/script.json` the operator had just edited.
    delivered: bool = False
    #: The verdict it was gated to. Blank for a part adopted from a
    #: checkpoint that predates the record; its own `bundle.json` still
    #: carries the verdict it was written with, and a kept bundle is
    #: reported by that (`bundle._delivered_script`).
    recorded_verdict: str = ""

    @property
    def arc_ids(self) -> list[str]:
        return [a.arc_id for a in self.arcs]

    @property
    def is_written(self) -> bool:
        """Every planned chapter has its prose.

        Not merely some. A part the ceiling stopped partway used to count as
        written: `--through-part 1` then gated and recorded it, and the resume
        that bought its last chapter kept the old bundle, so that chapter
        shipped in none — or, one chapter in, the draft script refused to
        build and the run ended in a traceback.
        """
        return bool(self.plans) and {p.chapter_id for p in self.plans} <= {
            c.chapter_id for c in self.chapters
        }

    @property
    def total_words(self) -> int:
        return sum(c.word_count for c in self.chapters)

    @property
    def gate_verdict(self) -> str:
        if self.gates:
            return self.gates.verdict_under(self.gate_policy)
        # Never `pass` for a part no gate has been run on (CLAUDE.md).
        return self.recorded_verdict or "pass_with_warnings"


@dataclass
class StoryResult:
    bible: StoryBible
    outline: Outline
    chapters: list[Chapter]
    plans: list[ChapterPlan]
    ledger: Ledger
    gates: GateReport | None
    bible_result: BibleResult
    audits: dict[str, AuditReport] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    regenerations: int = 0
    #: The budget `regenerations` was spent against, and every repair it
    #: refused, so the bundle can say it ran out rather than only the log.
    max_regenerations: int = 0
    skipped_repairs: list[str] = field(default_factory=list)
    #: The ones this invocation refused. `skipped_repairs` carries the
    #: checkpoint's as well, so a resume that finished well under a raised
    #: ceiling reported the stop an earlier call had hit.
    skipped_this_run: list[str] = field(default_factory=list)
    #: Always at least one. `chapters`, `plans` and `gates` above are the
    #: whole story flattened, which is what a single-part run has always
    #: meant and what the bundle writer uses when there is only one.
    parts: list[Part] = field(default_factory=list)
    gate_policy: str = "regenerate"
    #: `StoryState.force_cleanup` as the run left it: the earlier story's
    #: files to remove before this one is written, and a sign that nothing
    #: on disk is this run's yet. None when there is no such run.
    force_cleanup: list[str] | None = None
    #: Cast members the cast-discipline gate moved down a tier, story-wide
    #: and across resumes (`StoryState.cast_demotions`, PRD 6.8 gate 10).
    cast_demotions: list[CastDemotion] = field(default_factory=list)
    #: Cast members it moved up a tier by their share of the scenes, likewise
    #: (`StoryState.cast_promotions`); whoever one displaced is a demotion.
    cast_promotions: list[CastPromotion] = field(default_factory=list)
    #: Compaction passes that succeeded in this invocation, and story-wide
    #: across resumes (PRD 6.6).
    compactions: int = 0
    compactions_total: int = 0
    #: The reconciliation audit of arcs written in parallel (PRD 6.9), as
    #: `quality_report.json` records it: `arcs` reconciled, `not_reconciled`
    #: with why, chapters `rewritten`, and findings left `unresolved`. None
    #: for a story written one chapter at a time, which has nothing to
    #: reconcile — so a report never implies a check that did not run.
    reconciliation: dict | None = None
    #: Every `regen-chapter` on the story, kept or discarded, as the
    #: checkpoint records it (`StoryState.regenerated`), for the report.
    regenerated: list[dict] = field(default_factory=list)
    #: Where `--gate-failure fail` stopped the prose (PRD 6.8): `part`, the
    #: one whose gates failed, `withheld`, the parts in scope it left
    #: unwritten, and `reason` in words (`StoryRunner._gate_stop`). None when
    #: it stopped nothing — under any other policy, or when the failing part
    #: was the last in scope.
    gate_stop: dict | None = None

    @property
    def total_words(self) -> int:
        return sum(c.word_count for c in self.chapters)

    @property
    def gate_verdict(self) -> str:
        """The worst verdict across every part.

        A story is only as shippable as its weakest part: one broken video in
        three is a broken release, not two thirds of a good one.
        """
        written = [p for p in self.parts if p.is_written]
        if not written:
            return self.gates.verdict_under(self.gate_policy) if self.gates else "pass"
        order = {"pass": 0, "pass_with_warnings": 1, "fail": 2}
        return max((p.gate_verdict for p in written), key=lambda v: order.get(v, 0))

    @property
    def pending_parts(self) -> list[Part]:
        """Not yet written in full. Empty unless `--through-part` was used."""
        return [p for p in self.parts if not p.is_written]

    @property
    def is_multipart(self) -> bool:
        return len(self.parts) > 1

    @property
    def contradictions_fixed(self) -> int:
        return sum(1 for r in self.audits.values() if not r.clean)


class StoryRunner:
    """Owns the sequential state: ledger, scene numbering, budget."""

    def __init__(
        self,
        *,
        provider: LLMProvider,
        plan: DurationPlan,
        models: dict[str, str] | None = None,
        costs: CostTracker | None = None,
        retry: RetryConfig | None = None,
        budget: RunBudget | None = None,
        gate_config: GateConfig | None = None,
        protected: ProtectedNames | None = None,
        arcs_range: tuple[int, int] = (5, 8),
        gate_policy: str = "regenerate",
        chapter_workers: int = 1,
        through_part: int | None = None,
        state_path: Path | None = None,
        resume: bool = False,
        on_progress=None,
        force_cleanup: list[str] | None = None,
        ledger_budget: int = LEDGER_TOKEN_BUDGET,
    ) -> None:
        self.provider = provider
        self.plan = plan
        #: The record's share of a prompt, in tokens (PRD 6.5, 6.6): past it
        #: the oldest facts are compacted (`_record_text`). Fixed in code as
        #: `llm.ledger_token_budget`; a test shrinks it to reach compaction.
        self.ledger_budget = ledger_budget
        #: Compaction's merged views, by the hash of what each covers. The
        #: checkpoint's own dict once `run` opens it (`StoryState.digests`);
        #: written only under `_save_lock`, and read through a copy
        #: (`_digest_view`), because parallel workers compact concurrently.
        self.digests: dict[str, Digest] = {}
        #: Compactions that succeeded in this invocation.
        self._compactions = 0
        #: Arcs this invocation did not reconcile, and why (PRD 6.9); and the
        #: ones the ceiling or a failure stopped, whose parts are then not
        #: recorded as gated, so the resume reconciles and gates them.
        self._reconcile_skipped: dict[str, str] = {}
        self._reconcile_pending: set[str] = set()
        self.models = {**DEFAULT_MODELS, **(models or {})}
        self.costs = costs or CostTracker()
        self.retry = retry
        self.budget = budget or RunBudget()
        if self.budget.max_total_regenerations is None:
            self.budget.max_total_regenerations = default_regenerations(
                plan.story_chapter_count
            )
        self.gate_config = gate_config or GateConfig()
        # Each chapter is written toward `words_per_chapter`, so that is what
        # the duration gate holds it to — not the part's target over however
        # many chapters the arc split happened to give the part.
        if self.gate_config.chapter_words_target is None:
            self.gate_config = replace(
                self.gate_config, chapter_words_target=plan.words_per_chapter
            )
        self.protected = protected
        # Against the whole story: the outline covers every part, and a part
        # needs an arc of its own, so the floor is the part count.
        self.arcs_range = _clamp_arcs(arcs_range, plan.story_chapter_count, floor=plan.parts)
        #: The most scenes a chapter's draft may hold: from the plan until the
        #: outline says how the parts fall, then from the outline (`_run`).
        self.scene_ceiling = scene_ceiling(plan)
        # Checkpointing is on whenever there is somewhere to write: the cost
        # is one small JSON write per chapter against a run measured in hours,
        # and a crash on a run that was never checkpointed cannot be resumed
        # retroactively. `resume` only decides whether existing state is read.
        self.state_path = Path(state_path) if state_path else None
        self.resume = resume
        # `warn` and `fail` skip the repair loop outright rather than running
        # it and discarding the result: the loop's only cost is chapter
        # rewrites, an operator who asked for warnings did not ask to pay for
        # them, and under `fail` any gate failure aborts (PRD 6.8) — a run
        # that buys repairs first is not one that aborts (`repairs`).
        self.gate_policy = gate_policy
        # Above 1, arcs are written concurrently and cross-arc continuity is
        # weakened. Default 1 because continuity is what this module is for.
        self.chapter_workers = max(1, chapter_workers)
        # Stop after this part's prose. The blueprint, the arc outline and
        # every chapter plan still cover the whole story — planning the
        # trajectory end to end is what stops later parts from drifting, and
        # it is the cheap half anyway. Only the prose, which is nearly the
        # entire bill, is bought a part at a time.
        self.through_part = through_part
        #: `(stage, detail, **position)`: where a pass has a position — arc
        #: or chapter `index` of `total`, a `part`, a gate `round` — it is
        #: passed as fields as well as in `detail`, for a supervisor to read.
        self.on_progress = on_progress or (lambda *_, **__: None)
        #: Chapters the checkpoint already held when this invocation began:
        #: what `_run_progress` leaves out of this run's own count.
        self._written_before: set[str] = set()
        #: Every write of the checkpoint, whole or spend-only, holds this:
        #: parallel workers save as their chapters land, and a failed call
        #: records its spend from whichever worker made it.
        self._save_lock = threading.RLock()
        #: Whether the checkpoint on disk is this run's — loaded by a resume,
        #: or written since. Until it is, a failure's spend is recorded in a
        #: checkpoint of its own where there is none, and never in, or over,
        #: somebody else's (`_save_spend`).
        self._saved = False
        #: A fresh `--force` run's list of the earlier story's files to remove
        #: once it has written its own (`StoryState.force_cleanup`).
        self.force_cleanup = list(force_cleanup) if force_cleanup is not None else None
        #: The state `run` works on, for `cleanup_done` afterwards.
        self._state: StoryState | None = None

    @property
    def repairs(self) -> bool:
        """Whether this run buys any repair: gate-round rewrites, crossing
        repairs, audit-contradiction rewrites, reconciliation rewrites.

        Only under `regenerate` (PRD 6.8). `warn` reports and continues;
        `fail` aborts on any gate failure, soft ones included. Under `fail`
        the runner used to buy every repair `regenerate` does and only then
        stamp the verdict — and go on to write later parts after one failed.
        Every place a repair is bought asks here, in both write paths and in
        `regen-chapter`, so the two policies cannot drift apart again.
        """
        return self.gate_policy not in NO_REPAIR_POLICIES

    def _stops_at(self, part: Part, parts: list[Part], state: StoryState) -> bool:
        """Whether `--gate-failure fail` ends the run's prose at `part`.

        True when the policy is `fail` and the part, written in full, ends up
        `fail` — judged as the run's verdict will judge it: a part an earlier
        invocation delivered by the verdict its own `bundle.json` carries,
        which `write_story` keeps and reports (`bundle._delivered_script`),
        so a part fixed by hand and validated does not stop the run, and
        every other part by its gates under this policy.
        """
        if self.gate_policy != "fail" or not part.is_written:
            return False
        if part.delivered and state.force_cleanup is None and self.state_path is not None:
            root = self.state_path.parent.parent
            folder = root if len(parts) == 1 else root / f"part_{part.number:02d}"
            if (folder / "script.json").is_file():
                try:
                    manifest = json.loads((folder / "bundle.json").read_text(encoding="utf-8"))
                    return str(manifest["gates"]["quality"]) == "fail"
                except (OSError, ValueError, KeyError, TypeError):
                    pass  # no verdict of its own: the re-gate stands, as there
        return part.gate_verdict == "fail"

    def _gate_stop(
        self, stopped: Part | None, parts: list[Part], state: StoryState
    ) -> dict | None:
        """`StoryResult.gate_stop`: the part `--gate-failure fail` stopped
        the run at and the parts in scope it left unwritten, or None when it
        withheld nothing — a failing last part in scope stops nothing, and
        the verdict says the rest."""
        if stopped is None:
            return None
        wanted = self._chapters_in_scope(parts, state.plans)
        written = state.completed_chapter_ids
        withheld = [
            p.number
            for p in parts
            if p.number > stopped.number
            and any(pl.chapter_id in wanted and pl.chapter_id not in written for pl in p.plans)
        ]
        if not withheld:
            return None
        return {
            "part": stopped.number,
            "withheld": withheld,
            "reason": (
                f"--gate-failure fail: part {stopped.number} failed its gates, so "
                f"no later part's prose was written (part(s) "
                f"{', '.join(map(str, withheld))} left unwritten)"
            ),
        }

    # -- the whole run -----------------------------------------------------

    def run(
        self, premise: str, *, run_audit: bool = True, run_originality: bool = True
    ) -> StoryResult:
        # What this invocation buys and the ceiling it runs under. Recorded
        # with the checkpoint (`StoryState.agreed`), so a resume knows what
        # was confirmed; the caller confirms a resume that asks for more
        # (`agreement_gap`) before it gets here.
        asked = Agreement(
            scope="prose",
            through_part=self.through_part,
            audit=run_audit,
            max_cost=self.costs.max_usd,
        )
        state = self._open_state(premise, asked)
        self._state = state
        self.digests = state.digests
        listener = self.costs.on_failure

        def failed(costs: CostTracker, stage: str) -> None:
            self._save_spend(state)
            if listener is not None:
                listener(costs, stage)

        # A failed call's spend reaches the checkpoint when it is booked, and
        # whatever stops the run records it again on the way out. Only the
        # next finished chapter used to save it, so a chapter that failed
        # took everything it had cost out of the record — and a resume's
        # ceiling, which counts the record, never saw it.
        self.costs.on_failure = failed
        try:
            return self._run(
                state, premise, run_audit=run_audit, run_originality=run_originality
            )
        except BaseException:
            self._save_spend(state)
            raise
        finally:
            self.costs.on_failure = listener

    def _run(
        self,
        state: StoryState,
        premise: str,
        *,
        run_audit: bool,
        run_originality: bool,
    ) -> StoryResult:
        restored = len(self.budget.skipped)
        self._written_before = set(state.completed_chapter_ids)

        # The ceiling is checked before every planning pass, not first at
        # chapter one: a ceiling below the planning cost bought the
        # blueprint, the outline and every arc's chapter plans before it
        # stopped, and a resume at an unchanged ceiling that had stopped in
        # planning bought the rest of it again.
        if state.bible is None:
            self.costs.checkpoint(where="the blueprint")
            self.on_progress("bible", "world, cast, power system")
            bible_result = generate_bible(
                premise,
                provider=self.provider,
                model=self.models["bible"],
                audit_model=self.models["audit"],
                protected=self.protected,
                costs=self.costs,
                retry=self.retry,
                run_audit=run_originality,
            )
            self._checkpoint(state.record_bible(bible_result))
        else:
            self.on_progress("resume", f"blueprint: {state.bible.title}")
            bible_result = state.bible_result()
        bible = bible_result.bible

        if state.outline is None:
            self.costs.checkpoint(where="the arc outline")
            self.on_progress("outline", "arcs, escalation, threads")
            state.outline = generate_outline(
                bible,
                self.plan,
                provider=self.provider,
                model=self.models["outline"],
                costs=self.costs,
                retry=self.retry,
                arcs_range=self.arcs_range,
            ).outline
            state.stage = "outline"
            self._checkpoint(state)
        else:
            self.on_progress("resume", f"outline: {len(state.outline.arcs)} arcs")
        outline = state.outline

        # Arcs are split into parts before any prose, and only on arc
        # boundaries, so every part ends on a payoff that was designed to
        # land rather than wherever a chapter count happened to run out.
        buckets = outline.assign_parts(self.plan.parts)
        parts = [
            Part(number=i, arcs=arcs, gate_policy=self.gate_policy)
            for i, arcs in enumerate(buckets, start=1)
        ]
        # Held to what the outline holds now it exists, free and before any
        # chapter is planned: an outline this build accepts always fits (the
        # arc outline's validation asks the same), but one a checkpoint kept
        # from an earlier build may not, and its prose would die building
        # the first bundle. Each draft is then held to the most scenes the
        # parts can take (`scene_ceiling`), in both write paths.
        split = [sum(a.chapter_count for a in arcs) for arcs in buckets]
        # Only what cannot fit (`held`): the outline is bought, and one an
        # earlier build accepted without headroom must stay resumable.
        check_plan(self.plan, part_chapters=split, held=True)
        self.scene_ceiling = scene_ceiling(self.plan, split)

        # Every arc planned, or only some: plans are checkpointed an arc at a
        # time, so a ceiling stop between two arcs keeps the ones bought.
        if _unplanned_arcs(outline, state.plans):
            self._plan_chapters(bible, outline, parts, state)
            state.stage = "chapter_plans"
            self._checkpoint(state)
        self._restore_part_plans(parts, state.plans)
        self._adopt_parts(state, parts)
        self._refold_looks(bible, outline, state, parts)
        self._keep_edited_parts(bible, outline, state, parts)
        self._warn_of_edited_parts(bible, outline, state, parts)

        # Story-wide, not per part: a part's first chapter still crosses from
        # the tier the previous part's last chapter was planned at.
        context = _plan_context(state.plans, outline)

        # Gated per part, because each part is what ships; the ledger and
        # scene numbering still run through all of them. Sequentially each
        # part is gated as soon as its prose exists, before the next is
        # written, so part two is written against the part-one prose that
        # ships rather than a draft a gate round later replaced — and one
        # call buys the same story as a part at a time. Parallel arcs land
        # in no particular order, so there every part waits for the last.
        #
        # Under `--gate-failure fail` any gate failure aborts (PRD 6.8): the
        # first part to fail is gated and bundled, and no later part's prose
        # is bought — in either path, so in parallel a part's arcs are written
        # concurrently and the part reconciled and gated before the next
        # part's arcs start. Parts an earlier invocation wrote in full are
        # still gated after the stop (free: `fail` buys no repair), and
        # nothing is recorded for the failing part, so a resume under another
        # policy gates it again and may repair it (`_gate_and_repair`).
        stopped: Part | None = None
        if self.chapter_workers > 1 and self.gate_policy == "fail":
            for part in parts:
                if stopped is None:
                    self._write_arcs_in_parallel(
                        bible,
                        outline,
                        state.plans,
                        state,
                        parts,
                        run_audit=run_audit,
                        arcs_of=part.arc_ids,
                    )
                self._reconcile_arcs(
                    bible,
                    outline,
                    state,
                    parts,
                    run_audit=run_audit,
                    context=context,
                    only=part.arc_ids,
                    withheld=(
                        f"--gate-failure fail stopped the run at part {stopped.number}"
                        if stopped is not None
                        else ""
                    ),
                )
                self._finish_part(
                    bible,
                    outline,
                    part,
                    parts,
                    state,
                    run_audit=run_audit,
                    context=context,
                )
                if stopped is None and self._stops_at(part, parts, state):
                    stopped = part
        elif self.chapter_workers > 1:
            self._write_arcs_in_parallel(
                bible, outline, state.plans, state, parts, run_audit=run_audit
            )
            # Before any part is gated: a rewrite for a cross-arc
            # contradiction is a chapter the gates must then judge.
            self._reconcile_arcs(
                bible, outline, state, parts, run_audit=run_audit, context=context
            )
            for part in parts:
                self._finish_part(
                    bible,
                    outline,
                    part,
                    parts,
                    state,
                    run_audit=run_audit,
                    context=context,
                )
        else:
            for part in parts:
                if stopped is None:
                    self._write_chapters(
                        bible,
                        outline,
                        part.plans,
                        state,
                        parts,
                        run_audit=run_audit,
                        context=context,
                    )
                self._finish_part(
                    bible,
                    outline,
                    part,
                    parts,
                    state,
                    run_audit=run_audit,
                    context=context,
                )
                if stopped is None and self._stops_at(part, parts, state):
                    stopped = part
        gate_stop = self._gate_stop(stopped, parts, state)
        if gate_stop is not None:
            self.on_progress(
                "parts",
                gate_stop["reason"],
                part=stopped.number,
                parts=len(parts),
            )

        state.stage = "gates"
        self._checkpoint(state)

        return StoryResult(
            bible=bible,
            outline=outline,
            chapters=list(state.chapters),
            plans=state.plans,
            ledger=state.ledger,
            gates=parts[0].gates if len(parts) == 1 else None,
            bible_result=bible_result,
            audits=dict(state.audits),
            warnings=[*bible_result.warnings, *state.chapter_warnings],
            regenerations=self.budget.used,
            max_regenerations=self.budget.limit,
            skipped_repairs=list(self.budget.skipped),
            skipped_this_run=list(self.budget.skipped[restored:]),
            parts=parts,
            gate_policy=self.gate_policy,
            force_cleanup=(
                list(state.force_cleanup) if state.force_cleanup is not None else None
            ),
            cast_demotions=list(state.cast_demotions),
            cast_promotions=list(state.cast_promotions),
            compactions=self._compactions,
            compactions_total=state.compactions,
            reconciliation=(
                self._reconciliation_report(outline, state)
                if self.chapter_workers > 1
                else None
            ),
            regenerated=[r.model_dump(mode="json") for r in state.regenerated],
            gate_stop=gate_stop,
        )

    def cleanup_done(self) -> None:
        """The story is written: clear `StoryState.force_cleanup` and save.

        Only then. Cleared any sooner, a resume would keep an earlier story's
        part as this run's and never remove the rest; left set, a later
        resume would remove files this run has since written.
        """
        state = self._state
        if state is None or state.force_cleanup is None:
            return
        state.force_cleanup = None
        try:
            self._checkpoint(state)
        except OSError:
            # The story is written; only the note that nothing is owed is
            # lost. A later resume removes the listed paths again and
            # rewrites every part it writes from the checkpoint.
            log.exception(
                "could not record in %s that --force's cleanup is done", self.state_path
            )

    def _chapters_in_scope(self, parts: list[Part], plans: list[ChapterPlan]) -> set[str]:
        """Chapter ids whose prose this invocation should buy.

        Everything, unless `--through-part` narrows it. Narrowing is the point
        of the flag: a nine-hour story is roughly $80 of prose, and buying it
        one video at a time means reading part one before paying for part two
        rather than after.
        """
        if not self.through_part:
            return {p.chapter_id for p in plans}
        return {
            plan.chapter_id
            for part in parts
            if part.number <= self.through_part
            for plan in part.plans
        }

    @staticmethod
    def _restore_part_plans(parts: list[Part], plans: list[ChapterPlan]) -> None:
        by_arc = {a: p for p in parts for a in p.arc_ids}
        for plan in plans:
            part = by_arc.get(plan.arc_id)
            if part is not None:
                part.plans.append(plan)

    @staticmethod
    def _adopt_parts(state: StoryState, parts: list[Part]) -> None:
        """Mark the parts an earlier invocation already gated and delivered.

        Only whole ones. A record of a part gated before all its chapters
        existed is dropped, so the part is gated once it is whole rather than
        kept as delivered while its remaining chapters ship in no bundle.
        """
        if state.state_version < STATE_VERSION:
            state.adopt_legacy({p.number: [plan.chapter_id for plan in p.plans] for p in parts})
        written = state.completed_chapter_ids
        for part in parts:
            if part.number not in state.parts_gated:
                continue
            if not {plan.chapter_id for plan in part.plans} <= written:
                del state.parts_gated[part.number]
                continue
            part.delivered = True
            part.recorded_verdict = state.parts_gated[part.number]

    def _refold_looks(
        self, bible: StoryBible, outline: Outline, state: StoryState, parts: list[Part]
    ) -> None:
        """Every change of look back in the record of a checkpoint an earlier
        build folded (PRD 8.3).

        That build folded a character's fifth look and every one after it
        into the fourth, which kept the fourth's start: stored in
        `state.ledger` and each arc's record, a resume carried on from the
        fold, and `render` showed it. Every change survives in the chapters'
        updates, so the looks are refolded from them (`_rebuild`, whose
        ledger no longer folds) — uncapped, their ids their places — and the
        fold's notices, which describe a record that no longer exists, leave
        the chapter warnings. Nothing else in the checkpoint changes; no
        model is called. Idempotent: on a checkpoint this build wrote it
        changes nothing. When a chapter has no update to refold (a version-1
        checkpoint), the stored looks stand and a warning says why.
        """
        if not state.chapters:
            return
        replay = self._rebuild(bible, outline, state, parts)
        if replay is None:
            if any(LEGACY_LOOK_FOLD_MARK in w for w in state.chapter_warnings):
                self._warn_once(
                    state,
                    "looks: this checkpoint folded later changes of look into an earlier "
                    "look, and a chapter written before each chapter's record update was "
                    "kept means they cannot be refolded; a folded look may be drawn "
                    "before the change that made it",
                )
            return
        state.ledger.appearances = {
            name: [look.model_copy() for look in looks]
            for name, looks in replay.story.appearances.items()
        }
        for arc_id, ledger in replay.arcs.items():
            if arc_id in state.arc_ledgers:
                state.arc_ledgers[arc_id].appearances = {
                    name: [look.model_copy() for look in looks]
                    for name, looks in ledger.appearances.items()
                }
        self._drop_legacy_fold_notices(state)

    @staticmethod
    def _drop_legacy_fold_notices(state: StoryState) -> int:
        """Take an earlier build's fold notices (`LEGACY_LOOK_FOLD_MARK`) out
        of the chapter warnings, once the record they describe is refolded:
        by `_refold_looks` on a resume, and by a kept regeneration, whose
        `_commit_rewrite` refolds every record from the chapters' updates.
        Left in, the rewritten bundle's report would say a look was folded
        that neither its record nor its script folds. How many went."""
        stale = [w for w in state.chapter_warnings if LEGACY_LOOK_FOLD_MARK in w]
        if stale:
            state.chapter_warnings = [w for w in state.chapter_warnings if w not in stale]
            log.info(
                "looks refolded from the chapters' updates: %d fold notice(s) an earlier "
                "build left are gone",
                len(stale),
            )
        return len(stale)

    def _shipped(
        self, bible: StoryBible, outline: Outline, state: StoryState, parts: list[Part]
    ) -> dict[str, dict]:
        """Each written chapter as a bundle carries it, by chapter id.

        With its scenes' `character_variants`, which are computed at bundle
        assembly from the record (`appearance.variant_maps`) and are not in
        the checkpoint's copy: compared bare, every bundle would read as
        edited. Built part by part, exactly as `write_bundle` builds each —
        that part's chapters and that part's own record (`_part_record`) —
        because which looks a part carries is chosen over its own chapters
        (`appearance.select_looks`): mapped with the story's record over
        every chapter, a part whose cast outgrew the four looks a bundle
        holds would read as edited.
        """
        replay = self._rebuild(bible, outline, state, parts)
        shipped: dict[str, dict] = {}
        for part in parts:
            mine = _chapters_of(part, state.chapters)
            if not mine:
                continue
            record = self._part_record(state, replay, part)
            shipped.update(
                (c.chapter_id, c.model_dump(mode="json"))
                for c in variant_maps(mine, bible, record)
            )
        rest = [c for c in state.chapters if c.chapter_id not in shipped]
        if rest:
            record = replay.story if replay is not None else state.ledger
            shipped.update(
                (c.chapter_id, c.model_dump(mode="json"))
                for c in variant_maps(rest, bible, record)
            )
        return shipped

    @staticmethod
    def _part_record(state: StoryState, replay: _Replay | None, part: Part) -> Ledger:
        """The record `part`'s bundle is built from, as `write_bundle` builds
        it: the part's own, as its last chapter left it, rebuilt from the
        updates — the story's so far while the part is not whole — and the
        checkpoint's record when there is no replay (a checkpoint from
        before each chapter's update was kept)."""
        if replay is None:
            return state.ledger
        return replay.parts.get(part.number) or replay.story

    def _keep_edited_parts(
        self, bible: StoryBible, outline: Outline, state: StoryState, parts: list[Part]
    ) -> None:
        """Keep, exactly as it is, a written part whose bundle was edited since
        an earlier invocation wrote it, though that invocation never recorded
        it as gated.

        A part whose gate rounds the ceiling or a provider cut short is left
        out of `parts_gated` on purpose, so a resume runs its rounds again —
        but its bundle was still written, the CLI says it is worth
        hand-editing, and the web module's Edit screen edits it. The resume
        then rewrote `script.json` from the checkpoint and re-stamped it:
        every edit reverted, silently, with the bundle vouching for the
        reverted text. An edited bundle is now adopted as delivered instead —
        not re-gated, not rewritten, reported by its own `bundle.json` — and
        its remaining rounds are not bought, since what they would rewrite is
        no longer what ships. Only a whole part, and never for a `--force`
        run, whose folder holds the earlier story's files. Compared by
        chapters, as `_warn_of_edited_parts` compares them, so a `validate`
        that only re-derived the plan counts is not an edit.
        """
        if self.state_path is None or state.force_cleanup is not None:
            return
        root = self.state_path.parent.parent
        written = state.completed_chapter_ids
        kept: dict[str, dict] | None = None
        for part in parts:
            if part.delivered or not part.plans:
                continue
            if not {plan.chapter_id for plan in part.plans} <= written:
                continue
            folder = root if len(parts) == 1 else root / f"part_{part.number:02d}"
            script = folder / "script.json"
            if not script.is_file():
                continue
            if kept is None:
                kept = self._shipped(bible, outline, state, parts)
            try:
                on_disk = Script.model_validate_json(script.read_text(encoding="utf-8"))
                same = _same_chapters(
                    on_disk, [kept.get(p.chapter_id) for p in part.plans]
                ) and not self.edited_fields(state, parts, part, on_disk)
            except (OSError, ValueError):
                same = False  # an edit that left it unreadable is an edit
            if same:
                continue
            part.delivered = True
            where = "script.json" if len(parts) == 1 else f"part_{part.number:02d}/script.json"
            self._warn(
                state,
                f"part {part.number}: {where} was edited after an earlier run wrote it, "
                "so it is kept as it is — not rewritten from the checkpoint, and its gate "
                "rounds, which that run cut short, are not run again",
            )

    def _warn_of_edited_parts(
        self, bible: StoryBible, outline: Outline, state: StoryState, parts: list[Part]
    ) -> None:
        """Say so when prose is bought after a delivered part that was edited.

        A delivered bundle is left alone so a hand edit survives, but the parts
        after it continue from the checkpoint — sequentially, its record and
        its last chapter's closing scenes — never from `part_NN/script.json`. An edit
        that killed someone there was contradicted by the next part, with
        nothing in the log or the bundle saying the edit had been ignored.
        The checkpoint sits in the bundle's `.work/`, so the parts are beside it.
        """
        if self.state_path is None or len(parts) < 2:
            return
        # A `--force` run that has not written its story yet: the parts in
        # the folder are the earlier story's, not edits of this one's.
        if state.force_cleanup is not None:
            return
        if self._chapters_in_scope(parts, state.plans) <= state.completed_chapter_ids:
            return
        root = self.state_path.parent.parent
        kept: dict[str, dict] | None = None
        for part in parts:
            script = root / f"part_{part.number:02d}" / "script.json"
            if not part.delivered or not script.is_file():
                continue
            if kept is None:
                kept = self._shipped(bible, outline, state, parts)
            try:
                on_disk = Script.model_validate_json(script.read_text(encoding="utf-8"))
                same = _same_chapters(
                    on_disk, [kept.get(p.chapter_id) for p in part.plans]
                ) and not self.edited_fields(state, parts, part, on_disk)
            except (OSError, ValueError):
                same = False
            if same:
                continue
            message = (
                f"part {part.number}: part_{part.number:02d}/script.json differs "
                "from the checkpoint's copy, and the parts after it are written "
                "from the checkpoint's copy, not from the edit"
            )
            if message in state.chapter_warnings:
                log.warning("%s", message)  # reported once, said every time
            else:
                self._warn(state, message)

    # -- checkpointing -----------------------------------------------------

    def _open_state(self, premise: str, asked: Agreement) -> StoryState:
        """Load prior state when resuming, or start a fresh checkpoint.

        The checks are `open_checkpoint`'s, the ones `generate --dry-run
        --resume` makes too, so a pre-flight cannot pass a checkpoint this
        refuses. A resume's agreement grows to cover what it asked for — its
        caller confirmed anything beyond the old one — and is saved at once,
        so a resume that fails before its first chapter does not ask again.
        """
        expect = fingerprint(premise, self.plan, None, self.arcs_range)
        if not (self.resume and self.state_path):
            return StoryState(
                fingerprint=expect,
                identity=identity(premise, self.plan, self.arcs_range),
                premise=premise,
                agreed=asked,
                force_cleanup=self.force_cleanup,
            )

        state = open_checkpoint(
            self.state_path,
            premise=premise,
            plan=self.plan,
            models=self.models,
            arcs_range=self.arcs_range,
            chapter_workers=self.chapter_workers,
        )
        state.premise = premise
        state.agreed = state.agreed.widened(asked) if state.agreed else asked
        state.restore_costs(self.costs)
        self.budget.used = state.regenerations_used
        self.budget.skipped = list(state.regenerations_skipped)
        if self.state_path.is_file():
            self._checkpoint(state)
        if state.chapters:
            self.on_progress(
                "resume",
                f"{len(state.chapters)} chapter(s) already written, "
                f"${self.costs.total_usd:.2f} already spent"
                + (
                    f" plus about ${self.costs.assumed_usd:.2f} assumed for calls "
                    "of unknown cost"
                    if self.costs.assumed_usd
                    else ""
                ),
                chapters_done=len(state.chapters),
            )
        return state

    def _checkpoint(self, state: StoryState) -> None:
        # The budget travels with every save, not only a chapter's. The gate
        # rounds spent without recording it: a measured checkpoint said 2
        # regenerations used where the log said 6, so a resume would have
        # bought four rewrites the budget had already paid for.
        with self._save_lock:
            state.regenerations_used = self.budget.used
            state.regenerations_skipped = list(self.budget.skipped)
            state.record_models(self.models)
            if self.state_path is not None:
                state.save(self.state_path, costs=self.costs)
                self._saved = True

    def _save_spend(self, state: StoryState) -> None:
        """Record what has been spent in the checkpoint now.

        Into the last good checkpoint, and only the spend and the repair
        budget (`record_spend`): the state in memory can be mid-chapter. A
        run with no checkpoint of its own yet — its first pass failed —
        gets one holding nothing but that spend and what it agreed, so a
        resume still counts it against the ceiling, but only where there
        is no checkpoint at all. One another run left is not this run's to
        write over until this run has something to put there: replaced by
        a spend-only record, an interrupted run's paid chapters, or an
        outline's reviewed blueprint, could never be resumed again — lost
        to a restart whose first call failed, or to the Ctrl-C of an
        operator who had just noticed a forgotten `--resume`. Nor is this
        run's spend put into it: `record_spend` would write this tracker's
        smaller total over that run's. Never raises: it runs on the way out
        of a failure, which is the error worth reporting.
        """
        if self.state_path is None:
            return
        try:
            with self._save_lock:
                if self._saved and self.state_path.is_file():
                    record_spend(
                        self.state_path,
                        self.costs,
                        regenerations_used=self.budget.used,
                        regenerations_skipped=self.budget.skipped,
                    )
                    return
                if self.state_path.is_file():
                    log.warning(
                        "$%.4f spent before this run's first checkpoint is not "
                        "recorded: %s holds another run's checkpoint, left as it was",
                        self.costs.total_usd,
                        self.state_path,
                    )
                    return
                StoryState(
                    fingerprint=state.fingerprint,
                    identity=dict(state.identity),
                    premise=state.premise,
                    agreed=state.agreed,
                    force_cleanup=state.force_cleanup,
                    regenerations_used=self.budget.used,
                    regenerations_skipped=list(self.budget.skipped),
                ).save(self.state_path, costs=self.costs)
                self._saved = True
        except Exception:
            log.exception("could not record the spend in %s", self.state_path)

    @staticmethod
    def _warn(state: StoryState, message: str) -> None:
        """A warning the bundle reports, not only the log."""
        log.warning("%s", message)
        state.chapter_warnings.append(message)

    # -- 1c ----------------------------------------------------------------

    def _plan_chapters(
        self, bible: StoryBible, outline: Outline, parts: list[Part], state: StoryState
    ) -> None:
        """Plan every arc `state.plans` has no plans for, into `state.plans`.

        The ceiling is checked before each arc's call and each arc is
        checkpointed as it lands. Checked only at chapter one, a ceiling
        below the planning cost bought every arc's plans first; and saved
        only once all of them existed, a stop between two arcs would have
        thrown away the plans already bought.
        """
        unplanned = set(_unplanned_arcs(outline, state.plans))
        for position, arc in enumerate(outline.arcs, start=1):
            if arc.arc_id not in unplanned:
                continue
            self.costs.checkpoint(where=f"the chapter plans for {arc.arc_id}")
            where = f"{arc.arc_id} of {len(outline.arcs)}"
            # The position as fields too: a supervisor showing "arc 3 of 7"
            # must not have to parse it back out of `detail` (PRD 12.7).
            fields: dict[str, object] = {
                "arc_id": arc.arc_id,
                "index": position,
                "total": len(outline.arcs),
            }
            if len(parts) > 1:
                part = next(p for p in parts if arc.arc_id in p.arc_ids)
                where = f"part {part.number}, {where}"
                fields["part"] = part.number
            self.on_progress("chapter_outline", f"{where}: {arc.title}", **fields)

            result = generate_chapter_outline(
                bible,
                outline,
                arc,
                provider=self.provider,
                model=self.models["chapter_outline"],
                # Arcs are planned in order, so the plans held are the arcs
                # before this one.
                first_chapter_index=len(state.plans) + 1,
                words_per_chapter=self.plan.words_per_chapter,
                # The story's last arc, not the part's. A part that ends
                # without a hook has no reason for anyone to open the next
                # one, so every part but the last closes on a cliffhanger.
                is_final_arc=(position == len(outline.arcs)),
                costs=self.costs,
                retry=self.retry,
                # The script gate's list: a name it would report in a title
                # or cliffhanger is repaired here, since no rewrite reaches it.
                protected_names=self.gate_config.protected_names,
                allowed_names=self.gate_config.allowed_names,
            )
            state.plans.extend(result.chapters)
            state.stage = f"chapter_plans:{arc.arc_id}"
            self._checkpoint(state)

    # -- 1d, 1e, 1f --------------------------------------------------------

    def _write_chapters(
        self,
        bible: StoryBible,
        outline: Outline,
        plans: list[ChapterPlan],
        state: StoryState,
        parts: list[Part],
        *,
        run_audit: bool,
        context: dict[str, tuple[str, int]],
    ) -> None:
        """Write `plans` one at a time, each against the record the last left.

        Called a part at a time, and everything is read from and written to
        `state`, so a part begins from whatever the previous part's gate
        rounds left — its rewritten prose, and the record rebuilt around it.
        """
        wanted = self._chapters_in_scope(parts, state.plans)
        written = state.completed_chapter_ids
        todo = [p for p in plans if p.chapter_id in wanted and p.chapter_id not in written]
        if not todo:
            return
        in_scope = [c for c in wanted if c not in self._written_before]
        arcs = {a.arc_id: a for a in outline.arcs}
        # Everything here resumes from the checkpoint rather than from zero.
        # The ledger especially: chapter N is composed against the record
        # chapter N-1 produced, so restarting it empty would silently drop the
        # continuity the finished chapters were written to hold.
        ledger = state.ledger
        # Open the outline's questions before chapter one is written, so both
        # the prose and the extraction pass see the ids the closure gate will
        # later check against. Idempotent, so resuming does not duplicate.
        ledger.seed_threads(outline.thread_registry)
        next_scene = state.next_scene_number
        tail = chapter_tail(state.chapters[-1]) if state.chapters else ""
        position = {p.chapter_id: i for i, p in enumerate(state.plans, start=1)}

        for plan in todo:
            # Before the chapter as well as after it. Checked only after, a
            # resume at an unchanged ceiling bought one more chapter before
            # stopping again, and so did the first chapter after a gate round.
            self.costs.checkpoint(where=f"the start of {plan.chapter_id}")
            arc = arcs.get(plan.arc_id) or outline.arcs[0]
            self.on_progress(
                "chapter",
                f"{plan.chapter_id} ({position[plan.chapter_id]}/{len(state.plans)}): "
                f"{plan.title}",
                chapter_id=plan.chapter_id,
                index=position[plan.chapter_id],
                total=len(state.plans),
                **self._run_progress(state, in_scope),
            )

            composed = self._compose_chapter(
                bible,
                outline,
                arc,
                plan,
                ledger,
                first_scene=next_scene,
                tail=tail,
                run_audit=run_audit,
                context=context,
            )
            next_scene = composed.result.next_scene_number
            tail = chapter_tail(composed.result.chapter)

            # After the ledger merge, not before: a chapter checkpointed
            # without the record it produced would resume with the next
            # chapter blind to it.
            self._checkpoint(
                state.record_chapter(
                    composed.result.chapter,
                    ledger=ledger,
                    audit=composed.report,
                    warnings=[*state.chapter_warnings, *composed.warnings],
                    regenerations_used=self.budget.used,
                    update=composed.update,
                )
            )
            _snapshot_part_ledger(parts, plan.chapter_id, ledger)

            # `--max-cost` was accepted by `generate` and never checked on
            # that path, so the only thing it bounded was an `outline` run —
            # a ceiling that silently does nothing is worse than no ceiling,
            # because it gets relied on. A chapter boundary is the right
            # place: the state is consistent and `--resume` continues from
            # exactly here, which is what the error tells the operator to do.
            self.costs.checkpoint(where=plan.chapter_id)

    def _run_progress(self, state: StoryState, in_scope: list[str]) -> dict[str, int]:
        """`done` of `in_scope`: how far this invocation is through the
        chapters it will write, for a progress bar (PRD 12.7).

        `index` of `total` is the chapter's place in the story, which is not
        progress: a `--through-part 1` run of three parts ends at "chapter 10
        of 30", a resume starts part-way, and parallel workers visit the
        story out of order. These count only what this run buys, and `done`
        only goes up.
        """
        mine = set(in_scope)
        done = sum(1 for c in state.chapters if c.chapter_id in mine)
        return {"done": done, "in_scope": len(in_scope)}

    def _write_arcs_in_parallel(
        self,
        bible: StoryBible,
        outline: Outline,
        plans: list[ChapterPlan],
        state: StoryState,
        parts: list[Part],
        *,
        run_audit: bool,
        arcs_of: Collection[str] | None = None,
    ) -> None:
        """Write arcs concurrently. PRD 6.9.

        `arcs_of` narrows it to those arcs — one part's, under `--gate-failure
        fail`, which gates each part before buying the next one's prose
        (`_run`). Scene blocks, the per-part records and the merged record
        are laid out over the whole story either way.

        **This trades continuity for wall clock, and the trade is real.** In
        the sequential path chapter N is written against the record chapter
        N-1 produced, which is the entire mechanism preventing drift across
        36,000 words. Here, arc 3 starts before arc 2 exists, so it cannot
        see what arc 2 established — it gets the blueprint, the outline and
        its own arc's record, and nothing else.

        Chapters *within* an arc stay strictly sequential, because that is
        where continuity matters most and where it is cheapest to keep.
        What is lost is cross-arc: a detail established in arc 2 and
        contradicted in arc 3 is not seen while either is written. The
        reconciliation audit afterwards (`_reconcile_arcs`) checks each arc's
        record against the arcs before it and rewrites what contradicts
        them — a repair after the fact, which a sequential run never needs.

        Use it for drafts. Leave it at 1 for anything you intend to produce.

        **Checkpointed per arc, not per chapter.** A sequential run saves
        after every chapter; here arcs finish out of order, so each one saves
        itself as it lands and a resumed run skips the arcs already done. An
        earlier version saved only once everything had finished, which meant
        a provider outage forty minutes in threw away every chapter written —
        the mode most likely to be used for a long run was the one that could
        not survive a hiccup.
        """
        import threading
        from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait

        #: Set when the run is ending: workers start no further chapter.
        stop = threading.Event()
        #: Every thread that has begun writing an arc, and every exception an
        #: arc raised, in the order they were raised (`write_arc`).
        workers: set[threading.Thread] = set()
        failures: list[BaseException] = []
        workers_lock = threading.Lock()
        by_arc: dict[str, list[ChapterPlan]] = {}
        for plan in plans:
            by_arc.setdefault(plan.arc_id, []).append(plan)

        finished = {
            a for a in state.arc_ledgers if a in by_arc and (arcs_of is None or a in arcs_of)
        }
        if finished:
            self.on_progress(
                "resume",
                f"{len(finished)} arc(s) already written: {', '.join(sorted(finished))}",
            )
        saving = threading.Lock()

        # Scene ids are allocated once and never reassigned (PRD 5.3), so each
        # arc gets a block wide enough that it cannot run into the next one.
        # Gaps between blocks are expected and allowed — the contract checks
        # scene ids for uniqueness, deliberately not contiguity.
        #
        # Blocks are laid out over every arc in the story, including the ones
        # this invocation is not writing. `--through-part 1` today and
        # `--through-part 2` tomorrow must not hand part two the ids part one
        # already spent.
        #
        # Twice the target a chapter, as always, unless the story's blocks
        # would run past the last four-digit id; then the most a draft may
        # hold (`scene_ceiling`), which no chapter can outgrow either.
        budget = SCENE_ROOM * max(1, self.plan.scenes_per_chapter)
        if len(plans) * budget > MAX_SCENE_NUMBER:
            budget = self.scene_ceiling
        starts: dict[str, int] = {}
        cursor = 1
        for arc_id, arc_plans in by_arc.items():
            starts[arc_id] = cursor
            cursor += len(arc_plans) * budget

        # `--through-part` narrows what gets bought, and parts cut on arc
        # boundaries, so the scope is whole arcs. The sequential path has
        # always honoured this; the parallel one used to write the entire
        # story regardless, which is the flag's one job and several hundred
        # dollars of prose on a long run.
        wanted = self._chapters_in_scope(parts, plans)
        every_arc = [
            arc_id
            for arc_id, arc_plans in by_arc.items()
            if any(p.chapter_id in wanted for p in arc_plans)
        ]
        in_scope = [a for a in every_arc if arcs_of is None or a in arcs_of]
        # Progress counts the whole invocation's chapters, a part at a time
        # too, so `done` only goes up (`_run_progress`).
        scope = [
            p.chapter_id
            for arc_id in every_arc
            for p in by_arc[arc_id]
            if p.chapter_id not in self._written_before
        ]

        arcs = {a.arc_id: a for a in outline.arcs}
        # From the whole story's plans, as sequentially. Each arc's opening
        # chapter used to be told it "does not cross", because the tier
        # before it came from the arc's own, still-empty record.
        context = _plan_context(plans, outline)
        # A part at a time (`arcs_of`), a part with nothing left to write is
        # not announced as a parallel pass of its own.
        if arcs_of is None or any(
            p.chapter_id not in self._written_before
            and p.chapter_id not in state.completed_chapter_ids
            for arc_id in in_scope
            for p in by_arc[arc_id]
        ):
            self.on_progress(
                "parallel",
                f"{len(in_scope)} arcs across {self.chapter_workers} workers "
                "— cross-arc continuity is weakened",
                arcs=len(in_scope),
                workers=self.chapter_workers,
            )
        position = {p.chapter_id: i for i, p in enumerate(plans, start=1)}

        def save_arc(
            arc_id: str,
            ledger: Ledger,
            chapters: list[Chapter],
            audits: dict[str, AuditReport],
            warnings: list[str],
            updates: dict[str, LedgerUpdate],
        ) -> None:
            """Fold one arc's progress into the shared checkpoint.

            Written to be safe to call repeatedly with a growing `chapters`:
            the arc's own entries are replaced, not appended to, so the state
            file holds one copy of each chapter and one copy of each warning
            however many times an arc saves. Warnings are keyed by chapter
            id, which is what they are prefixed with — filtering by arc id
            matches nothing and quietly duplicates the lot.
            """
            with saving:
                state.arc_ledgers[arc_id] = ledger.model_copy(deep=True)
                mine = {c.chapter_id for c in chapters}
                state.chapters = [c for c in state.chapters if c.chapter_id not in mine] + list(
                    chapters
                )
                state.audits.update(audits)
                state.chapter_updates.update(updates)
                state.chapter_warnings = [
                    w for w in state.chapter_warnings if _warning_chapter(w) not in mine
                ] + list(warnings)
                state.regenerations_used = self.budget.used
                state.stage = f"arc:{arc_id}"
                self._checkpoint(state)

        def write_arc(arc_id: str) -> None:
            # Registered before anything is bought, and only while the run is
            # not ending, under the lock the main thread reads the register
            # by once it has set `stop`: so every worker that buys anything
            # is one the main thread waits for (below), and one that picks
            # its arc up later starts nothing.
            with workers_lock:
                if stop.is_set():
                    return
                workers.add(threading.current_thread())
            try:
                write_one_arc(arc_id)
            except BaseException as exc:
                with workers_lock:
                    failures.append(exc)
                raise

        def write_one_arc(arc_id: str) -> None:
            arc_plans = by_arc[arc_id]
            mine = {p.chapter_id for p in arc_plans}
            # Chapters this arc already paid for on an earlier attempt, in
            # plan order — the state file holds them in completion order,
            # which across arcs is not the same thing.
            done = {c.chapter_id: c for c in state.chapters if c.chapter_id in mine}
            chapters: list[Chapter] = [
                done[p.chapter_id] for p in arc_plans if p.chapter_id in done
            ]
            audits: dict[str, AuditReport] = {
                k: v for k, v in state.audits.items() if k in mine
            }
            updates: dict[str, LedgerUpdate] = {
                k: v for k, v in state.chapter_updates.items() if k in mine
            }
            # Carried forward, not discarded: a dropped name or an unresolved
            # contradiction from the first attempt is still true of the
            # chapter the resume is keeping.
            warnings: list[str] = [
                w for w in state.chapter_warnings if _warning_chapter(w) in mine
            ]

            ledger = state.arc_ledgers.get(arc_id)
            if ledger is None:
                # Nothing of this arc is written. A chapter written one at a
                # time has no arc record to continue from, and
                # `_refuse_mode_switch` stops such a checkpoint at the door:
                # treating its arc as unwritten here once dropped every paid
                # chapter it held.
                ledger = Ledger()
                ledger.seed_threads(outline.thread_registry)
            if chapters:
                # Resume mid-arc: continue the arc's own scene block rather
                # than restarting it, or the second attempt reissues ids the
                # first one already spent.
                next_scene = int(chapters[-1].scenes[-1].scene_id[:4]) + 1
                tail = chapter_tail(chapters[-1])
            else:
                next_scene = starts[arc_id]
                tail = ""

            for plan in arc_plans:
                if plan.chapter_id in done:
                    continue
                # The run is stopping — Ctrl-C, or another arc failed — so no
                # new chapter is started. One already in flight is finished
                # and saved: its prose is bought either way.
                if stop.is_set():
                    return
                # Before each chapter as well as after. Every arc is queued
                # up front, and one that started after the ceiling tripped
                # bought a whole chapter before its first check: two workers
                # and eight arcs bought seven against a ceiling of one.
                self.costs.checkpoint(where=f"the start of {plan.chapter_id}")
                # As the sequential path reports each chapter. This one said
                # "parallel" once and then nothing until every arc was done,
                # so a supervisor could show no chapter of the run at all.
                with saving:
                    so_far = self._run_progress(state, scope)
                self.on_progress(
                    "chapter",
                    f"{plan.chapter_id} ({position[plan.chapter_id]}/{len(plans)}): "
                    f"{plan.title}",
                    chapter_id=plan.chapter_id,
                    index=position[plan.chapter_id],
                    total=len(plans),
                    **so_far,
                )
                composed = self._compose_chapter(
                    bible,
                    outline,
                    arcs.get(arc_id) or outline.arcs[0],
                    plan,
                    ledger,
                    first_scene=next_scene,
                    tail=tail,
                    run_audit=run_audit,
                    context=context,
                )
                if composed.report is not None:
                    audits[plan.chapter_id] = composed.report
                updates[plan.chapter_id] = composed.update
                warnings.extend(composed.warnings)
                chapters.append(composed.result.chapter)
                next_scene = composed.result.next_scene_number
                tail = chapter_tail(composed.result.chapter)
                # Saved per chapter, not per arc, and before the budget is
                # checked. Both orderings matter: a run that saves only when
                # an arc completes throws away everything in flight when any
                # one call finally fails, and a budget stop that raises
                # before the save discards the very chapter that broke the
                # ceiling.
                save_arc(arc_id, ledger, chapters, audits, warnings, updates)
                # Several arcs are spending at once, so the overshoot past a
                # limit is the chapters already in flight rather than one.
                # Raising it stops this arc; the others keep what they have
                # already saved, and stop at their next chapter's check.
                self.costs.checkpoint(where=plan.chapter_id)

        # Not `with pool: pool.map(...)`: on Ctrl-C that cancelled the arcs
        # still queued and then waited for the running ones, and each ran its
        # whole arc — a Ctrl-C at the first chapter went on to buy every
        # remaining chapter of the arcs in flight. The main thread waits in
        # short steps, so an interrupt is seen at once, and anything that
        # ends the run tells every worker to start no further chapter.
        #
        # The pool's own bookkeeping is not enough to wait on. `submit` queues
        # the arc, then starts a thread and waits for it to begin, and only
        # then records it among the threads `shutdown(wait=True)` joins: a
        # Ctrl-C in that wait left a worker that had already picked up its
        # arc unjoined, and its future never reached `futures`, so nothing
        # cancelled it — it bought its chapter after `run()` had raised and
        # wrote the checkpoint behind the caller's back. So each worker
        # registers itself (`write_arc`), and the run waits for every one.
        pool = ThreadPoolExecutor(max_workers=self.chapter_workers)
        futures = []
        try:
            # Inside the `try`: the first arc is writing before the last is
            # submitted, and an interrupt can land in between.
            for arc_id in in_scope:
                futures.append(pool.submit(write_arc, arc_id))
            pending = set(futures)
            while pending:
                done, pending = wait(pending, timeout=0.5, return_when=FIRST_EXCEPTION)
                if any(f.exception() is not None for f in done if not f.cancelled()):
                    break
        finally:
            # However the run ends — finished, an arc failed, Ctrl-C — no
            # worker starts another chapter (when it finished none is left).
            stop.set()
            for future in futures:
                future.cancel()
            pool.shutdown(wait=True)
            with workers_lock:
                started = list(workers)
            for thread in started:
                thread.join()
        # The arc that failed first. When several do — every arc's prose
        # timing out at once — the run ends on what went wrong first, as the
        # sequential path does, not on whichever future a set yielded first;
        # a ceiling that failure tripped stops the other arcs at their next
        # check, and the resume meets it before its first call.
        if failures:
            raise failures[0]

        # A part's record is the story as it stood when that part ended, not
        # when the whole story did. Sequentially that is a snapshot taken at
        # the right moment; here the arcs finish out of order, so it is the
        # merge of every arc up to and including the part's own — which is
        # the same thing, because parts cut on arc boundaries. Handing every
        # part the final ledger would tell part one about threads closed in
        # part three, and its closure gate would pass on evidence that does
        # not exist yet in its own bundle.
        written = [a for a in outline.arc_ids if a in state.arc_ledgers]
        for part in parts:
            through = [written.index(a) for a in part.arc_ids if a in state.arc_ledgers]
            if through:
                part.ledger = _merge_ledgers(
                    [state.arc_ledgers[a] for a in written[: max(through) + 1]]
                )
        # No arc written alone reaches a character's last look id when only
        # their sum does, so the merge says what it leaves out, worded and
        # placed as the sequential path's fold says it (`_compose_chapter`).
        notices: list[tuple[str, str]] = []
        state.ledger = _merge_ledgers(
            [state.arc_ledgers[a] for a in written], look_notices=notices
        )
        for chapter_id, notice in notices:
            self._warn_once(state, f"{chapter_id} ledger: {notice}")

        # Put back in outline order: the story is read in the order it was
        # planned, and the per-chapter saves appended in whatever order the
        # workers finished.
        order = {p.chapter_id: i for i, p in enumerate(plans)}
        state.chapters.sort(key=lambda c: order.get(c.chapter_id, len(order)))
        state.chapter_warnings.sort(key=lambda w: order.get(_warning_chapter(w), len(order)))
        self._checkpoint(state)

    def _compose_chapter(
        self,
        bible: StoryBible,
        outline: Outline,
        arc: Arc,
        plan: ChapterPlan,
        ledger: Ledger,
        *,
        first_scene: int,
        tail: str,
        run_audit: bool,
        context: dict[str, tuple[str, int]],
        standing_fixes: Sequence[str] = (),
        banned: Sequence[str] = (),
        slot: Sequence[str] | None = None,
        regen: bool = False,
        notes: str = "",
    ) -> _Composed:
        """Write, audit, extract and fold one chapter into `ledger`.

        **The one per-chapter step every path runs**, so a rule added here is
        stated once. The parallel path was a second copy of this and drifted
        each time: no unresolved-contradiction warning, and every arc opening
        told "does not cross" because its tier came from an empty record. Gate
        rewrites were a third, and skipped the audit and the extraction
        entirely; they come through here now, with the gate's findings as
        `standing_fixes`, its phrases as `banned`, and the chapter's own
        scene ids as `slot` (`_gate_and_repair`). So does `regen-chapter`
        (`regenerate`): a gate rewrite the operator asked for, `regen` set
        and `notes` their reason, which the prompt shows first.

        Extraction runs into a copy. A planned crossing the prose did not land
        is only visible once the chapter is read back, and the one place a
        repair can still change the outcome is here, before the checkpoint —
        the escalation gate at the end of a part has no repair path. So the
        copy is discarded, the chapter rewritten once, and the record committed
        only from the draft that is kept. A measured run left two such
        crossings on the table with half its regeneration budget unspent.
        """
        planned_before, chapters_left = context.get(plan.chapter_id, ("", 0))
        # The audit compares against the record as it stood *before* this
        # chapter. Merging first would put the chapter's own claims into
        # the record, and nothing would ever contradict. Compacted first
        # when it has outgrown the prompt (PRD 6.6): here, once per chapter
        # boundary, for every path — first drafts sequential and in
        # parallel, gate rewrites and reconciliation rewrites alike.
        record_before, record_notes = self._record_text(ledger, chapter_id=plan.chapter_id)
        owed = _threads_owed(outline, arc.arc_id, ledger)
        # Each cast member as they look going in (PRD 8.3): the prose and its
        # image prompts follow the look production will draw. A parallel arc
        # sees only its own arc's changes, as it sees only its own record.
        looks = current_looks(bible, ledger)

        def write(extra: Sequence[str] = ()):
            return self._write_one_chapter(
                bible,
                arc,
                plan,
                ledger,
                record_before,
                first_scene,
                tail,
                run_audit=run_audit,
                previous_tier=planned_before,
                threads_owed=owed,
                chapters_left_in_arc=chapters_left,
                standing_fixes=[*standing_fixes, *extra],
                banned=banned,
                slot=slot,
                looks=looks,
                regen=regen,
                notes=notes,
            )

        result, report = write()
        # What the record held going in. A parallel arc starts from a fresh
        # record, so the plan stands in for it there.
        before = ledger.protagonist_tier or planned_before
        trial, update, problems = self._extract(
            bible, plan, ledger, result, report, planned_before
        )
        after = trial.chapter_tiers.get(plan.chapter_id, "")
        ladder = bible.power_system.tiers
        missed = _missed_crossing(plan.tier_at_chapter, planned_before, before, after, ladder)

        # `warn` never regenerates and `fail` aborts rather than repairs (PRD
        # 6.8: `repairs`), and the budget is shared.
        if (
            missed
            and self.repairs
            and self.budget.spend(
                f"{plan.chapter_id}: planned crossing to {plan.tier_at_chapter} not on the page"
            )
        ):
            fix = (
                f"tier: the plan has the protagonist cross from {before} to "
                f"{plan.tier_at_chapter} in this chapter, but the previous draft "
                f"never showed it; the record still reads {after or before}. Show "
                "the crossing in a scene of its own and name the rung, "
                f"{plan.tier_at_chapter}, in the narration: what it costs, and "
                "what he can do after it that he could not before."
            )
            # Same first scene: the discarded draft's ids were never saved.
            result, report = write([fix])
            trial, update, problems = self._extract(
                bible, plan, ledger, result, report, planned_before
            )
            after = trial.chapter_tiers.get(plan.chapter_id, "")
            missed = _missed_crossing(
                plan.tier_at_chapter, planned_before, before, after, ladder
            )

        # Committed in place: both loops, and the state they checkpoint, hold
        # references to this ledger object.
        for name in Ledger.model_fields:
            setattr(ledger, name, getattr(trial, name))

        warnings: list[str] = [f"{plan.chapter_id}: {note}" for note in record_notes]
        if report is not None:
            warnings.extend(f"{plan.chapter_id}: {w}" for w in report.continuity_warnings)
            # Minor findings are reported, never regenerated (PRD 6.7). They
            # used to survive only in `.work/*.audit.json`.
            warnings.extend(f"{plan.chapter_id}: minor contradiction {c}" for c in report.minor)
            if not report.clean:
                warnings.append(
                    f"{plan.chapter_id}: {len(report.major)} unresolved contradiction(s) "
                    + (
                        f"reported, not rewritten under --gate-failure {self.gate_policy}"
                        if not self.repairs
                        else "after the regeneration budget"
                    )
                )
        if result.unresolved_names:
            warnings.append(
                f"{plan.chapter_id}: dropped unknown names {result.unresolved_names}"
            )
        warnings.extend(f"{plan.chapter_id} ledger: {p}" for p in problems)
        if missed:
            warnings.append(
                f"{plan.chapter_id}: planned crossing {before} -> "
                f"{plan.tier_at_chapter} is not on the page; the ledger reads "
                f"{after or 'nothing'}"
            )
        return _Composed(result=result, report=report, warnings=warnings, update=update)

    def _extract(
        self,
        bible: StoryBible,
        plan: ChapterPlan,
        ledger: Ledger,
        result: ChapterResult,
        report: AuditReport | None,
        planned_before: str = "",
    ) -> tuple[Ledger, LedgerUpdate, list[str]]:
        """Extract one chapter into a copy of the record, leaving it untouched.

        Returns the update as folded, too: it is what the record is rebuilt
        from when a later rewrite replaces some other chapter.
        """
        trial = ledger.model_copy(deep=True)
        update, dropped = reconcile_update(
            trial,
            result.chapter,
            bible,
            provider=self.provider,
            model=self.models["ledger"],
            planned_tier=plan.tier_at_chapter,
            planned_before=planned_before,
            # A chapter accepted with unresolved majors hands them over, so
            # the claim the audit rejected never becomes a recorded fact.
            disputed=report.major if report is not None and not report.clean else (),
            costs=self.costs,
            retry=self.retry,
        )
        problems = fold_update(
            trial, update, result.chapter, tier_ladder=bible.power_system.tiers
        )
        return trial, update, [*dropped, *problems]

    # -- compaction (PRD 6.6) ------------------------------------------------

    def _digest_view(self) -> dict[str, Digest]:
        """A copy of the cached digests: other workers may be adding to them."""
        with self._save_lock:
            return dict(self.digests)

    def _record_text(
        self, ledger: Ledger, *, chapter_id: str = "", arc_id: str = ""
    ) -> tuple[str, list[str]]:
        """The record as a prompt shows it, compacted first if it overflows.

        Returns the text and what a chapter's warnings should say about it:
        nothing when the prompt holds the whole record — merged or not —
        and, when it could not, what it left out and why. Compaction runs
        only when the record overflows (`plan_compaction`): past its token
        budget, or a list past the forty a prompt shows. At most one call
        here, and the ceiling is checked before it; a compaction the ceiling
        refuses, or that fails, leaves the bounded view — the newest lines
        that fit — which is the fallback and says so.

        `chapter_id` or `arc_id` says whose prompt it is, for the progress
        event: a chapter's, or an arc's reconciliation audit.
        """
        plan = plan_compaction(ledger, self._digest_view(), budget=self.ledger_budget)
        why = ""
        if plan is not None:
            why = self._compact(ledger, plan, chapter_id=chapter_id, arc_id=arc_id)
        shown = ledger.rendered(token_budget=self.ledger_budget, digests=self._digest_view())
        if shown.bounded and not why:
            why = (
                "compacted, and still over it"
                if plan is not None
                else "too little of it is old enough to merge"
            )
        notes: list[str] = []
        if shown.bounded:
            notes.append(
                f"written against a record past its prompt budget: {shown.shortfall()} "
                "not shown" + (f" ({why})" if why else "")
            )
        return shown.text, notes

    def _compact(
        self, ledger: Ledger, plan: CompactionPlan, *, chapter_id: str, arc_id: str
    ) -> str:
        """Run one compaction and cache its digests. '' when it did, else why not.

        The call is booked under `compaction` like any other (`call_counted`,
        a failed attempt included), goes through the heartbeat's provider,
        and is refused past the `--max-cost` ceiling. Its digests reach the
        checkpoint at once (`record_digests`), so a chapter that fails after
        it does not lose a compaction already paid for.
        """
        where: dict[str, object] = {}
        if chapter_id:
            where["chapter_id"] = chapter_id
        elif arc_id:
            where["arc_id"] = arc_id
        fields: dict[str, object] = {
            "through": plan.through,
            "tokens_before": plan.tokens,
            "budget": plan.budget,
            **where,
        }
        if self.costs.exceeded:
            reason = f"compaction was not run: {CEILING_REASON}"
        else:
            try:
                done = compact(
                    plan,
                    provider=self.provider,
                    model=self.models["ledger"],
                    costs=self.costs,
                    retry=self.retry,
                )
            except (MnpError, ValidationError) as exc:
                reason = f"compaction failed: {type(exc).__name__}: {_describe(exc)}"
            else:
                reason = ""
        if reason:
            log.warning("record through %s: %s", plan.through, reason)
            self.on_progress(
                "compaction",
                f"record through {plan.through}: {reason}; prompts show the newest "
                "lines that fit",
                compacted=False,
                reason=reason,
                **fields,
            )
            return reason

        with self._save_lock:
            for digest in done.digests:
                self.digests[digest.key] = digest
            self._compactions += 1
            if self._state is not None:
                self._state.compactions += 1
        self._save_digests()
        after = ledger.rendered(
            token_budget=plan.budget, digests=self._digest_view(), quiet=True
        ).tokens
        said = [f"~{plan.tokens:,} -> ~{after:,} tokens against {plan.budget:,}"]
        if done.facts_merged:
            said.append(f"{done.facts_merged} facts merged into {done.facts_into}")
        if done.items_merged:
            said.append(
                f"{done.items_merged} list items merged into {done.items_into} "
                f"({', '.join(f'{j.who} {j.list_name}' for j in plan.lists)})"
            )
        self.on_progress(
            "compaction",
            f"record through {plan.through}: " + "; ".join(said),
            compacted=True,
            tokens_after=after,
            facts_merged=done.facts_merged,
            facts_into=done.facts_into,
            items_merged=done.items_merged,
            items_into=done.items_into,
            **fields,
        )
        return ""

    def _save_digests(self) -> None:
        """Compaction's digests into the checkpoint on disk now. Never raises."""
        if self.state_path is None or self._state is None:
            return
        try:
            with self._save_lock:
                if self._saved and self.state_path.is_file():
                    record_digests(self.state_path, self.digests, self._state.compactions)
        except Exception:
            log.exception("could not record the compaction in %s", self.state_path)

    def _write_one_chapter(
        self,
        bible: StoryBible,
        arc: Arc,
        plan: ChapterPlan,
        ledger: Ledger,
        record_before: str,
        first_scene: int,
        tail: str,
        *,
        run_audit: bool,
        previous_tier: str = "",
        threads_owed: list[ThreadRegistryEntry] | None = None,
        chapters_left_in_arc: int = 0,
        standing_fixes: list[str] | None = None,
        banned: Sequence[str] = (),
        slot: Sequence[str] | None = None,
        looks: dict[str, Look] | None = None,
        regen: bool = False,
        notes: str = "",
    ) -> tuple[ChapterResult, AuditReport | None]:
        """Write, audit, and rewrite while the budget allows — never under
        `--gate-failure warn` or `fail`, which report a major and rewrite
        nothing (`repairs`).

        `standing_fixes` are carried into every attempt, an audit rewrite
        included, so fixing a contradiction cannot undo the repair that
        called for this draft. `banned` goes first in the ban list, which the
        prompt cuts at twenty: behind the record's own overused phrases,
        hundreds of them by mid-story, a gate's phrase would never be shown.
        `regen` heads every attempt as the operator's request, `notes` first.
        """
        report: AuditReport | None = None
        result: ChapterResult | None = None
        standing = list(standing_fixes or [])
        fixes = standing

        for attempt in range(1, self.budget.audit_attempts_per_chapter + 1):
            result = generate_chapter(
                bible,
                arc,
                plan,
                provider=self.provider,
                model=self.models["chapter"],
                scenes_target=self.plan.scenes_per_chapter,
                max_scenes=self.scene_ceiling,
                words_target=self.plan.words_per_chapter,
                first_scene_number=first_scene,
                ledger_text=record_before,
                previous_tail=tail,
                banned_phrases=list(dict.fromkeys([*banned, *ledger.overused_phrases()])),
                previous_tier=previous_tier,
                threads_owed=threads_owed or (),
                chapters_left_in_arc=chapters_left_in_arc,
                fix_instructions=fixes,
                # A repair is a review finding, not a contradiction; the
                # heading has to name the fault it is asking to fix. A
                # regeneration is neither: somebody asked for it.
                fix_reason="regen" if regen else "gates" if standing else "audit",
                operator_notes=notes,
                costs=self.costs,
                retry=self.retry,
                looks=looks,
            )
            if slot is not None:
                # Before the audit and the extraction, which both cite ids.
                result = _fit_to_slot(result, slot)
            if not run_audit:
                return result, None

            report = audit_chapter(
                result.chapter,
                record_before,
                provider=self.provider,
                model=self.models["audit"],
                world_rules=bible.world.rules,
                costs=self.costs,
                retry=self.retry,
            )
            if report.clean:
                return result, report

            if attempt == self.budget.audit_attempts_per_chapter:
                break
            # `warn` never regenerates, report only, and `fail` aborts rather
            # than repairs (PRD 6.8), as the crossing repair, the gate rounds
            # and the reconciliation rewrites honour: the majors stand,
            # reported by `_compose_chapter`.
            if not self.repairs:
                break
            if not self.budget.spend(
                f"{plan.chapter_id}: {len(report.major)} contradiction(s)"
            ):
                break
            fixes = [*standing, *report.as_instructions()]

        assert result is not None
        return result, report

    # -- 1g ----------------------------------------------------------------

    def _finish_part(
        self,
        bible: StoryBible,
        outline: Outline,
        part: Part,
        parts: list[Part],
        state: StoryState,
        *,
        run_audit: bool,
        context: dict[str, tuple[str, int]],
    ) -> None:
        """Gate a written part, unless an earlier invocation already has."""
        part.chapters = _chapters_of(part, state.chapters)
        if not part.is_written:
            done = len(part.chapters)
            self.on_progress(
                "parts",
                f"part {part.number}/{len(parts)}: "
                + (
                    f"{done} of {len(part.plans)} chapters written; gated once the rest are"
                    if done
                    else "planned, not yet written"
                ),
                part=part.number,
                parts=len(parts),
            )
            return
        # This part's record, not the finished story's. Judging part one
        # against the final ledger shows it answers questions it has not
        # reached yet, citing scenes it does not contain. Rebuilt rather than
        # remembered, because a resume never saw the moment it was taken.
        replay = self._rebuild(bible, outline, state, parts)
        if replay is not None and part.number in replay.parts:
            part.ledger = replay.parts[part.number]

        if part.ledger is None:
            part.ledger = state.ledger
            if state.ledger.through_chapter != part.chapters[-1].chapter_id:
                message = (
                    f"part {part.number}: its own record could not be rebuilt "
                    "from a checkpoint this old, so it is gated against the "
                    f"record through {state.ledger.through_chapter or 'nothing'}"
                )
                # A delivered part is gated again on every resume, and its
                # kept bundle is reported by its own verdict, not this one.
                if part.delivered:
                    log.warning("%s", message)
                else:
                    self._warn(state, message)

        if part.delivered:
            self.on_progress(
                "parts",
                f"part {part.number}/{len(parts)}: gated by an earlier run; left as it is",
                part=part.number,
                parts=len(parts),
            )
            # Offline and free, and never rewritten. A kept bundle is then
            # reported as its own `bundle.json` says (`write_story`); this is
            # the verdict for one that never reached the disk. This used to
            # be skipped when the record could not be rebuilt, and a version-1
            # part with no bundle was then written as `pass`, with no gates.
            part.gates = self._gates(bible, outline, part, state.chapters)
            return

        # Every part, one or several. Reported only for several, a clean
        # single-part run never said its gates had run at all — a supervisor
        # finished it with the pass still "to come".
        self.on_progress(
            "gates",
            (
                f"part {part.number}/{len(parts)}: {len(part.chapters)} chapters"
                if self.plan.parts > 1
                else f"{len(part.chapters)} chapters"
            ),
            part=part.number,
            parts=len(parts),
        )
        self._gate_and_repair(
            bible, outline, part, parts, state, run_audit=run_audit, context=context
        )

    def _gate_and_repair(
        self,
        bible: StoryBible,
        outline: Outline,
        part: Part,
        parts: list[Part],
        state: StoryState,
        *,
        run_audit: bool,
        context: dict[str, tuple[str, int]],
    ) -> None:
        """Run the gates, rewrite the worst offenders, repeat within budget.

        A rewrite gets what any chapter gets: `_compose_chapter`, from the
        record as it stood before the chapter, with the tail of the one
        before it, the threads its arc still owes, an audit and an
        extraction. Its contribution then replaces the old draft's and the
        record is refolded (`_rebuild`), so the ledger, the closure citations
        and the tier series describe the prose that ships. A measured run did
        none of that: four rewrites went in unaudited, eight of sixteen closed
        threads cited scenes that no longer answered them, and the ch_06
        rewrite was prompted with the record through ch_10.

        The chapters after a rewrite were written against the draft it
        replaces, so a rewrite that no longer fits them — a new contradiction,
        a later chapter's extraction now refused, a structural gate made
        worse — is discarded and the previous draft kept (`_rejection`).

        Every rewrite is checkpointed as it lands, budget included, so a
        crash loses nothing paid for and a resume cannot spend it twice. The
        rounds stop at the `--max-cost` ceiling rather than raising, and a
        rewrite that fails is a warning: the prose is already bought, and
        either one used to abort the run with no bundle written.
        """
        by_id = {p.chapter_id: p for p in part.plans}
        report = self._gates(bible, outline, part, state.chapters)
        # Before any rewrite: a cast over its caps is fixed by a demotion,
        # free, and no prose rewrite could fix it — left failing, its finding
        # would only be read out to every rewrite of the rounds.
        if self._discipline_cast(bible, state, report):
            report = self._gates(bible, outline, part, state.chapters)
        allowance = self._gate_allowance(part, parts, state)
        halted = False

        for round_number in range(1, self.budget.max_gate_rounds + 1):
            if halted or not self.repairs or not report.soft_failures:
                break
            targets = [t for t in report.chapters_to_regenerate() if t in by_id]
            if not targets:
                break
            self.on_progress(
                "gates",
                f"round {round_number}: rewriting {', '.join(targets)}",
                part=part.number,
                parts=len(parts),
                round=round_number,
                rounds=self.budget.max_gate_rounds,
                chapters=list(targets),
            )

            rewrote = False
            for chapter_id in targets:
                # An earlier rewrite this round may already have fixed it.
                if chapter_id not in report.chapters_to_regenerate():
                    continue
                why = f"gate: {chapter_id}"
                if self.costs.exceeded:
                    self.budget.skip(why, CEILING_REASON)
                    self._warn(
                        state,
                        f"part {part.number}: the --max-cost ceiling was reached "
                        "in the gate rounds; the remaining rewrites were skipped",
                    )
                    halted = True
                    break
                if allowance < self.budget.limit and self.budget.used >= allowance:
                    self.budget.skip(
                        why,
                        f"part {part.number}'s share of the regeneration budget "
                        f"({allowance}) is spent; the rest is kept for the parts "
                        "after it",
                    )
                    continue
                record = self._record_before(bible, outline, state, chapter_id)
                current = self._rebuild(bible, outline, state, parts)
                if record is None or current is None:
                    self.budget.skip(
                        why,
                        "written before this build kept each chapter's update, "
                        "so a rewrite could not be spliced into the record",
                    )
                    continue
                if not self.budget.spend(why):
                    continue
                try:
                    accepted = self._rewrite_for_gates(
                        bible,
                        outline,
                        part,
                        parts,
                        state,
                        by_id[chapter_id],
                        report,
                        record,
                        current,
                        run_audit=run_audit,
                        context=context,
                    )
                except (MnpError, ValidationError) as exc:
                    accepted = None
                    self._warn(
                        state,
                        f"{chapter_id}: gate rewrite failed ({type(exc).__name__}: "
                        f"{_describe(exc)}); the previous draft stands",
                    )
                    # Its retries are spent inside the call; the next rewrite
                    # would only meet the same provider.
                    halted = isinstance(exc, ProviderError)
                finally:
                    self._checkpoint(state)
                if accepted is not None:
                    report, rewrote = accepted, True
                if halted:
                    break

            if not rewrote:
                break
            report = self._gates(bible, outline, part, state.chapters)

        part.gates = report
        # A part whose rounds the ceiling or the provider cut short is not
        # finished. Recorded, it counted as delivered: the next part's first
        # chapter then hit the same ceiling (exit 9, no bundle), and the
        # resume after a raise shipped it with the skipped rewrites never
        # bought. Unrecorded, that resume runs its rounds again. Nor is one
        # holding an arc whose reconciliation the ceiling or a failure
        # stopped (PRD 6.9): recorded, it would be delivered, and a
        # delivered part's arcs are never reconciled. Nor is one that fails
        # under `--gate-failure fail`, which bought none of its repairs and
        # stops the run there (`_run`): recorded, it would be delivered, and
        # a resume under `regenerate` could never repair it; unrecorded, a
        # resume gates it again under its own policy — and under `fail`
        # stops at it again, for nothing.
        verdict = report.verdict_under(self.gate_policy)
        if (
            not halted
            and not set(part.arc_ids) & self._reconcile_pending
            and not (self.gate_policy == "fail" and verdict == "fail")
        ):
            state.parts_gated[part.number] = verdict
        self._checkpoint(state)

    def _discipline_cast(
        self, bible: StoryBible, state: StoryState, report: GateReport
    ) -> bool:
        """Demote the least-seen of a tier over its cap, then promote the
        most-seen into a tier with room. PRD 6.8 gate 10, 8.2.

        Deterministically, from the story's scene appearances so far
        (`characters_in_scene`, every written chapter, every part). When the
        cast-discipline gate failed, each tier over its cap keeps its most
        seen and the rest move down one tier (`gates.plan_demotions`). Then,
        whether it failed or not, a character seen in the share of the
        scenes a tier above calls for moves up into it while that tier has
        room, or in place of a member seen less than half as often
        (`gates.plan_promotions`) — never past a cap. The protagonist never
        moves. The new tier goes on the blueprint, which `script.json`'s cast
        is built from and the checkpoint saves, so every part written after
        carries it, and a part an earlier invocation delivered keeps the tier
        it was drawn with (`_edited_outside` reads that as no edit); each
        move is a warning and a `quality_report.json` entry. Under
        every policy, `warn` included: it rewrites no prose and costs nothing.

        The tier is a contract field production reads: a principal gets a
        full reference-sheet set, a recurring character a bust, a minor one
        none (PRD 8.2). So the warning says what production will do instead.
        Returns whether anything moved, for the caller to re-run the gates.
        """
        failed = any(r.name == "cast_discipline" for r in report.soft_failures)
        scenes = Counter(
            cid for c in state.chapters for s in c.scenes for cid in s.characters_in_scene
        )
        by_id = {c.character_id: c for c in bible.characters}
        names = {c.character_id: c.name for c in bible.characters}
        moved = False
        if failed:
            for demotion in plan_demotions(bible.characters, scenes, self.gate_config):
                by_id[demotion.character_id].tier = demotion.to_tier
                state.cast_demotions.append(demotion)
                self._warn(state, describe_demotion(demotion))
                moved = True
        total = sum(len(c.scenes) for c in state.chapters)
        promotions, displaced = plan_promotions(
            bible.characters, scenes, total, self.gate_config
        )
        for promotion in promotions:
            by_id[promotion.character_id].tier = promotion.to_tier
            state.cast_promotions.append(promotion)
            self._warn(state, describe_promotion(promotion, names=names))
            moved = True
        for demotion in displaced:
            by_id[demotion.character_id].tier = demotion.to_tier
            state.cast_demotions.append(demotion)
            self._warn(state, describe_demotion(demotion, names=names))
            moved = True
        if moved:
            self._checkpoint(state)
        return moved

    def _rewrite_for_gates(
        self,
        bible: StoryBible,
        outline: Outline,
        part: Part,
        parts: list[Part],
        state: StoryState,
        plan: ChapterPlan,
        report: GateReport,
        record: Ledger,
        current: _Replay,
        *,
        run_audit: bool,
        context: dict[str, tuple[str, int]],
    ) -> GateReport | None:
        """Write one chapter again and splice it in, if it still fits the story.

        `record` is the ledger as it stood before the chapter and `current`
        the story's records as they stand. Returns the part's report with the
        rewrite in place, or None when it was discarded.
        """
        chapter_id = plan.chapter_id
        index = next(i for i, c in enumerate(state.chapters) if c.chapter_id == chapter_id)
        after = state.chapters[index + 1] if index + 1 < len(state.chapters) else None
        slot = _scene_slot(state.chapters[index], after)
        arc = next((a for a in outline.arcs if a.arc_id == plan.arc_id), outline.arcs[0])
        composed = self._compose_chapter(
            bible,
            outline,
            arc,
            plan,
            record,
            first_scene=int(slot[0][:4]),
            # Story-wide, so a part's opening chapter hears how the last one
            # ended. Part-local, the ch_06 rewrite opening part two was not.
            tail=chapter_tail(state.chapters[index - 1]) if index else "",
            run_audit=run_audit,
            context=context,
            # Tell the rewrite what the gate objected to. Without this it
            # regenerates from the same plan and reproduces the same defect,
            # which is three paid calls for no change.
            standing_fixes=[
                *report.instructions_for(chapter_id),
                *_keep_instructions(state.chapter_updates.get(chapter_id)),
            ],
            banned=[*self.gate_config.banned_phrases, *report.banned_additions()],
            slot=slot,
        )

        chapters = list(state.chapters)
        chapters[index] = composed.result.chapter
        updates = {**state.chapter_updates, chapter_id: composed.update}
        replay = self._rebuild(bible, outline, state, parts, chapters=chapters, updates=updates)
        assert replay is not None, "every chapter had an update a moment ago"
        candidate = replace(
            part,
            chapters=_chapters_of(part, chapters),
            ledger=replay.parts.get(part.number, part.ledger),
        )
        after_report = self._gates(bible, outline, candidate, chapters)
        reason = _rejection(
            chapter_id,
            audit_before=state.audits.get(chapter_id),
            audit_after=composed.report,
            problems_before=current.problems,
            problems_after=replay.problems,
            report_before=report,
            report_after=after_report,
            story_before=current.story,
            story_after=replay.story,
            later_chapters=bool(self._written_against(state, index)),
        )
        if reason:
            self._warn(
                state,
                f"{chapter_id}: gate rewrite discarded, {reason}; the previous draft stands",
            )
            return None

        self._commit_rewrite(state, parts, chapter_id, composed, chapters, updates, replay)
        part.chapters = candidate.chapters
        return after_report

    @staticmethod
    def _commit_rewrite(
        state: StoryState,
        parts: list[Part],
        chapter_id: str,
        composed: _Composed,
        chapters: list[Chapter],
        updates: dict[str, LedgerUpdate],
        replay: _Replay,
    ) -> None:
        """Put a kept rewrite in its draft's place: the prose, its update, its
        audit and warnings, and every record rebuilt around it. Shared by the
        gate rounds and the reconciliation, so a rewrite lands the same way
        whichever sent for it."""
        state.chapters = chapters
        state.chapter_updates = updates
        if composed.report is not None:
            state.audits[chapter_id] = composed.report
        else:
            state.audits.pop(chapter_id, None)
        # The replaced draft's warnings described prose that no longer exists.
        state.chapter_warnings = [
            w for w in state.chapter_warnings if _warning_chapter(w) != chapter_id
        ] + composed.warnings
        state.ledger = replay.story
        state.arc_ledgers.update(replay.arcs)
        for other in parts:
            if other.number in replay.parts:
                other.ledger = replay.parts[other.number]

    # -- regen-chapter (PRD 11.2) ----------------------------------------------

    def parts_of(self, state: StoryState) -> list[Part]:
        """The story's parts as `run` cuts them, each with its plans and the
        chapters the checkpoint holds. Reads `state`; never changes it."""
        assert state.outline is not None
        buckets = state.outline.assign_parts(self.plan.parts)
        parts = [
            Part(number=i, arcs=arcs, gate_policy=self.gate_policy)
            for i, arcs in enumerate(buckets, start=1)
        ]
        self._restore_part_plans(parts, state.plans)
        for part in parts:
            part.chapters = _chapters_of(part, state.chapters)
        self.scene_ceiling = scene_ceiling(
            self.plan, [sum(a.chapter_count for a in arcs) for arcs in buckets]
        )
        return parts

    def edited_chapters(
        self, state: StoryState, parts: list[Part], part: Part, script: Path
    ) -> list[str]:
        """The chapters of `part` its bundle's `script` holds otherwise than
        this checkpoint would write them — a hand edit, the Edit screen's
        included — or holds not at all, and any it holds that are not the
        part's. Compared as a bundle carries them (`_shipped`). Raises
        `OSError` or `ValueError` when the script cannot be read."""
        assert state.bible is not None and state.outline is not None
        on_disk = Script.model_validate_json(Path(script).read_text(encoding="utf-8"))
        shipped = self._shipped(state.bible, state.outline, state, parts)
        return _edited_chapters(on_disk, shipped, [p.chapter_id for p in part.plans])

    def part_script(self, state: StoryState, parts: list[Part], part: Part) -> Script:
        """`part`'s script as writing it from this checkpoint would make it:
        its chapters, and its cast and looks from the part's own record, as
        `write_bundle` builds them. A checkpoint from before each chapter's
        update was kept gives the looks it holds (`state.ledger`)."""
        assert state.bible is not None and state.outline is not None
        replay = self._rebuild(state.bible, state.outline, state, parts)
        record = self._part_record(state, replay, part)
        return _draft_script(state.bible, self.plan, _chapters_of(part, state.chapters), record)

    def edited_fields(
        self, state: StoryState, parts: list[Part], part: Part, script: Path | Script
    ) -> list[str]:
        """What `part`'s bundle holds outside its chapters otherwise than this
        checkpoint would write it — the title, the style block, a character
        or one of its looks, edited by hand (PRD 4.5, 8.3) —
        which writing the part again from the checkpoint would revert. Named
        as fields (`title`, `characters: <id> (appearance)`). `plan` is not
        compared: `validate` and the Edit screen re-derive it, and a cut
        changes it. Raises `OSError` or `ValueError` for a script that does
        not read."""
        on_disk = (
            script
            if isinstance(script, Script)
            else Script.model_validate_json(Path(script).read_text(encoding="utf-8"))
        )
        return _edited_outside(
            on_disk,
            self.part_script(state, parts, part),
            demotions=[*state.cast_demotions, *state.cast_promotions],
        )

    def rekeyed_images(
        self, state: StoryState, parts: list[Part], part: Part, script: Path, chapter_id: str
    ) -> list[str]:
        """The scenes outside `chapter_id` whose image hash writing `part`
        again from the checkpoint would change, though no hand edit is
        reverted. Empty for a bundle written since looks were computed; for
        one written before (`character_variants` empty everywhere), every
        scene with a cast member, which gains its look explicitly as PRD 8.3
        asks — nothing it draws changes, but production redraws it once."""
        on_disk = Script.model_validate_json(Path(script).read_text(encoding="utf-8"))
        built = self.part_script(state, parts, part)
        now = {s.scene_id: image_hash(s) for c in built.chapters for s in c.scenes}
        return [
            s.scene_id
            for c in on_disk.chapters
            if c.chapter_id != chapter_id
            for s in c.scenes
            if s.scene_id in now and now[s.scene_id] != image_hash(s)
        ]

    def chosen_looks(self, state: StoryState, parts: list[Part], part: Part) -> list[str]:
        """The characters whose looks `part` carries only some of, chosen over
        all of its chapters (`appearance.select_looks`, rule `span` or
        `selected`), as writing it from this checkpoint would choose them.

        A regeneration changes where its chapter's looks begin and how many
        of its scenes each character is in, so for these the part may carry
        other looks once it is kept, and its other chapters draw them — which
        no count made before the call can say. `regen-chapter`'s pre-flight
        names them (`looks_selected`); the run counts what moved."""
        assert state.bible is not None and state.outline is not None
        replay = self._rebuild(state.bible, state.outline, state, parts)
        record = self._part_record(state, replay, part)
        chosen = select_looks(_chapters_of(part, state.chapters), state.bible, record)
        return [
            cid for cid, looks in chosen.items() if looks.rule in (CARRY_SPAN, CARRY_SELECTED)
        ]

    def compaction_due(self, state: StoryState, chapter_id: str) -> bool:
        """Whether writing `chapter_id` again compacts its record first (PRD
        6.6): the record before it overflows its prompt budget and no digest
        the checkpoint holds covers it. Free; what `regen-chapter` prices."""
        assert state.bible is not None and state.outline is not None
        record = self._record_before(state.bible, state.outline, state, chapter_id)
        if record is None:
            return False
        return plan_compaction(record, state.digests, budget=self.ledger_budget) is not None

    def regenerate(
        self,
        state: StoryState,
        chapter_id: str,
        *,
        notes: str = "",
        run_audit: bool = True,
        keep_parts: Collection[int] | None = None,
    ) -> Regenerated:
        """Write one chapter again, because the operator asked. PRD 11.2.

        **A gate rewrite the operator asked for**, down the same path
        (`_compose_chapter`): from the record as it stood before the chapter
        in story order — across parts, and the earlier arcs first in parallel
        (`_record_before`) — with the closing scenes of the chapter before
        it, the threads its arc still owes, what the replaced draft put on
        the record that later chapters were written against
        (`_keep_instructions`: facts, deaths, closures, looks), the part's
        gate findings for it, and the operator's `notes` ahead of all of
        them. Audited and extracted like any chapter; its scene ids come from
        `_scene_slot`, its own first.

        Discarded, and the draft kept, exactly when a gate rewrite would be
        (`_rejection`): the chapters after it were written against the
        draft, and no flag overrides that — and when its record would write
        another part otherwise (`_moves_other_parts`), since every other part
        is left as it is: `keep_parts` names those with a bundle (every other
        written part when None). Kept, it is spliced in as a gate
        rewrite is (`_commit_rewrite`: prose, update, audit, warnings, every
        record refolded) and its part re-gated. `state` changes in memory
        only; the caller saves it, with the spend, and writes the bundle.

        It spends from `self.budget` — the regeneration's own allowance for
        the audit rewrite and crossing repair any chapter may need — and
        never touches the story's regeneration count: nothing here writes
        `regenerations_used`, and the caller saves without `_checkpoint`.
        """
        if state.bible is None or state.outline is None:
            raise ConfigError("the checkpoint holds no blueprint or arc outline: no chapter")
        self._state = state
        self.digests = state.digests
        # The checkpoint on disk is the one being continued, so a compaction
        # made for this chapter reaches it at once (`_save_digests`).
        self._saved = self.state_path is not None and self.state_path.is_file()
        bible, outline = state.bible, state.outline
        parts = self.parts_of(state)
        index = next(
            (i for i, c in enumerate(state.chapters) if c.chapter_id == chapter_id), None
        )
        if index is None:
            raise ConfigError(f"{chapter_id} is not a chapter the checkpoint holds")
        record = self._record_before(bible, outline, state, chapter_id)
        current = self._rebuild(bible, outline, state, parts)
        if record is None or current is None:
            raise ConfigError(
                "the checkpoint was written before each chapter's record update was "
                "kept, so a new chapter could not be spliced into the record"
            )
        for other in parts:
            if other.number in current.parts:
                other.ledger = current.parts[other.number]
        part = next(p for p in parts if chapter_id in {pl.chapter_id for pl in p.plans})
        plan = next(p for p in part.plans if p.chapter_id == chapter_id)
        old = state.chapters[index]
        after = state.chapters[index + 1] if index + 1 < len(state.chapters) else None
        slot = _scene_slot(old, after)
        arc = next((a for a in outline.arcs if a.arc_id == plan.arc_id), outline.arcs[0])
        report = self._gates(bible, outline, part, state.chapters)
        position = {p.chapter_id: i for i, p in enumerate(state.plans, start=1)}

        self.costs.checkpoint(where=f"the start of {chapter_id}")
        self.on_progress(
            "chapter",
            f"{chapter_id} ({position[chapter_id]}/{len(state.plans)}): {plan.title} "
            "— written again",
            chapter_id=chapter_id,
            index=position[chapter_id],
            total=len(state.plans),
            part=part.number,
            parts=len(parts),
            done=0,
            in_scope=1,
        )
        composed = self._compose_chapter(
            bible,
            outline,
            arc,
            plan,
            record,
            first_scene=int(slot[0][:4]),
            tail=chapter_tail(state.chapters[index - 1]) if index else "",
            run_audit=run_audit,
            context=_plan_context(state.plans, outline),
            standing_fixes=[
                *report.instructions_for(chapter_id),
                *_keep_instructions(state.chapter_updates.get(chapter_id)),
            ],
            banned=[*self.gate_config.banned_phrases, *report.banned_additions()],
            slot=slot,
            regen=True,
            notes=notes,
        )

        chapters = list(state.chapters)
        chapters[index] = composed.result.chapter
        updates = {**state.chapter_updates, chapter_id: composed.update}
        replay = self._rebuild(bible, outline, state, parts, chapters=chapters, updates=updates)
        assert replay is not None, "every chapter had an update a moment ago"
        candidate = replace(
            part,
            chapters=_chapters_of(part, chapters),
            ledger=replay.parts.get(part.number, part.ledger),
        )
        self.on_progress(
            "gates",
            (
                f"part {part.number}/{len(parts)}: {len(candidate.chapters)} chapters"
                if len(parts) > 1
                else f"{len(candidate.chapters)} chapters"
            ),
            part=part.number,
            parts=len(parts),
        )
        after_report = self._gates(bible, outline, candidate, chapters)
        reason = _rejection(
            chapter_id,
            audit_before=state.audits.get(chapter_id),
            audit_after=composed.report,
            problems_before=current.problems,
            problems_after=replay.problems,
            report_before=report,
            report_after=after_report,
            story_before=current.story,
            story_after=replay.story,
            later_chapters=bool(self._written_against(state, index)),
        ) or self._moves_other_parts(
            bible, parts, part, current, replay, state.chapters, keep=keep_parts
        )
        done = Regenerated(
            chapter_id=chapter_id,
            part=part,
            parts=parts,
            old=old,
            new=composed.result.chapter,
            kept=not reason,
            reason=reason,
            report_before=report,
            report_after=after_report,
            warnings=list(composed.warnings),
            closures=[] if reason else _closures_moved(current.story, replay.story),
            skipped=list(self.budget.skipped),
        )
        if reason:
            part.gates = report
            return done
        self._commit_rewrite(state, parts, chapter_id, composed, chapters, updates, replay)
        # Every record is refolded now, so an earlier build's fold notices
        # describe nothing it holds (`_refold_looks` does the same on a resume).
        self._drop_legacy_fold_notices(state)
        part.chapters = candidate.chapters
        part.gates = after_report
        # A part an earlier call gated keeps that standing, at its new
        # verdict; one whose rounds were cut short stays unrecorded, so a
        # resume still runs them. Under `--gate-failure fail` a part that now
        # fails loses it, as the run never records one (`_gate_and_repair`):
        # a resume then gates it under its own policy, and may repair it.
        if part.number in state.parts_gated:
            verdict = after_report.verdict_under(self.gate_policy)
            if self.gate_policy == "fail" and verdict == "fail":
                del state.parts_gated[part.number]
            else:
                state.parts_gated[part.number] = verdict
        return done

    def _moves_other_parts(
        self,
        bible: StoryBible,
        parts: list[Part],
        part: Part,
        before: _Replay,
        after: _Replay,
        chapters: list[Chapter],
        *,
        keep: Collection[int] | None = None,
    ) -> str:
        """Why a replacement would change how another part is written, or ''.

        `regen-chapter` writes only its own part again and leaves every other
        part byte for byte (PRD 11.2). A later part's script is built from its
        record, whose looks run through every earlier part: a look the
        replacement adds, drops or words differently reaches it — its ids,
        and which looks the part carries (`appearance.select_looks`) — a later
        part that never draws the new look, while the checkpoint says it
        does, and from then on reads as hand-edited to everything comparing
        the two. So such a replacement is discarded, as one the later
        chapters no longer fit is.
        """
        for other in parts:
            if other.number == part.number or not other.is_written:
                continue
            if keep is not None and other.number not in keep:
                continue
            mine = _chapters_of(other, chapters)
            was = _draft_script(bible, self.plan, mine, before.parts.get(other.number))
            now = _draft_script(bible, self.plan, mine, after.parts.get(other.number))
            if was.characters == now.characters and was.chapters == now.chapters:
                continue
            old = {c.character_id: c for c in was.characters}
            moved = [
                c.character_id
                for c in now.characters
                if old.get(c.character_id) is None or old[c.character_id] != c
            ]
            return (
                f"it changes the looks part {other.number} is drawn with"
                + (f" ({', '.join(moved)})" if moved else "")
                + ", and regen-chapter leaves every other part as it is"
            )
        return ""

    # -- reconciliation (PRD 6.9) --------------------------------------------

    def _reconcile_arcs(
        self,
        bible: StoryBible,
        outline: Outline,
        state: StoryState,
        parts: list[Part],
        *,
        run_audit: bool,
        context: dict[str, tuple[str, int]],
        only: Collection[str] | None = None,
        withheld: str = "",
    ) -> None:
        """Audit each arc written in parallel against the arcs before it.

        `only` narrows it to those arcs — one part's, under `--gate-failure
        fail`, which reconciles and gates each part before the next is
        written (`_run`) — and keeps what earlier calls recorded as skipped
        or pending. `withheld` says why nothing is bought: the arcs it would
        check are left pending, as a ceiling stop leaves them, so their
        parts are gated but not recorded and a resume reconciles them.

        Arcs written concurrently never saw each other's record, and nothing
        downstream checks one against another: each chapter's audit reads its
        own arc's record, and the gates judge escalation and closure. So once
        every arc is written and merged, each arc after the first has its
        contribution to the record — facts, deaths, closures, character
        changes, looks, who is on the page — audited against the merged
        record of every arc before it (`reconcile.reconcile_arc`), in story
        order, so an arc is checked against its predecessors as any rewrite
        left them.

        A major finding gets its chapter rewritten through `_compose_chapter`,
        with the contradiction appended, from the record as it stood before
        that chapter in story order (`_record_before`: the earlier arcs, then
        its own arc up to it), from the shared regeneration budget, and
        discarded by `_rejection` if it makes things worse. What stays
        unresolved, and the minor findings and warnings, go in the chapter
        warnings; `StoryState.reconciled` records what was checked, so a
        report never implies a check that did not run and a resume does not
        buy one twice.

        The ceiling is checked before every call and stops the audit without
        raising — every chapter is already bought — and the parts holding an
        arc it did not reach are not recorded as gated, so the resume after a
        raise reconciles them (`_gate_and_repair`). Arcs in a part an earlier
        invocation delivered are left as they are. Skipped under `--no-audit`.
        """
        if only is None:
            self._reconcile_skipped = {}
            self._reconcile_pending = set()
        written = _whole_arcs(outline, state)
        delivered = {a for p in parts if p.delivered for a in p.arc_ids}
        todo: list[str] = []
        for arc_id in written[1:]:
            held = state.reconciled.get(arc_id)
            if arc_id in delivered or (only is not None and arc_id not in only):
                continue
            key = self._reconciliation_key(outline, state, arc_id)
            if held is not None and held.key == key:
                continue
            todo.append(arc_id)
        if not todo:
            return
        if not run_audit:
            for arc_id in todo:
                self._reconcile_skipped[arc_id] = "the consistency audit is off (--no-audit)"
            return
        if withheld:
            self._stop_reconciling(state, todo, withheld)
            return

        arcs = {a.arc_id: a for a in outline.arcs}
        for position, arc_id in enumerate(todo, start=1):
            rest = todo[position - 1 :]
            if self.costs.exceeded:
                self._stop_reconciling(state, rest, CEILING_REASON)
                break
            earlier = written[: written.index(arc_id)]
            self.on_progress(
                "reconcile",
                f"{arc_id} ({position}/{len(todo)}): checked against {', '.join(earlier)}",
                arc_id=arc_id,
                index=position,
                total=len(todo),
            )
            replay = self._rebuild(bible, outline, state, parts)
            if replay is None:
                self._reconcile_skipped[arc_id] = (
                    "written before this build kept each chapter's update"
                )
                continue
            record = _merge_ledgers([replay.arcs[a] for a in earlier if a in replay.arcs])
            text, _ = self._record_text(record, arc_id=arc_id)
            chapters = [c for c in state.chapters if c.arc_id == arc_id]
            try:
                report = reconcile_arc(
                    arcs[arc_id],
                    chapters,
                    state.chapter_updates,
                    text,
                    earlier=earlier,
                    bible=bible,
                    provider=self.provider,
                    model=self.models["audit"],
                    costs=self.costs,
                    retry=self.retry,
                    # Each whole look as the earlier arcs left it: a look this
                    # arc records replaces it whole in the merge, and one that
                    # lacks an earlier lasting change undoes it.
                    earlier_looks=current_looks(bible, record),
                )
            except (MnpError, ValidationError) as exc:
                why = f"its audit failed ({type(exc).__name__}: {_describe(exc)})"
                if isinstance(exc, ProviderError):
                    # Its retries are spent; the next arc would meet the same
                    # provider.
                    self._stop_reconciling(state, rest, why)
                    break
                self._reconcile_skipped[arc_id] = why
                self._reconcile_pending.add(arc_id)
                self._warn_once(state, f"{arc_id}{_RECONCILED}{why}; not checked")
                continue

            placed, unplaced = place_findings(report, arc_id, chapters)
            mine = {c.chapter_id for c in chapters}
            # Checked again after a change: the last check's notes described
            # a record that is not the one checked now.
            state.chapter_warnings = [
                w
                for w in state.chapter_warnings
                if not (
                    _RECONCILED in w
                    and (_warning_chapter(w) in mine or _warning_chapter(w) == arc_id)
                )
            ]
            rewritten, unresolved = self._settle_findings(
                bible,
                outline,
                state,
                parts,
                arc_id,
                [f for f in placed if f.severity == "major"],
                run_audit=run_audit,
                context=context,
            )
            for finding in unresolved:
                self._warn(state, f"{finding.chapter_id}:{_RECONCILED}unresolved — {finding}")
            for finding in placed:
                if finding.severity == "minor":
                    self._warn(state, f"{finding.chapter_id}:{_RECONCILED}{finding}")
            for finding in unplaced:
                self._warn(
                    state,
                    f"{arc_id}{_RECONCILED}{finding.severity}, naming no chapter of "
                    f"{arc_id} — {finding}",
                )
            for note in report.continuity_warnings:
                about = _warning_chapter(note)
                self._warn(
                    state,
                    f"{about}:{_RECONCILED}{note.split(':', 1)[1].strip()}"
                    if about in mine and ":" in note
                    else f"{arc_id}{_RECONCILED}{note}",
                )
            state.reconciled[arc_id] = ArcReconciliation(
                key=self._reconciliation_key(outline, state, arc_id),
                against=earlier,
                rewritten=rewritten,
                unresolved=unresolved,
            )
            state.stage = f"reconcile:{arc_id}"
            self._checkpoint(state)

    def _stop_reconciling(self, state: StoryState, arcs: list[str], why: str) -> None:
        """Leave `arcs` unreconciled for `why`, pending the resume."""
        for arc_id in arcs:
            self._reconcile_skipped[arc_id] = why
            self._reconcile_pending.add(arc_id)
        self._warn_once(
            state,
            f"{arcs[0]}{_RECONCILED}{why}; {', '.join(arcs)} not checked against the "
            "arcs before them, and a resume checks them",
        )

    def _warn_once(self, state: StoryState, message: str) -> None:
        """`_warn`, unless the checkpoint already carries it: a resume that
        stops at the same place again says so in the log, not twice in the
        bundle."""
        if message in state.chapter_warnings:
            log.warning("%s", message)
        else:
            self._warn(state, message)

    def _settle_findings(
        self,
        bible: StoryBible,
        outline: Outline,
        state: StoryState,
        parts: list[Part],
        arc_id: str,
        majors: list[PlacedFinding],
        *,
        run_audit: bool,
        context: dict[str, tuple[str, int]],
    ) -> tuple[list[str], list[PlacedFinding]]:
        """Rewrite each chapter a major finding names, within the budget.

        Returns the chapters rewritten and kept, and the findings left
        unresolved. `warn` never regenerates and `fail` aborts rather than
        repairs (PRD 6.8, `repairs`); the ceiling stops the rewrites without
        raising, as it stops the gate rounds.
        """
        by_chapter: dict[str, list[PlacedFinding]] = {}
        for finding in majors:
            by_chapter.setdefault(finding.chapter_id, []).append(finding)
        order = {c.chapter_id: i for i, c in enumerate(state.chapters)}
        rewritten: list[str] = []
        unresolved: list[PlacedFinding] = []
        halted = False
        for chapter_id in sorted(by_chapter, key=lambda c: order.get(c, len(order))):
            findings = by_chapter[chapter_id]
            why = f"reconcile: {chapter_id}"
            if halted or not self.repairs:
                unresolved += findings
                continue
            if self.costs.exceeded:
                self.budget.skip(why, CEILING_REASON)
                unresolved += findings
                continue
            record = self._record_before(bible, outline, state, chapter_id)
            current = self._rebuild(bible, outline, state, parts)
            if record is None or current is None:
                self.budget.skip(
                    why,
                    "written before this build kept each chapter's update, so a "
                    "rewrite could not be spliced into the record",
                )
                unresolved += findings
                continue
            if not self.budget.spend(why):
                unresolved += findings
                continue
            self.on_progress(
                "reconcile",
                f"{arc_id}: rewriting {chapter_id} for {len(findings)} contradiction(s) "
                "with an earlier arc",
                arc_id=arc_id,
                chapter_id=chapter_id,
            )
            try:
                kept = self._rewrite_for_reconciliation(
                    bible,
                    outline,
                    state,
                    parts,
                    chapter_id,
                    findings,
                    record,
                    current,
                    run_audit=run_audit,
                    context=context,
                )
            except (MnpError, ValidationError) as exc:
                kept = False
                self._warn(
                    state,
                    f"{chapter_id}: reconciliation rewrite failed ({type(exc).__name__}: "
                    f"{_describe(exc)}); the previous draft stands",
                )
                halted = isinstance(exc, ProviderError)
            finally:
                self._checkpoint(state)
            if kept:
                rewritten.append(chapter_id)
            else:
                unresolved += findings
        return rewritten, unresolved

    def _rewrite_for_reconciliation(
        self,
        bible: StoryBible,
        outline: Outline,
        state: StoryState,
        parts: list[Part],
        chapter_id: str,
        findings: list[PlacedFinding],
        record: Ledger,
        current: _Replay,
        *,
        run_audit: bool,
        context: dict[str, tuple[str, int]],
    ) -> bool:
        """Write one chapter again without its cross-arc contradictions, and
        splice it in if it still fits the story (`_rejection`), as a gate
        rewrite is spliced. Returns whether it was kept."""
        plan = next(p for p in state.plans if p.chapter_id == chapter_id)
        index = next(i for i, c in enumerate(state.chapters) if c.chapter_id == chapter_id)
        after = state.chapters[index + 1] if index + 1 < len(state.chapters) else None
        slot = _scene_slot(state.chapters[index], after)
        arc = next((a for a in outline.arcs if a.arc_id == plan.arc_id), outline.arcs[0])
        fixes = [
            f"{f}{f' Fix: {f.suggested_fix}' if f.suggested_fix else ''}" for f in findings
        ]
        # What the draft put on the record, less what the findings dispute:
        # asked to keep the contradicting fact, the rewrite would.
        keeps = _undisputed(_keep_instructions(state.chapter_updates.get(chapter_id)), findings)
        composed = self._compose_chapter(
            bible,
            outline,
            arc,
            plan,
            record,
            first_scene=int(slot[0][:4]),
            tail=chapter_tail(state.chapters[index - 1]) if index else "",
            run_audit=run_audit,
            context=context,
            standing_fixes=[*fixes, *keeps],
            slot=slot,
        )
        chapters = list(state.chapters)
        chapters[index] = composed.result.chapter
        updates = {**state.chapter_updates, chapter_id: composed.update}
        replay = self._rebuild(bible, outline, state, parts, chapters=chapters, updates=updates)
        assert replay is not None, "every chapter had an update a moment ago"
        part = next(p for p in parts if chapter_id in {pl.chapter_id for pl in p.plans})
        before = replace(
            part,
            chapters=_chapters_of(part, state.chapters),
            ledger=current.parts.get(part.number, part.ledger),
        )
        candidate = replace(
            part,
            chapters=_chapters_of(part, chapters),
            ledger=replay.parts.get(part.number, part.ledger),
        )
        prior = state.audits.get(chapter_id)
        # The findings count as the draft's contradictions: its own audit
        # read only its arc's record and found none of them.
        audit_before = AuditReport.model_construct(
            contradictions=[
                *(prior.major if prior is not None else []),
                *(f.as_contradiction() for f in findings),
            ],
            continuity_warnings=[],
        )
        reason = _rejection(
            chapter_id,
            audit_before=audit_before,
            audit_after=composed.report,
            problems_before=current.problems,
            problems_after=replay.problems,
            report_before=self._gates(bible, outline, before, state.chapters),
            report_after=self._gates(bible, outline, candidate, chapters),
            story_before=current.story,
            story_after=replay.story,
            later_chapters=bool(self._written_against(state, index)),
        )
        if reason:
            self._warn(
                state,
                f"{chapter_id}: reconciliation rewrite discarded, {reason}; the "
                "previous draft stands",
            )
            return False
        self._commit_rewrite(state, parts, chapter_id, composed, chapters, updates, replay)
        return True

    @staticmethod
    def _reconciliation_key(outline: Outline, state: StoryState, arc_id: str) -> str:
        """What an arc's reconciliation was reached on: every chapter update
        from the story's first arc through this one, in story order."""
        upto = set(outline.arc_ids[: outline.arc_ids.index(arc_id) + 1])
        return content_hash(
            [
                [
                    c.chapter_id,
                    state.chapter_updates[c.chapter_id].model_dump(mode="json")
                    if c.chapter_id in state.chapter_updates
                    else None,
                ]
                for c in state.chapters
                if c.arc_id in upto
            ]
        )

    def _reconciliation_report(self, outline: Outline, state: StoryState) -> dict:
        """`quality_report.json`'s `reconciliation`: what was checked, and what
        was not, with why — so an empty `unresolved` is never read as a clean
        check that did not run."""
        written = _whole_arcs(outline, state)
        # Checked only while the record it was checked on still stands: a
        # later rewrite — a gate round, a regeneration — of its chapters or
        # an earlier arc's can put on the record exactly what it was checked
        # against, and a check of a record that no longer ships is not one.
        stale = set(stale_reconciliations(outline, state, written))
        checked = [a for a in written if a in state.reconciled and a not in stale]
        never = "not reconciled by the run that wrote it"
        return {
            "arcs": checked,
            "not_reconciled": [
                {
                    "arc_id": a,
                    "reason": self._reconcile_skipped.get(a)
                    or (STALE_REASON if a in stale else never),
                }
                for a in written[1:]
                if a not in checked
            ],
            "rewritten": [c for a in checked for c in state.reconciled[a].rewritten],
            "unresolved": [
                f.model_dump(mode="json")
                for a in checked
                for f in state.reconciled[a].unresolved
            ],
        }

    def _written_against(self, state: StoryState, index: int) -> list[Chapter]:
        """The chapters composed with `state.chapters[index]`'s draft on the record.

        Every later chapter, sequentially. In parallel only the later ones of
        its own arc: an arc written alongside never saw it.
        """
        later = state.chapters[index + 1 :]
        if self.chapter_workers > 1:
            later = [c for c in later if c.arc_id == state.chapters[index].arc_id]
        return later

    def _gate_allowance(self, part: Part, parts: list[Part], state: StoryState) -> int:
        """How far this part's gate rounds may take the budget's spend.

        Its share of the story, cumulatively. Parts are gated as soon as they
        are written, so without a share part one's polish could spend what
        every later chapter's audit rewrites and crossing repairs draw on —
        and a missed crossing is structural, where polish is not.

        Only while a later chapter is still unwritten. In parallel every arc
        is written before any part is gated, so the spend was already the
        later parts' own, and part one's rewrites were refused "for the parts
        after it" with nothing left for those parts to write.
        """
        written = state.completed_chapter_ids
        later = [plan for p in parts if p.number > part.number for plan in p.plans]
        if all(plan.chapter_id in written for plan in later):
            return self.budget.limit
        total = sum(len(p.plans) for p in parts)
        if not total:
            return self.budget.limit
        through = sum(len(p.plans) for p in parts if p.number <= part.number)
        return math.ceil(self.budget.limit * through / total)

    def _record_before(
        self, bible: StoryBible, outline: Outline, state: StoryState, chapter_id: str
    ) -> Ledger | None:
        """The record as it stood before `chapter_id`, rebuilt from the updates.

        In parallel a first draft saw only its own arc's record. A rewrite is
        written once every arc has landed, so it gets the earlier arcs too:
        the continuity the first draft could not have, at no cost.
        """
        index = next(i for i, c in enumerate(state.chapters) if c.chapter_id == chapter_id)
        if self.chapter_workers <= 1:
            folded = self._fold(bible, outline, state.chapters[:index], state.chapter_updates)
            return folded[0] if folded is not None else None

        arc_id = state.chapters[index].arc_id
        pieces: list[Ledger] = []
        for other in outline.arc_ids:
            own = other == arc_id
            pool = state.chapters[:index] if own else state.chapters
            mine = [c for c in pool if c.arc_id == other]
            if mine or own:
                folded = self._fold(bible, outline, mine, state.chapter_updates)
                if folded is None:
                    return None
                pieces.append(folded[0])
            if own:
                break
        return _merge_ledgers(pieces).model_copy(deep=True)

    def _rebuild(
        self,
        bible: StoryBible,
        outline: Outline,
        state: StoryState,
        parts: list[Part],
        *,
        chapters: list[Chapter] | None = None,
        updates: dict[str, LedgerUpdate] | None = None,
    ) -> _Replay | None:
        """Every record the run keeps, refolded from each chapter's update.

        None when a chapter has no update to fold — one from a checkpoint
        older than this build — in which case the records already held stand.
        """
        chapters = state.chapters if chapters is None else chapters
        updates = state.chapter_updates if updates is None else updates
        if any(c.chapter_id not in updates for c in chapters):
            return None
        ladder = bible.power_system.tiers

        if self.chapter_workers > 1:
            arcs: dict[str, Ledger] = {}
            problems: dict[str, list[str]] = {}
            for arc_id in outline.arc_ids:
                mine = [c for c in chapters if c.arc_id == arc_id]
                folded = self._fold(bible, outline, mine, updates) if mine else None
                if folded is not None:
                    arcs[arc_id] = folded[0]
                    problems.update(folded[1])
            written = list(arcs)
            part_ledgers: dict[int, Ledger] = {}
            for part in parts:
                through = [written.index(a) for a in part.arc_ids if a in arcs]
                if through:
                    part_ledgers[part.number] = _merge_ledgers(
                        [arcs[a] for a in written[: max(through) + 1]]
                    )
            story = _merge_ledgers([arcs[a] for a in written])
            return _Replay(story=story, parts=part_ledgers, arcs=arcs, problems=problems)

        ends = {p.plans[-1].chapter_id: p.number for p in parts if p.plans}
        ledger = _seeded(outline)
        problems = {}
        part_ledgers = {}
        for chapter in chapters:
            problems[chapter.chapter_id] = fold_update(
                ledger, updates[chapter.chapter_id], chapter, tier_ladder=ladder, quiet=True
            )
            if chapter.chapter_id in ends:
                part_ledgers[ends[chapter.chapter_id]] = ledger.model_copy(deep=True)
        return _Replay(story=ledger, parts=part_ledgers, arcs={}, problems=problems)

    @staticmethod
    def _fold(
        bible: StoryBible,
        outline: Outline,
        chapters: list[Chapter],
        updates: dict[str, LedgerUpdate],
    ) -> tuple[Ledger, dict[str, list[str]]] | None:
        """Fold `chapters` onto a fresh, seeded record, as their first drafts were."""
        ledger = _seeded(outline)
        problems: dict[str, list[str]] = {}
        for chapter in chapters:
            update = updates.get(chapter.chapter_id)
            if update is None:
                return None
            problems[chapter.chapter_id] = fold_update(
                ledger, update, chapter, tier_ladder=bible.power_system.tiers, quiet=True
            )
        return ledger, problems

    def _gates(
        self,
        bible: StoryBible,
        outline: Outline,
        part: Part,
        story_chapters: list[Chapter],
    ) -> GateReport:
        script = _draft_script(bible, self.plan, part.chapters, part.ledger)
        inputs = build_gate_inputs(
            bible=bible,
            outline=outline,
            ledger=part.ledger,
            plans=part.plans,
            # Only the arcs on this part's page are due. A question the story
            # holds until part three is not part one's failure.
            arcs_in_scope=tuple(dict.fromkeys(p.arc_id for p in part.plans if p.arc_id)),
        )
        for reason in inputs.missing:
            log.warning("structural gate input missing — %s", reason)
        return run_gates(
            script,
            self.gate_config,
            # Every scene the story holds, taken afresh each time. A thread
            # answered in part one stays answered, and part two must not call
            # that citation dangling; but a rewrite that came back shorter
            # gave ids back, and a closure still citing one must fail.
            story_scene_ids=tuple(s.scene_id for c in story_chapters for s in c.scenes),
            **inputs.as_kwargs(),
        )


@dataclass
class _Composed:
    """One chapter written, audited and extracted, and what it added."""

    result: ChapterResult
    report: AuditReport | None
    warnings: list[str]
    update: LedgerUpdate


@dataclass
class _Replay:
    """The run's records, rebuilt from each chapter's update."""

    story: Ledger
    parts: dict[int, Ledger]
    #: Per arc, and only in parallel, where each arc keeps its own.
    arcs: dict[str, Ledger]
    #: The corrections each chapter's fold made, to compare a rewrite against.
    problems: dict[str, list[str]]


@dataclass
class Regenerated:
    """What `StoryRunner.regenerate` did, for its caller to save and report."""

    chapter_id: str
    #: The part holding it, re-gated when the replacement was kept, and every
    #: part of the story (`StoryRunner.parts_of`).
    part: Part
    parts: list[Part]
    #: The chapter as it stood, and the replacement, kept or not.
    old: Chapter
    new: Chapter
    kept: bool
    #: Why the replacement was discarded (`_rejection`), or ''.
    reason: str
    #: The part's gates before, and with the replacement in place.
    report_before: GateReport
    report_after: GateReport
    #: The replacement's own chapter warnings.
    warnings: list[str]
    #: Promised answers whose citing scene moved with a kept replacement:
    #: `thread_id`, `label`, `was` and `now` (a scene id, or None for open).
    closures: list[dict]
    #: Repairs the regeneration's own allowance refused.
    skipped: list[str]


def _whole_arcs(outline: Outline, state: StoryState) -> list[str]:
    """The arcs every planned chapter of which is written, in story order."""
    chapters_of: dict[str, list[str]] = {}
    for plan in state.plans:
        chapters_of.setdefault(plan.arc_id, []).append(plan.chapter_id)
    done = state.completed_chapter_ids
    return [a for a in outline.arc_ids if chapters_of.get(a) and set(chapters_of[a]) <= done]


def stale_reconciliations(
    outline: Outline, state: StoryState, arcs: Sequence[str] | None = None
) -> list[str]:
    """The arcs of `arcs` (every whole arc by default) reconciled on a record
    that has since changed: their stored key (`StoryRunner._reconciliation_key`)
    is no longer the record's. A rewrite after the check — a gate round, a
    regeneration — of the arc's chapters or an earlier arc's makes one. Such
    an arc is not reported as checked, and a resume that would check it
    again is priced for it (`work_left`)."""
    arcs = _whole_arcs(outline, state) if arcs is None else arcs
    return [
        a
        for a in arcs
        if (held := state.reconciled.get(a)) is not None
        and held.key != StoryRunner._reconciliation_key(outline, state, a)
    ]


def _unplanned_arcs(outline: Outline, plans: Sequence[ChapterPlan]) -> list[str]:
    """The arcs no chapter plan belongs to yet, in outline order."""
    planned = {p.arc_id for p in plans}
    return [a.arc_id for a in outline.arcs if a.arc_id not in planned]


def _arcs_in_scope(outline: Outline, parts: int, through_part: int | None) -> list[Arc]:
    """The arcs whose prose a run through `through_part` writes.

    As `StoryRunner._chapters_in_scope` decides it: every arc without the
    flag, else those of parts 1 to `through_part`, cut as `run` cuts them.
    """
    if not through_part:
        return list(outline.arcs)
    try:
        buckets = outline.assign_parts(parts)
    except ValueError:  # the run fails on this too; price the whole story
        return list(outline.arcs)
    return [arc for arcs in buckets[:through_part] for arc in arcs]


@dataclass(frozen=True)
class WorkLeft:
    """What a run still has to buy, pass by pass.

    For a resume, only what its checkpoint does not hold: `generate --dry-run
    --resume` priced the blueprint, the outline, every chapter plan and the
    chapters already written again, so a run that stopped at chapter nine of
    ten was quoted $19.50 for a resume that buys about $1.80.
    """

    blueprint: bool
    originality: bool
    outline: bool
    #: Chapter-plan calls still to make, at each end of the arc range; one
    #: per unplanned arc, exactly, once the outline exists.
    plan_calls: tuple[int, int]
    #: The story's arc count at each end: the range until the outline says.
    arcs: tuple[int, int]
    #: Chapters of prose in scope and not yet written.
    chapters: int
    audit: bool
    #: Compactions due while those chapters are written (PRD 6.6; derived,
    #: `estimate.compactions_between`).
    compactions: int = 0
    #: Reconciliation audits still owed, at each end of the arc range: one
    #: per arc in scope after the first not yet reconciled — or reconciled on
    #: a record a later rewrite changed (`stale`) — in parallel only.
    reconcile: tuple[int, int] = (0, 0)
    #: Of those, the arcs a resume checks again because their check went
    #: stale (`stale_reconciliations`).
    stale: tuple[str, ...] = ()
    #: Parts in scope written in full but not recorded as gated — their
    #: rounds were cut short — which a resume gates again: rewrites up to
    #: what the regeneration budget has left, not counted above (a round
    #: rewrites only a chapter a soft gate fails).
    pending_gates: tuple[int, ...] = ()

    def counts(self, end: int) -> dict[str, int]:
        """Calls per pass; `end` 0 for the low end of the arc range, 1 the high."""
        return {
            "bible": int(self.blueprint),
            "originality": int(self.blueprint and self.originality),
            "outline": int(self.outline),
            "chapter_outline": self.plan_calls[end],
            "chapter": self.chapters,
            "ledger": self.chapters,
            "audit": self.chapters if self.audit else 0,
            "compaction": self.compactions,
            "reconcile": self.reconcile[end],
        }

    @property
    def anything(self) -> bool:
        return any(self.counts(1).values())


def work_left(
    state: StoryState,
    plan: DurationPlan,
    arcs_range: tuple[int, int],
    *,
    through_part: int | None,
    run_audit: bool,
    run_originality: bool,
    chapter_workers: int = 1,
) -> WorkLeft:
    """What a run from `state` buys: the passes it does not hold, and the
    chapters in scope it has not written. A fresh `StoryState` is a new run.

    Compactions are counted for the stretch of the story still to write,
    and reconciliation audits, in parallel, for the arcs in scope after the
    first that are not yet reconciled nor in a part already delivered.
    """
    outline = state.outline
    if outline is None:
        chapters = chapters_in_scope(plan, through_part)
        return WorkLeft(
            blueprint=state.bible is None,
            originality=run_originality,
            outline=True,
            plan_calls=(arcs_range[0], arcs_range[1]),
            arcs=(arcs_range[0], arcs_range[1]),
            chapters=chapters,
            audit=run_audit,
            compactions=compactions_between(0, chapters),
            reconcile=tuple(
                reconcile_calls(
                    arcs_written(plan, end, chapters),
                    chapter_workers=chapter_workers,
                    run_audit=run_audit,
                )
                for end in arcs_range
            ),
        )
    planned: dict[str, list[ChapterPlan]] = {}
    for p in state.plans:
        planned.setdefault(p.arc_id, []).append(p)
    written = state.completed_chapter_ids
    in_scope = _arcs_in_scope(outline, plan.parts, through_part)
    chapters = sum(
        sum(1 for p in planned[arc.arc_id] if p.chapter_id not in written)
        if arc.arc_id in planned
        else arc.chapter_count
        for arc in in_scope
    )
    unplanned = len(_unplanned_arcs(outline, state.plans))
    count = len(outline.arcs)
    try:
        buckets = outline.assign_parts(plan.parts)
    except ValueError:
        buckets = [list(outline.arcs)]
    scope = {arc.arc_id for arc in in_scope}
    pending = tuple(
        number
        for number, arcs in enumerate(buckets, start=1)
        if number not in state.parts_gated
        and arcs
        and all(arc.arc_id in scope for arc in arcs)
        and all(p.chapter_id in written for arc in arcs for p in planned.get(arc.arc_id, []))
        and all(arc.arc_id in planned for arc in arcs)
    )
    owed = 0
    stale: tuple[str, ...] = ()
    if chapter_workers > 1 and run_audit:
        delivered = {
            arc.arc_id
            for number, arcs in enumerate(buckets, start=1)
            if number in state.parts_gated
            for arc in arcs
        }
        # As `_reconcile_arcs` decides it: an arc not yet checked, or checked
        # on a record a rewrite has changed since, unless its part shipped.
        stale = tuple(
            a
            for a in stale_reconciliations(outline, state, [arc.arc_id for arc in in_scope[1:]])
            if a not in delivered
        )
        owed = sum(
            1
            for arc in in_scope[1:]
            if arc.arc_id not in delivered
            and (arc.arc_id not in state.reconciled or arc.arc_id in stale)
        )
    done = len(written)
    return WorkLeft(
        blueprint=state.bible is None,
        originality=run_originality,
        outline=False,
        plan_calls=(unplanned, unplanned),
        arcs=(count, count),
        chapters=chapters,
        audit=run_audit,
        compactions=compactions_between(done, done + chapters),
        reconcile=(owed, owed),
        stale=stale,
        pending_gates=pending,
    )


def _scope_words(through_part: int | None, parts: int) -> str:
    if not through_part or through_part >= parts:
        return "every part" if parts > 1 else "the whole story"
    return "part 1" if through_part == 1 else f"parts 1-{through_part}"


def agreement_gap(
    state: StoryState,
    plan: DurationPlan,
    arcs_range: tuple[int, int],
    *,
    through_part: int | None,
    run_audit: bool,
    run_originality: bool,
) -> str:
    """Why a resume from `state` needs its own confirmation, or '' if not.

    A resume skips the cost confirmation because its spend was agreed when
    its run began (`StoryState.agreed`), which covers only what was agreed.
    It is not covered when it buys chapters outside the agreed parts, turns
    on an audit agreed off, continues an `outline` (agreed: the blueprint
    and the arc outline), or continues a checkpoint written before
    agreements were recorded. A resume that buys nothing is covered.
    """
    kwargs = dict(run_originality=run_originality)
    wanted = work_left(
        state, plan, arcs_range, through_part=through_part, run_audit=run_audit, **kwargs
    )
    if not wanted.anything:
        return ""
    agreed = state.agreed
    if agreed is None:
        return "the checkpoint was written before a run recorded what it was confirmed for"
    if agreed.scope == "outline":
        if wanted.plan_calls[1] or wanted.chapters:
            return (
                "the checkpoint is an outline's, confirmed for the blueprint and "
                "the arc outline only"
            )
        return ""
    covered = work_left(
        state,
        plan,
        arcs_range,
        through_part=agreed.through_part,
        run_audit=agreed.audit,
        **kwargs,
    )
    if wanted.chapters > covered.chapters:
        return (
            f"its run was confirmed for the prose of "
            f"{_scope_words(agreed.through_part, plan.parts)}, and this resume "
            f"writes {_scope_words(through_part, plan.parts)}"
        )
    if wanted.audit and not agreed.audit and wanted.chapters:
        return "its run was confirmed without the consistency audit, and this resume runs it"
    return ""


def _seeded(outline: Outline) -> Ledger:
    """An empty record with the outline's questions open: where every run starts."""
    ledger = Ledger()
    ledger.seed_threads(outline.thread_registry)
    return ledger


def _chapters_of(part: Part, chapters: list[Chapter]) -> list[Chapter]:
    mine = {p.chapter_id for p in part.plans}
    return [c for c in chapters if c.chapter_id in mine]


def _same_chapters(on_disk: Script, shipped: list[dict | None]) -> bool:
    """Whether a bundle's chapters are the ones this run would write there.

    `shipped` is `StoryRunner._shipped`'s, variant maps included, so a hand
    edit that only chose another look for a scene still counts as an edit.
    A bundle whose scenes carry no map at all was written before maps were
    computed: it is compared without them, or every such part would read as
    edited on the first resume after the upgrade — kept as it is, its gate
    rounds never finished.
    """
    theirs = [c.model_dump(mode="json") for c in on_disk.chapters]
    if not any(s.character_variants for c in on_disk.chapters for s in c.scenes):
        theirs = [_without_maps(c) for c in theirs]
        shipped = [_without_maps(c) for c in shipped]
    return theirs == shipped


def _without_maps(chapter: dict | None) -> dict | None:
    if chapter is None:
        return None
    return {
        **chapter,
        "scenes": [{**s, "character_variants": {}} for s in chapter.get("scenes", [])],
    }


def _edited_chapters(
    on_disk: Script, shipped: dict[str, dict], chapter_ids: Sequence[str]
) -> list[str]:
    """Chapter by chapter, what `_same_chapters` asks of a whole part: which
    of `chapter_ids` the bundle holds otherwise than `shipped`, or not at
    all, then any it holds that are not among them. Variant maps are left
    out for a bundle whose scenes carry none, as there."""
    theirs = {c.chapter_id: c.model_dump(mode="json") for c in on_disk.chapters}
    bare = not any(s.character_variants for c in on_disk.chapters for s in c.scenes)

    def seen(chapter: dict | None) -> dict | None:
        return _without_maps(chapter) if bare else chapter

    edited = [cid for cid in chapter_ids if seen(theirs.get(cid)) != seen(shipped.get(cid))]
    return edited + [cid for cid in theirs if cid not in chapter_ids]


#: A character's contract fields, as `_edited_outside` compares them.
_CHARACTER_FIELDS = ("name", "tier", "role", "appearance", "identity_cue", "variants")


def _edited_outside(
    on_disk: Script,
    built: Script,
    *,
    demotions: Sequence[CastDemotion | CastPromotion] = (),
) -> list[str]:
    """What a bundle's script holds outside its chapters otherwise than
    `built`, the script the checkpoint would write: `title`, `style`, and
    each character by field. `plan` is left out: re-derived by `validate`
    and the Edit screen, and moved by a cut. So is `premise`, the run's own
    words echoed for provenance, which `regen-chapter` carries over from the
    bundle as it carries its id.

    Two differences are not edits. A bundle written before looks existed
    carries no `variants`: its character is read as carrying v1, its own
    appearance from the first chapter, as the contract reads it. And a tier
    a recorded demotion or promotion moved (`demotions`, both kinds): the
    blueprint the checkpoint keeps carries the new tier, and a part
    delivered before it the old.
    """
    changed: list[str] = []
    if on_disk.title != built.title:
        changed.append("title")
    if on_disk.style != built.style:
        changed.append("style")
    theirs = {c.character_id: c for c in on_disk.characters}
    ours = {c.character_id: c for c in built.characters}
    moved: dict[str, set[str]] = {}
    for demotion in demotions:
        moved.setdefault(demotion.character_id, set()).update(
            {demotion.from_tier, demotion.to_tier}
        )
    for cid in [*ours, *(c for c in theirs if c not in ours)]:
        mine, held = ours.get(cid), theirs.get(cid)
        if mine is None or held is None:
            changed.append(f"characters: {cid} ({'added' if mine is None else 'removed'})")
            continue
        if not held.variants:
            held = held.model_copy(
                update={
                    "variants": [
                        Variant(
                            variant_id="v1",
                            from_chapter=FIRST_CHAPTER,
                            appearance=held.appearance,
                        )
                    ]
                }
            )
        fields = [
            name
            for name in _CHARACTER_FIELDS
            if getattr(held, name) != getattr(mine, name)
            and not (
                name == "tier" and {held.tier, mine.tier} <= moved.get(cid, set()) | {mine.tier}
            )
        ]
        if fields:
            changed.append(f"characters: {cid} ({', '.join(fields)})")
    return changed


def _closures_moved(before: Ledger, after: Ledger) -> list[dict]:
    """The promised answers whose citing scene differs between two records:
    what a later part's `continuity.json`, written against `before`, still
    cites. `was` and `now` are scene ids, None where the thread is open."""

    def cited(ledger: Ledger, key: str) -> str | None:
        thread = ledger.threads.get(key)
        if thread is None or thread.status != "closed":
            return None
        return normalise_scene_id(thread.resolved_by_scene_id) or None

    moved = []
    for key in sorted(set(before.threads) | set(after.threads)):
        was, now = cited(before, key), cited(after, key)
        if was != now:
            thread = after.threads.get(key) or before.threads[key]
            moved.append(
                {
                    "thread_id": thread.thread_id or key,
                    "label": thread.label,
                    "was": was,
                    "now": now,
                }
            )
    return moved


def _warning_chapter(warning: str) -> str:
    """The chapter a warning is about. Chapter warnings lead with its id."""
    return warning.split(":", 1)[0].split(" ", 1)[0]


def _describe(exc: Exception) -> str:
    """One line for a warning. A pydantic error's first line names only the
    model ("1 validation error for Plan"), so its field and rule are used."""
    if isinstance(exc, ValidationError):
        return "; ".join(summarise_errors(exc, limit=2))
    return (str(exc).strip().splitlines() or [""])[0][:200]


def _keep_instructions(update: LedgerUpdate | None) -> list[str]:
    """What the draft being replaced put on the record, for its rewrite to keep.

    The chapters after it were written against that draft. A measured ch_06
    rewrite dropped the struck-through names and the clerk's knife its first
    draft had established, and ch_07 and ch_08 still lean on both.
    """
    if update is None:
        return []
    keep = [f"keep: {fact}" for fact in update.established_facts]
    keep += [f"keep: {name} dies in this chapter" for name in update.deaths]
    keep += [
        f"keep: this chapter answers {t.question or t.label}; answer it on the "
        "page again, as plainly"
        for t in update.threads
        if t.status == "closed"
    ]
    # Looks too (PRD 8.3): the chapters after it were written, and will be
    # drawn, with the change in place.
    keep += [
        f"keep: {c.name}'s look changes for good in this chapter "
        f"({c.appearance_delta or 'as before'}); show it happen on the page again"
        for c in update.appearance_changes
    ]
    return keep


#: What marks a warning the reconciliation audit wrote (PRD 6.9), so the
#: next check of the same arc replaces rather than repeats it.
_RECONCILED = " reconciliation with the earlier arcs: "


def _undisputed(keeps: list[str], findings: Sequence[PlacedFinding]) -> list[str]:
    """`keeps` less the ones a reconciliation finding disputes.

    A rewrite told to keep a fact, a death or a closure its draft put on the
    record would keep the very contradiction it was sent to remove. A keep
    sharing a five-word run with a finding's claim or fix goes, as a fact
    restating an unresolved contradiction is dropped from the record
    (`ledger.reconcile_update`), and so does a death of anyone a finding
    names.
    """
    said = " ".join(f"{f.claim} {f.suggested_fix}" for f in findings)
    grams = _ngrams(said)
    folded = said.casefold()
    kept: list[str] = []
    for keep in keeps:
        body = keep.removeprefix("keep: ")
        if _ngrams(body) & grams:
            continue
        death = re.match(r"(.+) dies in this chapter$", body)
        if death and death.group(1).casefold() in folded:
            continue
        kept.append(keep)
    return kept


def _rejection(
    chapter_id: str,
    *,
    audit_before: AuditReport | None,
    audit_after: AuditReport | None,
    problems_before: dict[str, list[str]],
    problems_after: dict[str, list[str]],
    report_before: GateReport,
    report_after: GateReport,
    story_before: Ledger,
    story_after: Ledger,
    later_chapters: bool = False,
) -> str:
    """Why a gate rewrite must not replace its chapter, or '' when it may.

    A rewrite is bought to fix a soft gate. It may not buy a contradiction
    the draft did not have, a record the chapters after it no longer fit, or
    a structural failure — each is worse than the blemish it was sent for.

    Nor may it take back a death or an answer the draft put on the record,
    judged on the whole story's record. The chapters after it were written
    with the character dead and need not say so again, and an answer due in
    a later part is on no gate of this one's, so a rewrite that dropped
    either was accepted and the record then contradicted the prose.

    Nor a change of look (PRD 8.3), when `later_chapters` were written with
    it on the record: their prose was told the character looks that way and
    their scenes would be drawn so, and a rewrite without the change would
    put the old look back from here on. Nor, then, one that adds or drops a
    look before a later chapter's: looks take their ids from their place, so
    every later look of that character would move to another id — in a
    later part, which nothing rewrites, the bundle then disagrees with the
    checkpoint — and the later look, extracted without the new change, would
    drop it from there on. A rewrite of the last chapter written may drop or
    add one: nothing was composed against it yet. The record keeps every
    change, never folded (`Ledger._add_look`), so this holds however many
    looks a character has had: past the contract's four, where a fold once
    hid the shift, an added or dropped look still moves every later id.
    """
    had = len(audit_before.major) if audit_before is not None else 0
    if audit_after is not None and len(audit_after.major) > had:
        return f"it leaves {len(audit_after.major)} unresolved contradiction(s)"
    for later, problems in problems_after.items():
        if later == chapter_id:
            continue
        # A capacity notice is not a correction, and its text moves with any
        # earlier chapter's facts (`ledger.is_capacity_notice`).
        new = [
            p
            for p in problems
            if p not in problems_before.get(later, []) and not is_capacity_notice(p)
        ]
        if new:
            return f"{later}, written against the previous draft, no longer fits ({new[0]})"
    was = {r.name: r for r in report_before.results if r.severity is Severity.STRUCTURAL}
    for result in report_after.results:
        if result.severity is not Severity.STRUCTURAL or result.passed:
            continue
        prior = was.get(result.name)
        if prior is None or prior.passed or len(result.findings) > len(prior.findings):
            first = result.findings[0] if result.findings else "failed"
            return f"it makes the {result.name} gate worse ({first})"
    for name in story_before.deaths:
        if name not in story_after.deaths:
            return f"it takes back {name}'s death, which later chapters were written with"
    for key, thread in story_before.threads.items():
        now = story_after.threads.get(key)
        if thread.status == "closed" and (now is None or now.status != "closed"):
            return f"it reopens {thread.label or key!r}, which the draft answered"
    if later_chapters:
        for name, looks in story_before.appearances.items():
            taken = [look for look in looks if look.from_chapter == chapter_id]
            kept = [
                look
                for look in story_after.appearances.get(name, [])
                if look.from_chapter == chapter_id
            ]
            if taken and not kept:
                return (
                    f"it takes back {name}'s change of look "
                    f"({taken[0].appearance_delta or taken[0].variant_id}), which later "
                    "chapters were written with"
                )
        here = _chapter_number(chapter_id)

        def later_looks(looks: Sequence) -> list[tuple[str, str, str]]:
            return [
                (look.variant_id, look.from_chapter, look.scene_id)
                for look in looks
                if _chapter_number(look.from_chapter) > here
            ]

        for name in [*story_before.appearances, *story_after.appearances]:
            was = later_looks(story_before.appearances.get(name, []))
            now = later_looks(story_after.appearances.get(name, []))
            if was != now:
                return (
                    f"it moves {name}'s later looks ({_looks_words(was)} would become "
                    f"{_looks_words(now)}), which later chapters were written and drawn with"
                )
    return ""


def _chapter_number(chapter_id: str) -> int:
    """Story order for `ch_NN`, numerically, as looks are ordered."""
    digits = re.sub(r"\D", "", chapter_id)
    return int(digits) if digits else 0


def _looks_words(looks: Sequence[tuple[str, str, str]]) -> str:
    return ", ".join(f"{vid} from {chapter}" for vid, chapter, _ in looks) or "none"


def _scene_slot(chapter: Chapter, after: Chapter | None) -> list[str]:
    """Every scene id a rewrite of `chapter` may take, in the order to take them.

    Its own ids; then any plain numbers between its last and the next
    chapter's first, which no other chapter can hold; then letter suffixes
    on the last of those, PRD 5.3's rule for an insertion. With no chapter
    after it yet, suffixes only: the next part or arc allocates from the
    number after this chapter's last.
    """
    ids = [s.scene_id for s in chapter.scenes]
    if after is not None and after.scenes:
        last, bound = int(ids[-1][:4]), int(after.scenes[0].scene_id[:4])
        ids += [f"{n:04d}" for n in range(last + 1, bound)]
    final = ids[-1]
    first_letter = ord(final[4]) + 1 if len(final) > 4 else ord("a")
    ids += [f"{final[:4]}{chr(c)}" for c in range(first_letter, ord("z") + 1)]
    return ids


def _fit_to_slot(result: ChapterResult, slot: Sequence[str]) -> ChapterResult:
    """Put a rewrite onto ids its chapter already owns. PRD 5.3.

    Assembly numbers a draft from its first id onward, which is right for a
    first draft and wrong for a rewrite: a measured run's chapters came back
    48 to 50 scenes against a target of 48, and a rewrite one scene longer
    than its draft takes the next chapter's first id. Within a part the
    script then refused to build, a traceback after the whole part was paid
    for; across a part boundary two bundles would ship the same scene id.
    """
    chapter = result.chapter
    if len(chapter.scenes) > len(slot):
        raise StoryGenerationError(
            f"{chapter.chapter_id}: the rewrite has {len(chapter.scenes)} scenes, "
            f"more than the {len(slot)} ids it can take without renumbering the "
            "chapter after it"
        )
    ids = list(slot[: len(chapter.scenes)])
    fitted = Chapter.model_validate(
        {
            **chapter.model_dump(),
            "scenes": [
                {**scene.model_dump(), "scene_id": sid}
                for scene, sid in zip(chapter.scenes, ids, strict=True)
            ],
        }
    )
    return replace(result, chapter=fitted, next_scene_number=int(ids[-1][:4]) + 1)


def _merge_ledgers(
    ledgers: list[Ledger], *, look_notices: list[tuple[str, str]] | None = None
) -> Ledger:
    """Fold per-arc records into one, in arc order.

    `look_notices`, when given, collects `(chapter_id, notice)` for each
    change of look the merge leaves out past `MAX_RECORDED_LOOKS`
    (`ledger.merge_looks`), which the sequential path warns of chapter by
    chapter.

    Later arcs win on tier, because that is what the sequential path would
    have produced. Character state is merged as the sequential path merges it
    (`ledger.merge_state`): a later arc's record adds to an earlier one's
    rather than replacing it, since the later arc never saw the injuries the
    earlier one inflicted and its silence about them is not a healing.
    Threads are the other exception: a thread any arc closed is closed, since
    a question answered on the page stays answered no matter which arc
    answered it.

    Looks are laid end to end in arc order, which is story order, and their
    ids derived again from their place (`ledger.merge_looks`): each arc
    numbered its own first change v2. Each look is copied whole, never
    rebased: an arc written in parallel never saw an earlier arc's change of
    look, so its recorded look is the blueprint's plus its own change, and
    from its change on it replaces the earlier arcs' latest — dropping, say,
    a scar arc one gave. The reconciliation audit is shown both whole looks
    (`reconcile_arc`'s `earlier_looks`, PRD 6.9) and flags such a look as
    major; its rewrite extracts the look again against the merged record as
    it stood before the chapter, which carries the scar. Unreconciled — the
    audit off, the ceiling, a failure — the merged look stands as written.
    """
    if not ledgers:
        return Ledger()

    merged = ledgers[0].model_copy(deep=True)
    for other in ledgers[1:]:
        merged.appearances = merge_looks(
            merged.appearances, other.appearances, notices=look_notices
        )
        merged.established_facts.extend(other.established_facts)
        for name, state in other.character_states.items():
            merged.character_states[name], _ = merge_state(
                merged.character_states.get(name), state
            )
        merged.deaths.update(other.deaths)
        merged.timeline.extend(other.timeline)
        merged.chapter_tiers.update(other.chapter_tiers)
        merged.thread_aliases.update(other.thread_aliases)
        for piece in other.used_set_pieces:
            if piece not in merged.used_set_pieces:
                merged.used_set_pieces.append(piece)
        for phrase, count in other.phrase_usage.items():
            merged.phrase_usage[phrase] = merged.phrase_usage.get(phrase, 0) + count
        for key, thread in other.threads.items():
            existing = merged.threads.get(key)
            if existing is None or (existing.status != "closed" and thread.status == "closed"):
                merged.threads[key] = thread
        if other.through_chapter:
            merged.through_chapter = other.through_chapter
        if other.protagonist_tier:
            merged.protagonist_tier = other.protagonist_tier
    return merged


def _plan_context(
    plans: list[ChapterPlan], outline: Outline | None = None
) -> dict[str, tuple[str, int]]:
    """Per chapter: the tier planned just before it, and chapters left in its arc.

    Both come from the whole story's plans in order, never from a ledger.
    The sequential path used the record's tier on resume and the previous
    plan's otherwise, and the parallel path had no record at an arc's start
    at all — three answers to one question, and the prompt changed with them.

    Chapter one's "before" is the opening arc's `tier_start`, which the
    escalation gate measures that arc from. Blank, a one-chapter opening arc
    planned at its end tier was told it "does not cross".
    """
    context: dict[str, tuple[str, int]] = {}
    previous = ""
    if plans and outline is not None:
        opening = next((a for a in outline.arcs if a.arc_id == plans[0].arc_id), None)
        previous = opening.tier_start if opening is not None else ""
    for position, plan in enumerate(plans):
        left = 1
        while position + left < len(plans) and plans[position + left].arc_id == plan.arc_id:
            left += 1
        context[plan.chapter_id] = (previous, left)
        previous = plan.tier_at_chapter
    return context


def _threads_owed(outline: Outline, arc_id: str, ledger: Ledger) -> list[ThreadRegistryEntry]:
    """Registry questions whose deadline is this arc, not yet answered.

    The deadline must *be* this arc, not merely fall at or before it. In
    parallel each arc's record starts fresh and cannot see what an earlier
    arc closed, so "at or before" would tell arc N to answer what arc N-1 is
    answering at the same moment.
    """
    owed = []
    for entry in outline.threads_due_in(arc_id):
        thread = ledger.threads.get(thread_key(entry.thread_id or entry.label))
        if thread is None or thread.status != "closed":
            owed.append(entry)
    return owed


def _missed_crossing(
    planned: str, planned_before: str, before: str, after: str, ladder: list[str]
) -> bool:
    """Whether the plan crosses a rung here and the record did not rise at all.

    `before` is the tier the record held going in, `after` what it holds
    now. Only "did not move" counts as a miss: a partial climb, or a
    crossing the prose made a chapter early, is still the prose's call —
    `_agreed_tier` keeps the prose reading whenever it is plausible, and a
    rewrite should not be bought to overrule it.
    """
    index = {tier: i for i, tier in enumerate(ladder)}
    if planned not in index or planned_before not in index:
        return False
    target, prev = index[planned], index[planned_before]
    if target <= prev:
        return False
    got = index.get(after, -1)
    return got < target and got <= index.get(before, prev)


def _snapshot_part_ledger(parts: list[Part], chapter_id: str, ledger: Ledger) -> None:
    """Freeze the record when the part that ends on this chapter is finished.

    A deep copy, because the ledger keeps mutating through the rest of the
    story and a snapshot has to be the state at the moment it was taken.
    """
    for part in parts:
        if part.plans and part.plans[-1].chapter_id == chapter_id:
            part.ledger = ledger.model_copy(deep=True)
            return


def _draft_script(
    bible: StoryBible,
    plan: DurationPlan,
    chapters: list[Chapter],
    record: Ledger | None = None,
):
    """A contract `Script` good enough for the gates to read, built as the
    bundle is — its looks from `record` — so it is held to the same contract."""
    from mnp_story.bundle import build_script

    return build_script(bible, plan, chapters, bundle_id="draft", record=record)
