"""`mnp-story regen-chapter` — write one chapter of a story again. PRD 11.2.

A person reads a part, finds one chapter that does not work, and wants that
chapter again — not the story. The run has everything it needs to do that
honestly: the checkpoint keeps each chapter's contribution to the record
(`StoryState.chapter_updates`), so the record as it stood before any chapter
can be rebuilt, and the gate rounds already know how to put a chapter back
into a written story without disturbing the ones around it.

So a regeneration **is a gate rewrite the operator asked for**
(`StoryRunner.regenerate`): the same path, the same record, the same checks,
and the same rule for when the replacement is thrown away — the chapters
after it were written against the draft, and no flag overrides that. What is
new here is only what a gate round never needs: finding the story, the part
and the bundle from a path; refusing, for free, what cannot be done
(`locate`); pricing and confirming one chapter; and writing that one part's
bundle again, every other part left as it is (`run_regen`).

**Its own agreement.** A regeneration is confirmed for its own price, its
`--max-cost` is this invocation's spend, and it never draws on or adds to the
story's regeneration budget, which bounds what a run rewrites unasked. Its
spend is still the story's: it goes into the checkpoint's `costs` and the
bundle's `spend`, as a resume's does.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import (
    BundleError,
    ConfigError,
    MnpError,
    StoryGenerationError,
    StoryStructureError,
)
from mnp_core.infra.hashing import content_hash, image_hash
from mnp_core.models.bundle import (
    BundleManifest,
    GateSettings,
    check_bundle_id,
    describe_error,
    read_manifest,
)
from mnp_core.models.parts import find_parts
from mnp_core.models.script import Chapter, Script

from mnp_story.bundle import rewrite_part
from mnp_story.duration import DurationPlan
from mnp_story.estimate import RunEstimate, estimate_passes
from mnp_story.runner import (
    DEFAULT_MODELS,
    Regenerated,
    StoryResult,
    StoryRunner,
    _scene_slot,
    default_regenerations,
)
from mnp_story.state import (
    READABLE_VERSIONS,
    STATE_FILE,
    Regeneration,
    StoryState,
    fingerprint,
    record_spend,
    recorded_shape,
)
from mnp_story.validate import GateOverrides, prior_scene_ids, validate_bundle

log = logging.getLogger(__name__)

#: The most `--notes` may hold, in characters: about 350 words, room for what
#: to change and why, and a small share of a chapter prompt's ~11k tokens.
MAX_NOTES = 2000

#: The repairs a regeneration may make inside its chapter, from its own
#: allowance: the audit rewrite and the missed-crossing rewrite any first
#: draft may need (PRD 6.6, 6.7). The measured per-chapter price carries
#: the repairs an ordinary chapter spends.
REGEN_REPAIRS = 2

#: The passes a regeneration calls, by model-table key.
REGEN_PASSES = ("chapter", "ledger", "audit")

#: `regen-chapter`'s exit code when the replacement is discarded and the
#: draft stands: the chapter it was asked for was not delivered.
DISCARDED_EXIT = StoryGenerationError.exit_code


@dataclass
class RegenTarget:
    """What `regen-chapter` would rewrite, found and checked for free (`locate`)."""

    #: The path as given, and the story's root, where its checkpoint lives.
    given: Path
    root: Path
    state_path: Path
    state: StoryState
    plan: DurationPlan
    arcs_range: tuple[int, int]
    #: 1 for a story written a chapter at a time, 2 for arcs in parallel
    #: (any value above 1 is the same record, `state.check_write_mode`).
    chapter_workers: int
    #: The chapter as the checkpoint holds it.
    chapter: Chapter
    #: Where it sits: its part of `parts`, and its place in the story.
    part: int
    parts: int
    position: int
    total: int
    #: The part's bundle, and its manifest.
    folder: Path
    manifest: BundleManifest
    #: Every scene id the replacement may take, its own first (`_scene_slot`).
    slot: list[str]
    #: Whether the consistency audit runs: as the run was confirmed for.
    run_audit: bool
    #: The model of every pass: the checkpoint's, which a pass it holds keeps.
    models: dict[str, str]
    #: Whether the record before it overflows and is compacted first.
    compaction_due: bool
    #: Whether the bundle's copy of the chapter is a hand edit, which the
    #: replacement discards.
    edited_target: bool
    #: The other written parts with a bundle here, `(number, folder)`: left as
    #: they are; the later ones are checked afterwards.
    others: list[tuple[int, Path]] = field(default_factory=list)
    #: Scenes of the part's other chapters whose image hash writing the part
    #: again changes, though nothing they draw does: a bundle written before
    #: looks were computed gains every scene's look explicitly (PRD 8.3), a
    #: one-time migration production pays as a redraw. Empty otherwise.
    rekeyed_images: list[str] = field(default_factory=list)
    #: The characters whose looks the part carries only some of, chosen over
    #: all its chapters (`StoryRunner.chosen_looks`): a kept replacement may
    #: change which, and so what the part's other chapters draw. Counted
    #: after the run (`RegenOutcome.redrawn`), since no count before it can.
    looks_selected: list[str] = field(default_factory=list)
    #: The premise the part's `script.json` carries, which writing it again
    #: keeps.
    premise: str | None = None
    #: The part's `script.json` as it stood, which a kept replacement's is
    #: compared with (`RegenOutcome.rekeyed_images`).
    script: Script | None = None

    @property
    def chapter_id(self) -> str:
        return self.chapter.chapter_id

    @property
    def later(self) -> list[tuple[int, Path]]:
        return [(n, f) for n, f in self.others if n > self.part]

    @property
    def pass_models(self) -> dict[str, str]:
        """The models of the passes it calls."""
        return {
            name: self.models[name]
            for name in REGEN_PASSES
            if name != "audit" or self.run_audit
        }

    def price(self, *, provider: str, effort: str) -> RunEstimate:
        """One chapter — prose, ledger, audit when it runs — at the measured
        per-chapter figures, and the compaction when one is due."""
        counts = {
            "chapter": 1,
            "ledger": 1,
            "audit": int(self.run_audit),
            "compaction": int(self.compaction_due),
        }
        return estimate_passes(counts, backend=provider, models=self.pass_models, effort=effort)

    def worst_case(
        self, *, provider: str, effort: str, repairs: int = REGEN_REPAIRS
    ) -> RunEstimate:
        """The most this regeneration can spend, which its price is not.

        The price is one chapter at the measured figures, which carry the
        repairs an ordinary chapter makes. Inside the chapter it may make up
        to `REGEN_REPAIRS` more from its own allowance — each audit rewrite a
        draft and an audit, the crossing repair a draft, an audit and a
        second extraction — and a chapter is not stopped halfway (PRD 11.2),
        so `--max-cost` is held to the price before the first call, not to
        this. Priced at the same per-call figures. `repairs` is 0 under a
        recorded `--gate-failure warn` or `fail`, which buy none
        (`StoryRunner.repairs`).
        """
        drafts = 1 + repairs
        counts = {
            "chapter": drafts,
            "ledger": 1 + min(1, repairs),
            "audit": drafts if self.run_audit else 0,
            "compaction": int(self.compaction_due),
        }
        return estimate_passes(counts, backend=provider, models=self.pass_models, effort=effort)

    @property
    def fingerprint(self) -> str:
        """The chapter as the checkpoint holds it now — its prose, its record
        update and every regeneration made of it — hashed. A review of this
        regeneration is of this chapter: once a regeneration (from another
        tab, say) has replaced it, the fingerprint differs and a review
        still open on the old one is priced again rather than started."""
        state = self.state
        update = state.chapter_updates.get(self.chapter_id)
        return content_hash(
            [
                self.chapter.model_dump(mode="json"),
                update.model_dump(mode="json") if update is not None else None,
                [
                    r.model_dump(mode="json")
                    for r in state.regenerated
                    if r.chapter_id == self.chapter_id
                ],
            ]
        )


def locate(path: Path, chapter_id: str) -> RegenTarget:
    """Find the story, its checkpoint, the part and bundle holding
    `chapter_id`, and refuse — before anything is spent — whatever cannot be
    regenerated. `ConfigError` (exit 2) for what the story cannot give;
    `BundleError` (exit 12) for a bundle that does not read.
    """
    path = Path(path)
    if not path.is_dir():
        raise ConfigError(f"there is no folder at {path}")
    given: BundleManifest | None = None
    if (path / "bundle.json").is_file() or (path / "script.json").is_file():
        given = read_manifest(path, program="mnp-story")
    root = path.parent if given is not None and given.part.of > 1 else path
    state_path = root / ".work" / STATE_FILE
    if not state_path.is_file():
        raise ConfigError(
            f"regen-chapter needs the checkpoint its story's run left, {state_path}, and "
            "there is none. A chapter is written again against the record that "
            "checkpoint keeps, each chapter's update, so a bundle copied without its "
            "story's .work/ cannot have one regenerated."
        )
    try:
        state = StoryState.model_validate_json(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(
            f"{state_path} cannot be read ({describe_error(exc)}), so the record a "
            "chapter is regenerated against is not there."
        ) from exc
    if state.state_version not in READABLE_VERSIONS:
        raise ConfigError(
            f"{state_path} was written by state version {state.state_version}; this "
            f"build understands {', '.join(map(str, READABLE_VERSIONS))}."
        )
    if state.force_cleanup is not None:
        raise ConfigError(
            f"{state_path} belongs to a --force run that has not finished writing its "
            "story, and the bundles here are still the earlier story's. Finish it with "
            "`mnp-story generate ... --resume` first."
        )
    if state.bible is None or state.outline is None or not state.chapters:
        raise ConfigError(f"{state_path} holds no written chapter to regenerate.")

    written = [c.chapter_id for c in state.chapters]
    if chapter_id not in written:
        planned = [p.chapter_id for p in state.plans if p.chapter_id not in written]
        raise ConfigError(
            f"{chapter_id} is not a chapter this story has written: its checkpoint "
            f"holds {', '.join(written)}"
            + (
                f"; {chapter_id} is planned and not yet written, which `generate --resume` buys"
                if chapter_id in planned
                else ""
            )
            + "."
        )
    missing = [c for c in written if c not in state.chapter_updates]
    if missing:
        raise ConfigError(
            f"{state_path} was written before each chapter's record update was kept "
            f"({', '.join(missing[:6])} have none), so a new chapter could not be "
            "spliced into the record the chapters after it were written against."
        )
    shape = recorded_shape(state.identity)
    premise = str((state.identity or {}).get("premise") or state.premise)
    if shape is None or fingerprint(premise, shape.plan, None, shape.arcs_range) != (
        state.fingerprint
    ):
        raise ConfigError(
            f"{state_path} does not record the settings its run was started with in a "
            "form this build reads (an earlier build wrote it). `mnp-story generate "
            "... --resume` with the run's settings records them; regen-chapter can "
            "then read them."
        )

    chapter_workers = 2 if state.arc_ledgers else 1
    runner = StoryRunner(
        provider=None,  # type: ignore[arg-type]  # never called: nothing here is paid
        plan=shape.plan,
        arcs_range=shape.arcs_range,
        chapter_workers=chapter_workers,
    )
    try:
        parts = runner.parts_of(state)
    except ValueError as exc:
        raise ConfigError(
            f"{state_path}: its outline does not split into parts: {exc}"
        ) from exc
    part = next(p for p in parts if chapter_id in {pl.chapter_id for pl in p.plans})
    if not part.is_written:
        raise ConfigError(
            f"part {part.number} is not written in full ({len(part.chapters)} of "
            f"{len(part.plans)} chapters), so it has no bundle yet: it is gated and "
            "written when `mnp-story generate ... --resume` finishes it. regen-chapter "
            "writes a chapter of a written bundle again."
        )

    others: list[tuple[int, Path]] = []
    if len(parts) == 1:
        folder = root
    else:
        found = find_parts(root)
        found.check()
        folder = found.parts.get(part.number)
        if folder is None:
            raise ConfigError(
                f"{chapter_id} is in part {part.number}, and no bundle in {root} is that "
                "part (found by its bundle.json)."
            )
        others = [(n, f) for n, f in sorted(found.parts.items()) if n != part.number]
    if given is not None and given.part.of > 1 and path.resolve() != folder.resolve():
        raise ConfigError(
            f"{chapter_id} is in part {part.number}, and {path} is part "
            f"{given.part.number}. Point regen-chapter at {folder}, or at the story, {root}."
        )
    if not (folder / "script.json").is_file():
        raise BundleError(f"{folder}: missing script.json")
    manifest = read_manifest(folder, program="mnp-story")
    try:
        script = Script.model_validate_json(
            (folder / "script.json").read_text(encoding="utf-8")
        )
        edited = runner.edited_chapters(state, parts, part, folder / "script.json")
        outside = runner.edited_fields(state, parts, part, script)
        rekeyed = runner.rekeyed_images(state, parts, part, folder / "script.json", chapter_id)
        looks_selected = runner.chosen_looks(state, parts, part)
    except (OSError, ValueError) as exc:
        raise BundleError(
            f"{folder / 'script.json'} does not load ({describe_error(exc)}); "
            f"`mnp-story validate {folder}` says why."
        ) from exc
    check_bundle_id(folder, manifest, script)
    elsewhere = [c for c in edited if c != chapter_id]
    if elsewhere:
        raise ConfigError(
            f"{folder / 'script.json'} holds edits the checkpoint does not — "
            f"{', '.join(elsewhere)} — and regen-chapter writes the part again from the "
            f"checkpoint with only {chapter_id} replaced, which would revert them. "
            "Regenerate a chapter before editing its part's others, or keep the edits "
            f"and leave {chapter_id} as it is."
        )
    if outside:
        raise ConfigError(
            f"{folder / 'script.json'} holds edits outside its chapters that the checkpoint "
            f"does not — {'; '.join(outside)} — and regen-chapter writes the part again "
            "from the checkpoint, which would revert them. Regenerate a chapter before "
            f"editing its part by hand, or keep the edits and leave {chapter_id} as it is."
        )

    index = written.index(chapter_id)
    after = state.chapters[index + 1] if index + 1 < len(state.chapters) else None
    position = {p.chapter_id: i for i, p in enumerate(state.plans, start=1)}
    run_audit = state.agreed.audit if state.agreed is not None else bool(state.audits)
    return RegenTarget(
        given=path,
        root=root,
        state_path=state_path,
        state=state,
        plan=shape.plan,
        arcs_range=shape.arcs_range,
        chapter_workers=chapter_workers,
        chapter=state.chapters[index],
        part=part.number,
        parts=len(parts),
        position=position.get(chapter_id, index + 1),
        total=len(state.plans),
        folder=folder,
        manifest=manifest,
        slot=_scene_slot(state.chapters[index], after),
        run_audit=run_audit,
        models={**DEFAULT_MODELS, **state.models},
        compaction_due=runner.compaction_due(state, chapter_id),
        edited_target=chapter_id in edited,
        others=others,
        rekeyed_images=rekeyed,
        looks_selected=looks_selected,
        premise=script.premise,
        script=script,
    )


def story_spend(before: Mapping[str, object], costs: CostTracker) -> CostTracker:
    """The story's spend with this invocation's added: the checkpoint's
    `costs` as they stood when it began, and `costs`. What the checkpoint and
    the bundle record; this invocation's own is what its ceiling counts."""
    total = CostTracker()
    StoryState.model_construct(costs=dict(before)).restore_costs(total)
    total.total_usd += costs.total_usd
    # The price assumed for calls of unknown cost, which the checkpoint keeps
    # (`CostTracker.record`) for a later `generate --resume`'s ceiling.
    total.assumed_usd += costs.assumed_usd
    total.calls += costs.calls
    total.input_tokens += costs.input_tokens
    total.output_tokens += costs.output_tokens
    total.cached_input_tokens += costs.cached_input_tokens
    total.cache_write_tokens += costs.cache_write_tokens
    total.failed_calls += costs.failed_calls
    total.unknown_cost_calls += costs.unknown_cost_calls
    for stage, amount in costs.by_stage.items():
        total.by_stage[stage] += amount
    for model, amount in costs.by_model.items():
        total.by_model[model] += amount
    return total


