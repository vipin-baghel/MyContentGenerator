"""`mnp-story audit` — re-run the consistency audit on a finished bundle.

`validate` re-runs the deterministic gates and costs nothing. This costs
money, because the thing it re-runs is a model call: the adversarial
per-chapter check that reads prose against the continuity record and says
what contradicts what.

The distinction matters when you have hand-edited a chapter. `validate` will
tell you the word counts still add up and no thread is dangling; it cannot
tell you that the line you rewrote contradicts something established four
chapters earlier. Only the audit does that, and running it should not require
regenerating the prose you just fixed by hand.

**It never regenerates.** The runner's audit loop rewrites a chapter when it
finds a contradiction; this one reports and stops. An operator re-checking
their own edit wants to know what is wrong, not to have the edit overwritten.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import BundleError
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.bundle import load_bundle
from mnp_core.models.script import Chapter, Script

from mnp_story.audit import AuditReport, audit_chapter
from mnp_story.gates import GateConfig, _chapter_number
from mnp_story.ledger import Digest, Ledger
from mnp_story.providers.llm.base import LLMProvider
from mnp_story.validate import (
    GateOverrides,
    ValidationResult,
    load_sidecars,
    validate_bundle,
)

log = logging.getLogger(__name__)


@dataclass
class AuditOutcome:
    script: Script
    reports: dict[str, AuditReport] = field(default_factory=dict)
    #: The deterministic gates on the bundle as it stands, re-run and not
    #: re-stamped (`validate_bundle(write=False)`).
    gates: ValidationResult | None = None
    #: Nothing to audit against: no record yet and no world rules.
    skipped: list[str] = field(default_factory=list)
    #: Wanted, and left unaudited because the `--max-cost` ceiling was reached.
    not_audited: list[str] = field(default_factory=list)

    @property
    def stopped_by_ceiling(self) -> bool:
        return bool(self.not_audited)

    @property
    def clean(self) -> bool:
        return all(r.clean for r in self.reports.values())

    @property
    def major_count(self) -> int:
        return sum(len(r.major) for r in self.reports.values())

    @property
    def minor_count(self) -> int:
        """Minor findings: reported, never a verdict or an exit code (PRD 6.7)."""
        return sum(len(r.minor) for r in self.reports.values())

    @property
    def warning_count(self) -> int:
        return sum(len(r.continuity_warnings) for r in self.reports.values())

    def flagged(self) -> list[tuple[str, AuditReport]]:
        """Chapters with a major contradiction, in document order."""
        return [(cid, r) for cid, r in self.reports.items() if not r.clean]


@dataclass
class AuditPlan:
    """What `audit` will do, worked out before any call (`plan_audit`): what
    `audit --dry-run` reports and prices, and what `audit_bundle` then buys."""

    path: Path
    script: Script
    #: The deterministic gates on the bundle as it stands, never stamped.
    gates: ValidationResult
    #: The chapters asked for, in document order.
    wanted: list[str] = field(default_factory=list)
    #: Each chapter to audit, in document order, with the record it is
    #: audited against: the story as it stood before it.
    records: dict[str, str] = field(default_factory=dict)
    #: Wanted, and nothing to audit against: no record yet, no world rules.
    skipped: list[str] = field(default_factory=list)
    world_rules: list[str] = field(default_factory=list)

    @property
    def chapters(self) -> list[str]:
        """The chapters a call will be bought for, in document order."""
        return list(self.records)


def plan_audit(
    path: Path,
    *,
    chapters: list[str] | None = None,
    gate_config: GateConfig | None = None,
    overrides: GateOverrides | None = None,
) -> AuditPlan:
    """Everything `audit_bundle` does before its first call, and nothing it
    pays for: the bundle and its sidecars read and checked, the chapters
    asked for found, the deterministic gates run (under the bundle's
    recorded settings, or `overrides`), and each chapter's record wound back
    to what the story held before it — or the chapter skipped, when there is
    nothing to audit it against. Raises `BundleError` for what `audit` refuses.
    """
    path = Path(path)
    manifest, script = load_bundle(path, require_validated=False)
    sidecars = load_sidecars(path)

    if sidecars.ledger is None:
        raise BundleError(
            f"{path}: continuity.json is missing, so there is no record to "
            "audit against. The audit compares prose to what the story had "
            "established; without it there is nothing to compare."
        )
    if sidecars.bible is None:
        raise BundleError(
            f"{path}: story_bible.json is missing, so the world rules are "
            "unknown. Half of what the audit checks is whether the prose "
            "breaks them."
        )

    wanted = set(chapters or [c.chapter_id for c in script.chapters])
    unknown = wanted - {c.chapter_id for c in script.chapters}
    if unknown:
        raise BundleError(f"{path}: no such chapter(s): {sorted(unknown)}")

    plan = AuditPlan(
        path=path,
        script=script,
        # Free, offline and first: the deterministic gates, reported beside
        # the audit and never stamped — `validate` is the one command that
        # re-stamps.
        gates=validate_bundle(path, write=False, gate_config=gate_config, overrides=overrides),
        wanted=[c.chapter_id for c in script.chapters if c.chapter_id in wanted],
        world_rules=list(sidecars.bible.world.rules),
    )
    states = _states_before(path, manifest, sorted(wanted), sidecars.outline, sidecars.bible)
    # The run's merged views of the oldest record (PRD 6.6), shown where they
    # still match exactly what they cover; read, never made — this command
    # buys audits, not compactions.
    digests = _cached_digests(path, manifest)
    for chapter in script.chapters:
        if chapter.chapter_id not in wanted:
            continue
        record = _record_before(
            sidecars.ledger,
            chapter,
            script,
            states=states.get(chapter.chapter_id),
            digests=digests,
        )
        if not record.strip() and not sidecars.bible.world.rules:
            plan.skipped.append(chapter.chapter_id)
            continue
        plan.records[chapter.chapter_id] = record
    return plan


def audit_bundle(
    path: Path,
    *,
    provider: LLMProvider,
    model: str,
    costs: CostTracker | None = None,
    retry: RetryConfig | None = None,
    chapters: list[str] | None = None,
    on_progress: Callable[..., None] | None = None,
    gate_config: GateConfig | None = None,
    overrides: GateOverrides | None = None,
    plan: AuditPlan | None = None,
) -> AuditOutcome:
    """Re-audit each chapter against the record as it stood before it.

    The ordering is the whole trick. A chapter has to be checked against what
    the story had established *before* it, not after — auditing it against a
    record that already contains its own claims means nothing ever
    contradicts. The runner gets this for free by auditing as it goes; here
    the record has to be rebuilt chapter by chapter from the stored ledger
    (`plan_audit`, which `plan` is when the caller already made one).

    `costs.max_usd` is honoured between chapters. It was accepted and never
    checked, so `--max-cost` bought every chapter regardless. A chapter the
    ceiling stops is recorded in `not_audited` rather than raised: the
    reports already bought are the whole point of the command, and an
    exception would have discarded them.

    The deterministic gates run too, before any call (PRD 11.2: "the
    consistency audit and quality gates"), under the bundle's recorded
    settings or `overrides`. They are reported in `AuditOutcome.gates` and
    written nowhere: `validate` is the only command that re-stamps.
    """
    if plan is None:
        plan = plan_audit(path, chapters=chapters, gate_config=gate_config, overrides=overrides)
    outcome = AuditOutcome(script=plan.script, gates=plan.gates, skipped=list(plan.skipped))
    # "chapter 2 of 3" counts the chapters asked for, not the whole script.
    total = len(plan.wanted)
    for index, chapter_id in enumerate(plan.wanted, start=1):
        if chapter_id not in plan.records:
            continue
        chapter = next(c for c in plan.script.chapters if c.chapter_id == chapter_id)
        if costs is not None and (costs.exceeded or outcome.not_audited):
            outcome.not_audited.append(chapter_id)
            continue
        if on_progress is not None:
            on_progress(
                "audit",
                f"{chapter_id}: {chapter.title}",
                chapter_id=chapter_id,
                index=index,
                total=total,
            )
        outcome.reports[chapter_id] = audit_chapter(
            chapter,
            plan.records[chapter_id],
            provider=provider,
            model=model,
            world_rules=plan.world_rules,
            costs=costs,
            retry=retry,
        )
    return outcome


def _record_before(
    ledger: Ledger,
    chapter: Chapter,
    script: Script,
    *,
    states: Ledger | None = None,
    digests: Mapping[str, Digest] | None = None,
) -> str:
    """The continuity record as it stood before this chapter was written.

    The stored ledger is the state at the *end* of the story, which is the
    wrong thing to audit chapter three against — it already knows everything
    chapter three was going to establish. Anything carrying the chapter that
    produced it gets wound back.

    **Before it in the story, not in this bundle.** A part's `continuity.json`
    holds the story from its first chapter, and chapter ids run through
    every part, so "earlier" is every chapter the story placed before this
    one. Taken from the part's own script, part two's first chapter was
    audited against an empty record — "this is the opening chapter" — and
    every fact, death and closure of part one was invisible to the rest.

    **What carries no chapter is rebuilt or left out, never shown as it
    ended.** Character states (injuries, abilities, what each knows, where
    they are, their tier) and the set pieces used are merged across
    chapters with no attribution kept, so the stored copy is the story's
    end: chapter two was audited against injuries from chapter five, under a
    per-character tier the protagonist had not reached. `states` is the
    record refolded from the run's per-chapter updates up to this chapter
    (`_states_before`); without it both are omitted, and the record says so.

    **Winding back death takes two edits, not one.** A death lives in
    `deaths` and independently as `alive=False` on the character's state, and
    `render()` prints "DEAD" from the second. Rewinding only the first left
    chapter two being audited against a character who does not die until
    chapter five — which a live run duly reported as a contradiction, citing
    a man walking and talking two chapters before his death. A false
    contradiction is worse than a missed one: it is the kind of finding that
    teaches an operator to stop reading them.
    """
    earlier_ids = _earlier_in_story(ledger, chapter, script)
    earlier = set(earlier_ids)

    rewound = ledger.model_copy(deep=True)
    rewound.established_facts = [f for f in rewound.established_facts if f.chapter in earlier]

    rewound.deaths = {name: where for name, where in rewound.deaths.items() if where in earlier}
    # Looks carry the chapter they began in (PRD 8.3), so they wind back like
    # deaths: a scar from chapter five shown to chapter two's audit is a
    # contradiction the prose does not contain. The record keeps every change
    # with its own chapter, never folded, so winding back by `from_chapter` is
    # exact; the refold is used when there is one, as for everything else.
    if states is not None:
        rewound.appearances = {n: list(v) for n, v in states.appearances.items()}
    else:
        rewound.appearances = {
            name: [look for look in looks if look.from_chapter in earlier]
            for name, looks in rewound.appearances.items()
        }
    omitted = False
    if states is not None:
        rewound.character_states = states.character_states
        rewound.used_set_pieces = list(states.used_set_pieces)
    elif rewound.character_states or rewound.used_set_pieces:
        omitted = True
        # Only the dead are kept: a dead character renders as `DEAD` and
        # nothing else, and a death is attributed, so that much is known.
        blank = {"injuries": [], "abilities": [], "knows": [], "location": "", "tier": ""}
        rewound.character_states = {
            name: state.model_copy(update=blank)
            for name, state in rewound.character_states.items()
            if name in rewound.deaths
        }
        rewound.used_set_pieces = []
    rewound.timeline = [line for line in rewound.timeline if line.split(":", 1)[0] in earlier]
    # After the rewind, `deaths` is the only chapter-attributed record of who
    # has died, so the `alive` flags are made to agree with it. Anyone not in
    # it is shown alive.
    #
    # For a bundle written before deaths were always attributed, that is a
    # guess: a character flagged dead with no entry here could have died in
    # any chapter. Shown alive, an audit can miss a corpse walking; shown
    # dead, it reports one in every chapter before the death — and the second
    # is what a live run actually produced. A finding that is wrong every
    # time is worse than one that is occasionally absent, because the first
    # teaches an operator to stop reading them.
    for name, state in rewound.character_states.items():
        state.alive = name not in rewound.deaths

    # Likewise a thread: closed later is open now, and showing it as answered
    # hides a question the chapter may legitimately still be carrying.
    for thread in rewound.threads.values():
        if thread.status == "closed" and thread.resolved_in_chapter not in earlier:
            thread.status = "open"
            thread.resolved_by_scene_id = ""
            thread.resolved_in_chapter = ""

    # The tier as of the previous chapter, not the story's final one.
    # Auditing chapter two against "Chorus Step" invites exactly the
    # contradiction the prose does not contain: the record claims a rung the
    # protagonist has not climbed yet. The story's previous chapter, even
    # when it sits in an earlier part.
    previous = earlier_ids[-1] if earlier_ids else ""
    rewound.chapter_tiers = {
        cid: tier for cid, tier in rewound.chapter_tiers.items() if cid in earlier
    }
    tiered = sorted(rewound.chapter_tiers, key=_chapter_number)
    rewound.protagonist_tier = rewound.chapter_tiers[tiered[-1]] if tiered else ""
    rewound.through_chapter = previous
    text = rewound.render(digests=digests)
    if text and omitted:
        text += "\n\n" + STATES_OMITTED
    return text


#: Said in the prompt when character states cannot be wound back, so the
#: audit does not read their absence as the characters having none.
STATES_OMITTED = (
    "(Character states — injuries, abilities, what each character knows, "
    "where they are — and the set pieces already used are not shown: this "
    "bundle does not record which chapter established them, and showing the "
    "story's end would put later chapters' facts before this one. Do not "
    "report a contradiction for their absence.)"
)


def _earlier_in_story(ledger: Ledger, chapter: Chapter, script: Script) -> list[str]:
    """Every chapter id the story placed before `chapter`, in story order.

    From every chapter the record and this script know of. Chapter ids are
    story-wide (`ch_06` opens part two), so their number is story order
    (`gates._chapter_number`).
    """
    known = {c.chapter_id for c in script.chapters}
    known |= set(ledger.chapter_tiers)
    known |= {f.chapter for f in ledger.established_facts if f.chapter}
    known |= {where for where in ledger.deaths.values() if where}
    known |= {t.resolved_in_chapter for t in ledger.threads.values() if t.resolved_in_chapter}
    here = _chapter_number(chapter.chapter_id)
    return sorted((cid for cid in known if _chapter_number(cid) < here), key=_chapter_number)


def _cached_digests(path: Path, manifest) -> dict[str, Digest]:
    """The checkpoint's compaction digests (PRD 6.6), or none.

    A bundle may travel without `.work/`, and then the audit is shown the
    newest lines that fit, as the run would have been without them.
    """
    root = path.resolve().parent if manifest.part.of > 1 else path.resolve()
    state_file = root / ".work" / "story_state.json"
    if not state_file.is_file():
        return {}
    try:
        raw = json.loads(state_file.read_text(encoding="utf-8"))
        return {
            key: Digest.model_validate(value)
            for key, value in (raw.get("digests") or {}).items()
        }
    except Exception as exc:
        log.info("%s: compaction digests unreadable (%s)", state_file, exc)
        return {}


def _states_before(
    path: Path, manifest, chapter_ids: list[str], outline, bible
) -> dict[str, Ledger]:
    """The record refolded from the run's per-chapter updates, before each chapter.

    The run keeps each chapter's folded update in its checkpoint
    (`.work/story_state.json`, at the story root for a part), so the record
    as it stood before any chapter can be rebuilt exactly — character states
    and set pieces included, which the bundle's own record keeps only as
    they ended. Empty when the checkpoint is not there, will not parse, or
    lacks an update for a chapter before the one wanted: a bundle is allowed
    to travel without `.work/`, and then those parts of the record are left
    out rather than guessed.
    """
    from mnp_core.models.script import Chapter as ContractChapter

    from mnp_story.ledger import fold_update
    from mnp_story.models import LedgerUpdate

    root = path.resolve().parent if manifest.part.of > 1 else path.resolve()
    state_file = root / ".work" / "story_state.json"
    if outline is None or bible is None or not state_file.is_file():
        return {}
    try:
        raw = json.loads(state_file.read_text(encoding="utf-8"))
        updates = {
            cid: LedgerUpdate.model_validate(u)
            for cid, u in (raw.get("chapter_updates") or {}).items()
        }
        chapters = sorted(
            (ContractChapter.model_validate(c) for c in raw.get("chapters") or []),
            key=lambda c: _chapter_number(c.chapter_id),
        )
    except Exception as exc:
        log.info("%s: checkpoint unreadable for the audit rewind (%s)", state_file, exc)
        return {}

    wanted = set(chapter_ids)
    record = Ledger()
    record.seed_threads(outline.thread_registry)
    out: dict[str, Ledger] = {}
    for written in chapters:
        if written.chapter_id in wanted:
            out[written.chapter_id] = record.model_copy(deep=True)
        update = updates.get(written.chapter_id)
        if update is None:
            break  # nothing after a gap can be rebuilt
        fold_update(record, update, written, tier_ladder=bible.power_system.tiers, quiet=True)
    return out


__all__ = ["AuditOutcome", "AuditPlan", "audit_bundle", "plan_audit"]