def later_verdicts(target: RegenTarget, overrides: GateOverrides) -> dict[int, dict]:
    """Each later written part as `validate --dry-run` would find it now:
    free, and nothing written. How a changed citation shows: a later part's
    `continuity.json` still cites the scenes the replaced draft answered in."""
    out: dict[int, dict] = {}
    for number, folder in target.later:
        entry: dict = {"part": number, "bundle": str(folder), "verdict": None, "problem": None}
        try:
            result = validate_bundle(folder, write=False, overrides=overrides)
        except MnpError as exc:
            entry["problem"] = f"{type(exc).__name__}: {exc}"
        else:
            entry["verdict"] = result.verdict
            entry["findings"] = [
                f"{g.name}: {g.findings[0]}"
                for g in result.gates.results
                if not g.passed and g.findings
            ]
        out[number] = entry
    return out


@dataclass
class RegenOutcome:
    """A regeneration done: what the runner did, what was saved and written."""

    target: RegenTarget
    done: Regenerated
    record: Regeneration
    #: The story's spend, this regeneration's included.
    story_costs: CostTracker
    #: The part's script as written; None when the replacement was discarded.
    script: Script | None
    #: Each later written part, before and after (`later_verdicts`).
    later: list[dict]
    #: What the part was gated under, as its bundle now records it.
    gate_settings: GateSettings
    #: Gate settings not honoured here (`validate.resolve_gates` notes).
    settings_notes: list[str] = field(default_factory=list)
    #: Scenes of the part's other chapters whose image hash the kept
    #: replacement changed, the part on disk before against the part written
    #: (`rekeyed_between`): production redraws each. Empty when discarded.
    rekeyed_images: list[str] = field(default_factory=list)
    #: Those of them now drawn in another look — the part's looks are chosen
    #: over all its chapters (PRD 8.3) and the replacement moved the choice —
    #: rather than only naming the look they always drew (a part written
    #: before looks existed, `RegenTarget.rekeyed_images`).
    redrawn: list[str] = field(default_factory=list)
    #: Each character whose carried looks changed: `character_id`, `was`,
    #: `now` (variant ids). A part written before looks existed carried none,
    #: and is not listed.
    carried_changed: list[dict] = field(default_factory=list)

    @property
    def kept(self) -> bool:
        return self.done.kept

    @property
    def verdict(self) -> str:
        """The part's verdict as its bundle now carries it."""
        if self.done.kept:
            return self.done.part.gate_verdict
        return self.target.manifest.gates.quality

    @property
    def not_checked(self) -> list[str]:
        return [*self.done.report_after.not_run, *self.settings_notes] if self.kept else []

    @property
    def exit_code(self) -> int:
        if not self.done.kept:
            return DISCARDED_EXIT
        return StoryStructureError.exit_code if self.verdict == "fail" else 0


def run_regen(
    runner: StoryRunner,
    target: RegenTarget,
    *,
    notes: str,
    costs: CostTracker,
    overrides: GateOverrides,
    gate_settings: GateSettings,
    generator: str,
    settings_notes: list[str] | None = None,
) -> RegenOutcome:
    """Regenerate `target`'s chapter, then save and write what it bought.

    The checkpoint first, then the bundle, as `generate` does: the checkpoint
    is what every later part is written from. A call that fails is booked
    into the checkpoint at once, and whatever stops the regeneration books
    it again on the way out, at the story's total (`story_spend`), never
    touching the regeneration budget; a discarded replacement's spend is
    recorded with why it was discarded (`StoryState.regenerated`), and its
    bundle is not touched. A kept one is spliced into the checkpoint and its
    part's bundle written again (`bundle.rewrite_part`), under the id it
    carries; the later parts are only checked, before and after
    (`later_verdicts`), and said.
    """
    state = target.state
    baseline = dict(state.costs or {})

    def book(*_: object) -> None:
        try:
            record_spend(
                target.state_path,
                story_spend(baseline, costs),
                regenerations_used=state.regenerations_used,
                regenerations_skipped=state.regenerations_skipped,
            )
        except Exception:  # on the way out of a failure, which is the news
            log.exception("could not record the spend in %s", target.state_path)

    listener = costs.on_failure

    def failed(tracker: CostTracker, stage: str) -> None:
        book()
        if listener is not None:
            listener(tracker, stage)

    before = later_verdicts(target, overrides)
    costs.on_failure = failed
    try:
        done = runner.regenerate(
            state,
            target.chapter_id,
            notes=notes,
            run_audit=target.run_audit,
            # The parts with a bundle here, which are left as they are.
            keep_parts=[number for number, _ in target.others],
        )
    except MnpError as exc:
        # A provider that fell over, a draft that never parsed: paid for, and
        # recorded with why. `regenerate` changes nothing in `state` before it
        # commits, so the whole of it is safe to save.
        try:
            state.regenerated.append(
                Regeneration(
                    chapter_id=target.chapter_id,
                    at=datetime.now(UTC),
                    kept=False,
                    reason=f"it failed: {type(exc).__name__}: {exc}"[:500],
                    spent_usd=round(costs.total_usd, 4),
                    notes=notes,
                )
            )
            state.save(target.state_path, costs=story_spend(baseline, costs))
        except Exception:
            log.exception("could not record the failure in %s", target.state_path)
            book()
        raise
    except BaseException:
        book()
        raise
    finally:
        costs.on_failure = listener

    record = Regeneration(
        chapter_id=target.chapter_id,
        at=datetime.now(UTC),
        kept=done.kept,
        reason=done.reason,
        spent_usd=round(costs.total_usd, 4),
        notes=notes,
    )
    state.regenerated.append(record)
    state.record_models(runner.models)
    total = story_spend(baseline, costs)
    state.save(target.state_path, costs=total)

    script = None
    after = before
    rekeyed: list[str] = []
    redrawn: list[str] = []
    carried: list[dict] = []
    if done.kept:
        result = _story_result(runner, target, done)
        prior, _ = (
            prior_scene_ids(target.folder, target.manifest)
            if not target.manifest.part.is_only
            else ([], True)
        )
        script = rewrite_part(
            target.folder,
            result,
            done.part,
            target.plan,
            manifest=target.manifest,
            # The bundle's own, carried over as its id is: provenance, never
            # compared, so a hand edit to it is not reverted either.
            premise=target.premise or state.premise,
            generator=generator,
            models=dict(state.models),
            costs=total,
            gate_settings=gate_settings,
            prior_scene_ids=prior,
        )
        if target.script is not None:
            rekeyed, redrawn = rekeyed_between(target.script, script, target.chapter_id)
            carried = carried_changes(target.script, script)
        after = later_verdicts(target, overrides)
    later = [
        {
            **after[number],
            "was": before[number].get("verdict"),
            "now": after[number].get("verdict"),
            "changed": before[number].get("verdict") != after[number].get("verdict"),
        }
        for number in sorted(after)
    ]
    return RegenOutcome(
        target=target,
        done=done,
        record=record,
        story_costs=total,
        script=script,
        later=later,
        gate_settings=gate_settings,
        settings_notes=list(settings_notes or []),
        rekeyed_images=rekeyed,
        redrawn=redrawn,
        carried_changed=carried,
    )


def rekeyed_between(
    before: Script, after: Script, chapter_id: str
) -> tuple[list[str], list[str]]:
    """The scenes outside `chapter_id` whose image hash differs between
    `before` and `after`, and those of them drawn in another look: a
    character both name a look for, named differently. Nothing but the looks
    changes those scenes — the part's other chapters are the checkpoint's,
    and a part holding hand edits elsewhere is refused (`locate`) — so a
    scene re-keyed and not redrawn is one that gained its cast's look
    explicitly (a part written before looks existed, PRD 8.3)."""
    now = {s.scene_id: s for c in after.chapters for s in c.scenes}
    rekeyed: list[str] = []
    redrawn: list[str] = []
    for chapter in before.chapters:
        if chapter.chapter_id == chapter_id:
            continue
        for scene in chapter.scenes:
            new = now.get(scene.scene_id)
            if new is None or image_hash(new) == image_hash(scene):
                continue
            rekeyed.append(scene.scene_id)
            was, is_ = scene.character_variants, new.character_variants
            if any(cid in is_ and is_[cid] != vid for cid, vid in was.items()):
                redrawn.append(scene.scene_id)
    return rekeyed, redrawn


def carried_changes(before: Script, after: Script) -> list[dict]:
    """Each character whose carried looks (`Character.variants`) differ in
    `after`: `character_id`, `was` and `now`, as variant ids. A character
    `before` gave no looks (written before looks existed) is not listed."""
    was = {c.character_id: [v.variant_id for v in c.variants] for c in before.characters}
    out: list[dict] = []
    for character in after.characters:
        old = was.get(character.character_id)
        now = [v.variant_id for v in character.variants]
        if old and old != now:
            out.append({"character_id": character.character_id, "was": old, "now": now})
    return out


def _story_result(runner: StoryRunner, target: RegenTarget, done: Regenerated) -> StoryResult:
    """The story as `write_story` would be handed it, for writing one part:
    the checkpoint's, with the kept replacement in, and the story-wide report
    sections as the run keeps them."""
    state = target.state
    assert state.bible is not None and state.outline is not None
    bible_result = state.bible_result()
    parts = done.parts
    return StoryResult(
        bible=state.bible,
        outline=state.outline,
        chapters=list(state.chapters),
        plans=state.plans,
        ledger=state.ledger,
        gates=parts[0].gates if len(parts) == 1 else None,
        bible_result=bible_result,
        audits=dict(state.audits),
        warnings=[*bible_result.warnings, *state.chapter_warnings],
        regenerations=state.regenerations_used,
        max_regenerations=_recorded_budget(target.folder)
        or default_regenerations(target.plan.story_chapter_count),
        skipped_repairs=list(state.regenerations_skipped),
        parts=parts,
        gate_policy=runner.gate_policy,
        cast_demotions=list(state.cast_demotions),
        cast_promotions=list(state.cast_promotions),
        compactions=runner._compactions,
        compactions_total=state.compactions,
        reconciliation=(
            runner._reconciliation_report(state.outline, state)
            if target.chapter_workers > 1
            else None
        ),
        regenerated=[r.model_dump(mode="json") for r in state.regenerated],
    )


def _recorded_budget(folder: Path) -> int:
    """The regeneration budget the run was given, as its report records it
    (`quality_report.json` `regeneration_budget.max`), or 0."""
    try:
        report = json.loads((folder / "quality_report.json").read_text(encoding="utf-8"))
        return int(report["regeneration_budget"]["max"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


__all__ = [
    "DISCARDED_EXIT",
    "MAX_NOTES",
    "REGEN_PASSES",
    "REGEN_REPAIRS",
    "RegenOutcome",
    "RegenTarget",
    "carried_changes",
    "later_verdicts",
    "locate",
    "rekeyed_between",
    "run_regen",
    "story_spend",
]
