"""`mnp-story validate` — re-check and re-stamp an existing bundle. PRD 11.2.

The bundle is meant to be read and edited by hand. That is the point of the
boundary: a story is reviewed as prose before fifty dollars of production runs
against it, and reviewing prose means occasionally fixing a line. But an edit
invalidates three things at once — the gate verdict, the per-artifact hashes,
and `validated_at` — and `mnp-produce` refuses a bundle whose `script.json` no
longer matches the hash its last validation stamped precisely so that a
forgotten re-check cannot become a silently stale render.

This module is the way back. It runs entirely offline and costs nothing, which
matters: the alternative to a free re-check is regenerating the story.

Two rules shape what it will and will not touch.

**It re-derives, it does not re-plan.** Word and scene counts are recomputed
from the prose that is actually there. `target_duration_s`, `words_per_minute`
and `assembly_overhead_s` are left exactly as generated — they are inputs to
the plan, not conclusions from it, and mnp-produce already recomputes the
overhead from real production config and warns on drift.

**A gate that could not run is not a gate that passed.** Structural gates need
evidence from the story-side sidecars (`continuity.json`, `outline.json`,
`story_bible.json`, `.work/*.plan.json`), and the name gate needs a
protected-names list. A bundle missing any of it gets a verdict that says so,
and never a bare `pass`.

**It reproduces, it does not re-judge.** The gate settings the run gated
the bundle under are recorded in its `quality_report.json`, and they are
the defaults here (`run_gate_settings`), so re-validating an untouched
bundle stamps the verdict the run gave it. A flag overrides one for that
validation only: the stamp records what it was reached under
(`BundleManifest.gate_settings`), but the next plain `validate` goes back to
the run's — one `--strict` in CI used to make every later check strict.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from mnp_core.infra.errors import BundleError, ConfigError
from mnp_core.infra.files import write_text as write_file
from mnp_core.models.bundle import (
    STORY_INDEX,
    BundleHashes,
    BundleManifest,
    GateSettings,
    check_bundle_id,
    compress_scene_ids,
    compute_hashes,
    describe_error,
    expand_scene_ids,
    read_manifest,
    seal_manifest,
)
from mnp_core.models.parts import StoryParts, find_parts
from mnp_core.models.script import Plan, Script

from mnp_story.appearance import variant_notes
from mnp_story.bundle import (
    continuity_document,
    file_name,
    gate_payload,
    gate_settings_for,
    phrases_digest,
    relative_parts,
    render_transcript,
)
from mnp_story.duration import narration_seconds
from mnp_story.gate_inputs import GateInputs, build_gate_inputs
from mnp_story.gates import (
    GateConfig,
    GateReport,
    load_banned_phrases,
    promotable,
    run_gates,
)
from mnp_story.ledger import Ledger
from mnp_story.models import CastPromotion, ChapterPlan, Outline, StoryBible
from mnp_story.originality import ProtectedNames

log = logging.getLogger(__name__)

#: A scene id inside a citation, which may be a span (`0107-0109`).
_SCENE_ID_IN_TEXT = re.compile(r"\d{4}[a-z]?")


@dataclass
class Sidecars:
    """Story-side files the structural gates need. Any may be absent."""

    bible: StoryBible | None = None
    outline: Outline | None = None
    ledger: Ledger | None = None
    plans: list[ChapterPlan] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)


@dataclass
class ValidationResult:
    manifest: BundleManifest
    script: Script
    gates: GateReport
    inputs: GateInputs
    sidecars: Sidecars
    #: Scene ids whose clip is stale: narration or image inputs changed, or
    #: the scene is new.
    changed_scenes: list[str] = field(default_factory=list)
    #: Of those, the ones whose MP3 is stale (their narration changed) and
    #: the ones whose image is stale (prompt, cast or variant changed). For a
    #: manifest written before the split both are every changed scene: it
    #: cannot say which half moved (`hashes_split`).
    changed_audio: list[str] = field(default_factory=list)
    changed_images: list[str] = field(default_factory=list)
    hashes_split: bool = True
    #: Scene ids in the script and not the manifest, and the other way round:
    #: an insertion is new assets, a deletion orphans the old ones.
    added_scenes: list[str] = field(default_factory=list)
    removed_scenes: list[str] = field(default_factory=list)
    #: `character_id/variant_id` pairs whose reference art is now stale.
    changed_variants: list[str] = field(default_factory=list)
    #: Plan fields re-derived from the prose, as `(field, old, new)` — `old`
    #: as `script.json` had it on disk, before any repair of the counts.
    plan_drift: list[tuple[str, object, object]] = field(default_factory=list)
    style_changed: bool = False
    written: bool = False
    #: Old scene id -> new, when `--renumber` ran. Every entry is a
    #: downstream artifact that will be regenerated.
    renumbered: dict[str, str] = field(default_factory=dict)
    #: Continuity citations `--renumber` re-pointed, per file.
    relinked: dict[str, int] = field(default_factory=dict)
    #: Closures citing a scene no longer in the story, which `--renumber`
    #: cleared rather than let the old id land on another scene.
    cleared_citations: list[str] = field(default_factory=list)
    #: `fail` promotes soft-gate warnings to failures. The CI setting: a
    #: blemish nobody will read is still a regression when a machine is
    #: deciding whether to ship.
    gate_policy: str = "regenerate"
    #: What the gates were run under, as the re-stamp records it.
    gate_settings: GateSettings = field(default_factory=GateSettings)
    #: Checks that ran on something other than what the bundle was stamped
    #: with — the run's banned-phrases file not found here — one reason each.
    settings_notes: list[str] = field(default_factory=list)
    #: The earlier parts' scene ids, as this part will record them.
    prior_scene_ids: list[str] = field(default_factory=list)
    #: What in the scenes' choice of looks production would guess at, or may
    #: be a slip (`appearance.variant_notes`). Notes, never a verdict: every
    #: look the contract accepts is legal, a hand edit's included.
    variant_notes: list[str] = field(default_factory=list)
    #: The promotions gate 10 would make on this bundle's own scene counts
    #: (`gates.promotable`, PRD 6.8 gate 10, 8.2). Reported, never applied:
    #: `validate` changes no tier, as it demotes no one, and never a verdict.
    #: `generate` counts the whole story written so far, so a part can show
    #: one here that the run, counting more, did not make.
    cast_promotable: list[CastPromotion] = field(default_factory=list)
    #: What the re-stamp writes (`commit_validation`): the re-derived hashes,
    #: and the scene-id map `--renumber` applied, if it ran.
    hashes: BundleHashes | None = field(default=None, repr=False)
    renumber_map: dict[str, str] | None = field(default=None, repr=False)

    @property
    def structural_gates_ran(self) -> bool:
        return self.inputs.escalation_will_run and self.inputs.thread_closure_will_run

    @property
    def not_checked(self) -> list[str]:
        """Every check that could not run, or ran on less than it should, and why.

        A structural gate's missing evidence (`GateInputs.missing`), a gate
        the report left out (`GateReport.not_run`) and a setting that could
        not be honoured, as one list — the `not_checked` of the JSON report.
        """
        return [*self.inputs.missing, *self.gates.not_run, *self.settings_notes]

    @property
    def degraded(self) -> bool:
        """The gates found nothing, and the verdict is still not `pass`:
        something could not be checked."""
        return (
            not self.gates.structural_failures
            and not self.gates.soft_failures
            and bool(self.not_checked)
        )

    @property
    def verdict(self) -> str:
        """The value stamped into `bundle.json.gates.quality`.

        A clean report that is missing any check — a structural gate, the
        evidence part of one needs (`outline.json`, the chapter plans), the
        name gate — is not a `pass`. It degrades to `pass_with_warnings` so
        that the one word mnp-produce reads cannot claim a check happened
        when it did not; which checks, and why, is `not_checked`, written to
        `validation_report.json`. It used to degrade only when a whole
        structural gate was skipped, so a part copied without its plans or
        its outline — per-arc escalation and the final tier unchecked —
        stamped a bare `pass`.
        """
        verdict = self.gates.verdict_under(self.gate_policy)
        if verdict == "pass" and self.not_checked:
            return "pass_with_warnings"
        return verdict

    @property
    def unchanged(self) -> bool:
        return not (
            self.changed_scenes
            or self.removed_scenes
            or self.changed_variants
            or self.plan_drift
            or self.style_changed
        )


def load_sidecars(path: Path) -> Sidecars:
    """Read the story-side files, tolerating absence but never corruption.

    Absence is ordinary — a bundle can be copied without `.work`. A file that
    exists and will not parse is not ordinary, and is reported rather than
    treated as missing, because the two call for different fixes.
    """
    found = Sidecars()

    for name, attr, model in (
        ("story_bible.json", "bible", StoryBible),
        ("outline.json", "outline", Outline),
        ("continuity.json", "ledger", Ledger),
    ):
        target = path / name
        if not target.is_file():
            continue
        try:
            setattr(found, attr, model.model_validate_json(target.read_text("utf-8")))
        except Exception as exc:
            found.unreadable.append(f"{name}: {exc}")

    for plan_file in sorted((path / ".work").glob("*.plan.json")):
        try:
            found.plans.append(ChapterPlan.model_validate_json(plan_file.read_text("utf-8")))
        except Exception as exc:
            found.unreadable.append(f".work/{plan_file.name}: {exc}")

    return found


#: Plan fields the contract cross-checks against the arrays, and which a
#: hand edit necessarily invalidates. Deleting a scene changes three of them.
_DERIVED_PLAN_COUNTS = ("chapter_count", "total_scenes", "total_words")


def _load_for_repair(path: Path) -> tuple[BundleManifest, Script, dict | None]:
    """Load a bundle that may be inconsistent in the ways an edit makes it.

    `Script` cross-checks `plan.total_scenes` against the scenes actually
    present, which is right for production — an inconsistent script is one
    nobody should render. It is wrong here. Deleting a scene by hand breaks
    that check, so a strict load refuses the bundle, and `validate` is the
    command whose entire job is to repair exactly that. The tool that fixes
    the drift cannot be the tool that refuses to open a file because it
    drifted.

    So the counts the prose determines are recomputed *before* validation,
    and everything else is still validated strictly. A duplicate scene id or
    a dangling character reference fails here exactly as it always did.

    **Only the script is forgiven.** The manifest is vetted exactly as
    `load_bundle` vets it — present, well-formed, a version this validator
    understands, the same `bundle_id` as the script — before anything is
    re-stamped. The repair path once caught every load failure and parsed
    the manifest itself, so a renamed `bundle_id` or a `bundle_version`
    from a newer mnp-story was re-stamped `OK`, and a missing or malformed
    `bundle.json` came back as a traceback with nothing on stdout.

    Returns the plan as it stood on disk too, when the counts were repaired,
    so the drift reported is against what the operator's file said.
    """
    manifest = read_manifest(path, program="mnp-story")
    script_path = path / "script.json"
    if not script_path.is_file():
        raise BundleError(f"{path}: missing script.json")
    try:
        text = script_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise BundleError(f"{script_path}: unreadable — {exc}") from exc

    on_disk_plan: dict | None = None
    try:
        script = Script.model_validate_json(text)
    except Exception as exc:
        # Where and what, never the input (`describe_error`): a long value
        # is quoted cut in the middle, half a pasted key in the log.
        strict_failure = BundleError(
            f"{script_path}: failed contract validation — {describe_error(exc)}"
        )
        try:
            raw = json.loads(text)
            chapters = raw.get("chapters") or []
            on_disk_plan = dict(raw.get("plan") or {})
            raw.setdefault("plan", {}).update(
                chapter_count=len(chapters),
                total_scenes=sum(len(c.get("scenes") or []) for c in chapters),
                total_words=max(
                    sum(
                        len(s.get("narration", "").split())
                        for c in chapters
                        for s in (c.get("scenes") or [])
                    ),
                    1,
                ),
            )
            script = Script.model_validate(raw)
        except Exception:
            # Not the drift we know how to forgive. The operator needs the
            # original error, which names the real problem.
            raise strict_failure from None
        log.info(
            "%s: plan counts disagreed with the prose; recomputed before validating",
            path,
        )

    check_bundle_id(path, manifest, script)
    return manifest, script, on_disk_plan


def renumber_scenes(script: Script, *, start: int = 1) -> tuple[Script, dict[str, str]]:
    """Reallocate every scene id densely from `start`. Returns the mapping.

    **This is destructive and that is why it is opt-in.** Scene ids are
    identities, not indices (PRD 5.3): every MP3, image and clip mnp-produce
    has ever made is keyed on them. Renumbering does not move those assets, it
    orphans them — the next production run finds no artifact for `0007` and
    buys it again. On a finished three-hour bundle that is most of fifty
    dollars.

    It exists because the alternative is worse. Hand-editing leaves gaps and
    letter suffixes (`0097a`), and an operator who has restructured a story
    enough to want a clean sequence needs a sanctioned way to get one rather
    than a hand-rolled script that renumbers the script and not the manifest.

    `start` continues a story's one sequence (PRD 3.4) into a later part.
    """
    mapping: dict[str, str] = {}
    next_number = start
    for scene in script.scenes:
        mapping[scene.scene_id] = f"{next_number:04d}"
        next_number += 1
    return apply_renumbering(script, mapping), mapping


def apply_renumbering(script: Script, mapping: dict[str, str]) -> Script:
    """The script with every scene id put through `mapping`."""
    chapters = [
        chapter.model_copy(
            update={
                "scenes": [
                    s.model_copy(update={"scene_id": mapping.get(s.scene_id, s.scene_id)})
                    for s in chapter.scenes
                ]
            }
        )
        for chapter in script.chapters
    ]
    return script.model_copy(update={"chapters": chapters})


def _relink(text: str, mapping: dict[str, str]) -> str:
    """A citation with each scene id in it put through `mapping` (spans too)."""
    return _SCENE_ID_IN_TEXT.sub(lambda m: mapping.get(m.group(0), m.group(0)), text)


def renumber_ledger(ledger: Ledger, mapping: dict[str, str]) -> tuple[Ledger, int, list[str]]:
    """The continuity record with every scene it cites put through `mapping`.

    A closure is proven by the scene that answers it, cited by id. `--renumber`
    rewrote the script's ids and left these alone, so after a deletion every
    citation past it named the wrong scene — the next one along — and the
    closure gate, which checks only that the cited id exists, passed them all.

    A citation of a scene no longer in the story is cleared, never kept:
    renumbering hands its old id to another scene, and the closure would then
    pass, proven by prose that does not answer it. Cleared, the closure gate
    reports it as closed with no resolving scene, which is the truth. Returns
    the record, how many citations moved, and `thread (was id)` for each one
    cleared.
    """
    relinked = ledger.model_copy(deep=True)
    count = 0
    cleared: list[str] = []
    for key, thread in relinked.threads.items():
        cited = thread.resolved_by_scene_id
        if not cited:
            continue
        if cited not in mapping:
            thread.resolved_by_scene_id = ""
            cleared.append(f"{key} (was {cited})")
        elif mapping[cited] != cited:
            thread.resolved_by_scene_id = mapping[cited]
            count += 1
    # The scene each change of look happened at (PRD 8.3). Provenance only —
    # the script's variant maps are what production reads, and this never
    # recomputes them — so one whose scene is gone is cleared, not reported
    # as a closure would be: nothing is owed.
    for looks in relinked.appearances.values():
        for look in looks:
            if not look.scene_id:
                continue
            if look.scene_id not in mapping:
                look.scene_id = ""
            elif mapping[look.scene_id] != look.scene_id:
                look.scene_id = mapping[look.scene_id]
                count += 1
    return relinked, count, cleared


def rederive_plan(script: Script) -> tuple[Plan, list[tuple[str, object, object]]]:
    """Recompute the plan fields the prose determines. Returns it and the drift.

    Only the four counts that are conclusions from the text are touched. The
    request (`target_duration_s`), the narration rate, and the assembly
    estimate are left alone: nothing in an edited script tells us the operator
    changed their mind about how long the video should be.
    """
    old = script.plan
    total_words = script.total_words
    narration_s = narration_seconds(total_words, old.words_per_minute)

    new = old.model_copy(
        update={
            "chapter_count": len(script.chapters),
            "total_scenes": len(script.scenes),
            "total_words": max(total_words, 1),
            "estimated_narration_s": max(narration_s, 1.0),
            "estimated_final_s": max(narration_s + old.assembly_overhead_s, 60.0),
        }
    )
    drift = [
        (name, getattr(old, name), getattr(new, name))
        for name in (
            "chapter_count",
            "total_scenes",
            "total_words",
            "estimated_narration_s",
            "estimated_final_s",
        )
        if getattr(old, name) != getattr(new, name)
    ]
    return new, drift


def story_parts(path: Path) -> StoryParts | None:
    """The parts under a story root, found by their manifests, or None for a
    bundle (a folder holding a `script.json`).

    Never by folder name (`mnp_core.models.parts.find_parts`): Explorer's
    "part_01 - Copy" was validated as a third part, and under `--renumber`
    its scene-id map overwrote the real part one's.
    """
    path = Path(path)
    if (path / "script.json").is_file():
        return None
    return find_parts(path)


def part_bundles(path: Path) -> list[Path]:
    """The part bundles under a story root, in part order, or empty for a bundle.

    Pointing `validate` at a multi-part story root is the natural thing to
    type, and it used to fail with a missing-`script.json` error that said
    nothing about parts. Raises `BundleError` when the parts conflict — two
    bundles claiming one part, parts of two stories — rather than choose.
    """
    found = story_parts(path)
    if found is None:
        return []
    found.check()
    return found.folders


def _manifest_or_none(path: Path) -> BundleManifest | None:
    try:
        return BundleManifest.model_validate_json(
            (path / "bundle.json").read_text(encoding="utf-8")
        )
    except Exception:
        return None


def _scene_ids_on_disk(path: Path) -> list[str]:
    """A bundle's scene ids as its `script.json` holds them, or none."""
    try:
        data = json.loads((path / "script.json").read_text(encoding="utf-8"))
        return [
            scene["scene_id"]
            for chapter in data.get("chapters", [])
            for scene in chapter.get("scenes", [])
        ]
    except Exception:  # a broken sibling is that bundle's problem
        return []


def sibling_bundles(path: Path, manifest: BundleManifest | None = None) -> dict[int, Path]:
    """The other parts of this bundle's story on disk, by part number.

    Decided from the manifests, never the folder names: a part is a bundle
    whose `part.of` is above one, and a sibling is a bundle beside it with
    the same `part.story_id`. Inferring it from `part_` in the folder name
    missed a part validated as `.` or copied under another name, and pulled
    an unrelated story's scenes into a single-part story whose folder
    happened to start with `part_`.

    Two bundles claiming one part of the story — a backup copy left beside
    the parts — raise `BundleError`: the first found in sorted order used to
    be taken, so `backup_part_01` stood in for `part_01` in the closure check.
    """
    path = Path(path).resolve()
    manifest = manifest or _manifest_or_none(path)
    if manifest is None or manifest.part.of <= 1 or not manifest.part.story_id:
        return {}
    found = find_parts(path.parent, story_id=manifest.part.story_id)
    found.check()
    return {
        number: folder.resolve()
        for number, folder in found.parts.items()
        if folder.resolve() != path
    }


def _shared_scene_ids(scripts: list[tuple[str, list[str]]]) -> str:
    """Why these parts' scene ids are not one sequence, or ''.

    `scripts` is `(where, scene ids)` per part. A scene id twice within a
    part is a `BundleError` at load; across parts it passed, and
    `--renumber` carried it through, while every closure citing it could be
    proven by either scene.
    """
    seen: dict[str, str] = {}
    clashes: dict[str, list[str]] = {}
    for where, ids in scripts:
        for scene_id in ids:
            if scene_id in seen and seen[scene_id] != where:
                clashes.setdefault(scene_id, [seen[scene_id]]).append(where)
            else:
                seen.setdefault(scene_id, where)
    if not clashes:
        return ""
    shown = "; ".join(
        f"{sid} in {' and '.join(dict.fromkeys(places))}"
        for sid, places in list(clashes.items())[:6]
    )
    more = f"; and {len(clashes) - 6} more" if len(clashes) > 6 else ""
    return (
        f"{len(clashes)} scene id(s) appear in more than one part ({shown}{more}). A "
        "story has one scene-id sequence (PRD 3.4), so a citation of one of them "
        "could be proven by either scene: give one of each pair a new id (an "
        "insertion takes a letter suffix, 0097a) and validate again"
    )


def _check_against_siblings(path: Path, manifest: BundleManifest, own: list[str]) -> None:
    """Refuse a part sharing a scene id with another part of its story: the
    earlier parts on disk (or, where one is not, the ids this part recorded)
    and the later parts on disk."""
    siblings = sibling_bundles(path, manifest)
    scripts: list[tuple[str, list[str]]] = []
    earlier = range(1, manifest.part.number)
    if not all(n in siblings for n in earlier):
        scripts.append(
            (
                "the earlier parts, as this part recorded them",
                expand_scene_ids(manifest.part.prior_scene_ids),
            )
        )
    for number in sorted(siblings):
        folder = siblings[number]
        scripts.append((f"part {number} ({folder.name}/)", _scene_ids_on_disk(folder)))
    scripts.append((f"part {manifest.part.number} ({path.resolve().name}/)", own))
    problem = _shared_scene_ids(scripts)
    if problem:
        raise BundleError(f"{path}: {problem}")


def prior_scene_ids(path: Path, manifest: BundleManifest) -> tuple[list[str], bool]:
    """The earlier parts' scene ids, and whether they were read from the parts.

    From the earlier parts on disk when every one of them is there — their
    scripts as they stand now, so a closure citing a scene an edit removed
    from part one still fails. Otherwise from what this part recorded when it
    was last stamped (`BundlePart.prior_scene_ids`), so a part copied away
    from its siblings still validates.
    """
    earlier = range(1, manifest.part.number)
    siblings = sibling_bundles(path, manifest)
    if all(n in siblings for n in earlier):
        return [sid for n in earlier for sid in _scene_ids_on_disk(siblings[n])], True
    return expand_scene_ids(manifest.part.prior_scene_ids), False


def sibling_scene_ids(path: Path) -> list[str]:
    """Every scene in the story this bundle belongs to.

    A thread answered in part one stays answered in part two, and the scene
    proving it lives in part one's script. Checking the citation against only
    the part in hand calls every earlier closure dangling — which is exactly
    what a measured two-part run reported.

    The sibling bundles on disk, found by their manifests
    (`sibling_bundles`), and for an earlier part that is not there, the ids
    this part recorded. Returns empty for a standalone bundle, where the
    script's own scenes are the whole story anyway.
    """
    path = Path(path).resolve()
    manifest = _manifest_or_none(path)
    if manifest is None or manifest.part.of <= 1:
        return []
    siblings = sibling_bundles(path, manifest)
    siblings[manifest.part.number] = path
    ids: list[str] = []
    if any(n not in siblings for n in range(1, manifest.part.number)):
        ids += expand_scene_ids(manifest.part.prior_scene_ids)
    for number in sorted(siblings):
        ids += _scene_ids_on_disk(siblings[number])
    return list(dict.fromkeys(ids))


def run_gate_settings(path: Path, manifest: BundleManifest) -> GateSettings:
    """The settings the run that wrote this bundle gated it under.

    What a validation defaults to, so a flag given to one `validate` applies
    to that one only. Read from `quality_report.json`, which the run writes
    and a plain `validate` never rewrites; `bundle.json.gate_settings` is
    only the latest stamp's, so defaulting to it made one `validate
    --strict` stick: every later plain `validate` stamped a soft blemish
    `fail` too. A report from before the settings were recorded means the
    built-in defaults. Only with no readable report at all — a bundle copied
    without it — is the latest stamp the best evidence left.
    """
    report = Path(path) / "quality_report.json"
    if report.is_file():
        try:
            raw = json.loads(report.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, dict):
            recorded = raw.get("gate_settings")
            if isinstance(recorded, dict):
                try:
                    return GateSettings.model_validate(recorded)
                except ValueError:
                    log.warning("%s: unreadable gate_settings; using the defaults", report)
            return GateSettings()
    return manifest.gate_settings or GateSettings()


@dataclass(frozen=True)
class GateOverrides:
    """What the operator set for this validation; None keeps the run's own.

    Every field defaults to what the run that wrote the bundle gated it
    under (`run_gate_settings`), then to the built-in default. An override
    holds for the one validation it is given to.
    """

    policy: str | None = None
    max_principal: int | None = None
    duration_tolerance: float | None = None
    #: An explicit banned-phrases list; refused if it is not a file.
    banned_phrases: Path | None = None
    #: The protected-names list, already loaded. None: discover one, and run
    #: without the name gate — reported, never passed — if none is found.
    protected_names: ProtectedNames | None = None


def recorded_phrases(
    recorded: GateSettings, *, folder: Path | None = None
) -> tuple[Path | None, tuple[str, ...], str | None]:
    """The banned-phrases list a bundle was stamped with, if it is here.

    Returns `(path, phrases, note)`: the list to check and where it was read
    (None for the packaged list), and a note when the recorded list could not
    be honoured, so the packaged one was checked instead.

    A bundle records the list by content hash and by the path as typed when
    that was relative, else its file name — never an absolute path (NFR12,
    `bundle.recorded_list_path`). A recorded relative path is looked for
    first under the working directory, which a relative `--banned-phrases`
    or a preset's `quality.banned_phrases_file` is read from — so a plain
    `validate` from where `generate --banned-phrases config/lists/house.txt`
    ran finds it; then the file name in the working directory, beside the
    bundle and at its story root, where a list may have been copied with
    it. One is used only when its phrases hash to the recorded content, so
    a different list that shares the name never stands in for the run's. A
    bundle from before the hash was recorded holds the resolved path, used
    as before when it is still a file.
    """
    name = recorded.banned_phrases_file
    if not name:
        return None, load_banned_phrases(None), None
    if not recorded.banned_phrases_sha256:
        legacy = Path(name)
        if legacy.is_file():
            return legacy, load_banned_phrases(legacy), None
        return (
            None,
            load_banned_phrases(None),
            (
                f"banned_phrases: the list this bundle was stamped with ({name}) is not "
                "here, so the packaged list was checked instead; pass --banned-phrases "
                "to choose"
            ),
        )
    wanted = recorded.banned_phrases_sha256
    base = file_name(name)
    candidates: list[Path] = []
    typed = relative_parts(name)
    if typed and len(typed) > 1:
        candidates.append(Path.cwd().joinpath(*typed))
    places = [Path.cwd()]
    if folder is not None:
        places += [Path(folder), Path(folder).parent]
    candidates += [place / base for place in places]
    differs = False
    for candidate in dict.fromkeys(candidates):
        if not candidate.is_file():
            continue
        try:
            phrases = load_banned_phrases(candidate)
        except (OSError, UnicodeDecodeError, ConfigError):
            continue
        if phrases_digest(phrases) == wanted:
            return candidate, phrases, None
        differs = True
    why = (
        f"the {base} here holds a different list"
        if differs
        else f"no {base} is in the working directory or beside the bundle"
        + (f", and no {name} under the working directory" if name != base else "")
    )
    return (
        None,
        load_banned_phrases(None),
        (
            f"banned_phrases: the list this bundle was stamped with ({name}, "
            f"{wanted[:19]}...) is not on this machine ({why}), so the packaged list "
            "was checked instead; pass --banned-phrases to choose"
        ),
    )


def resolve_gates(
    manifest: BundleManifest,
    overrides: GateOverrides | None = None,
    *,
    recorded: GateSettings | None = None,
    folder: Path | None = None,
) -> tuple[GateConfig, str, GateSettings, list[str]]:
    """The gate config and policy for this bundle, and the settings to record.

    Returns `(config, policy, settings, notes)`; `notes` name a recorded
    setting that could not be honoured here — the run's banned-phrases list,
    not on this machine with the content it was stamped with — which the
    report lists as not checked. `recorded` is the run's settings
    (`run_gate_settings`); without it, the manifest's. `folder` is the
    bundle's, where a list may have travelled with it (`recorded_phrases`).
    """
    overrides = overrides or GateOverrides()
    recorded = recorded or manifest.gate_settings or GateSettings()
    notes: list[str] = []

    if overrides.banned_phrases is not None:
        phrases = load_banned_phrases(overrides.banned_phrases)
        phrases_file: Path | None = Path(overrides.banned_phrases)
    else:
        found, phrases, note = recorded_phrases(recorded, folder=folder)
        if note:
            notes.append(note)
        # Recorded again as the run recorded it, never as the place it was
        # found here — which is absolute, and would keep only its name.
        phrases_file = Path(recorded.banned_phrases_file or "") if found else None

    names = overrides.protected_names
    if names is None:
        names = ProtectedNames.load(None, required=False)

    policy = overrides.policy or recorded.policy or "regenerate"
    config = GateConfig(
        banned_phrases=phrases,
        protected_names=names.as_tuple(),
        allowed_names=names.allowlist,
        duration_tolerance=(
            overrides.duration_tolerance
            if overrides.duration_tolerance is not None
            else recorded.duration_tolerance
        ),
        max_principal=(
            overrides.max_principal
            if overrides.max_principal is not None
            else recorded.max_principal
        ),
        max_recurring=recorded.max_recurring,
        max_minor=recorded.max_minor,
    )
    settings = gate_settings_for(config, policy=policy, banned_phrases_file=phrases_file)
    return config, policy, settings, notes


def validate_story(path: Path, **kwargs) -> list[tuple[Path, ValidationResult]]:
    """Validate a bundle, or every part of a multi-part story, in order.

    `--renumber` on a story root renumbers across the story: one scene-id
    sequence runs through every part (PRD 3.4), so part two continues from
    part one's last id rather than restarting at 0001, and every part's
    continuity is re-pointed through the one mapping.

    The parts are the bundles whose manifests say so (`story_parts`), and a
    conflict among them — one part claimed twice — is refused before
    anything is read. **Every part is checked before any is written:** a
    story root used to re-stamp part one and then fail on part two, and the
    output showed only the error. A scene id shared by two parts is refused
    as a duplicate within one is.
    """
    parts = part_bundles(path)
    if not parts:
        return [(Path(path), validate_bundle(path, **kwargs))]
    write = kwargs.pop("write", True)
    renumber = kwargs.pop("renumber", False)
    validator = kwargs.get("validator", "mnp-story")

    loaded = [_load_for_repair(b) for b in parts]
    problem = _shared_scene_ids(
        [
            (
                f"part {manifest.part.number} ({bundle.resolve().name}/)",
                [s.scene_id for s in script.scenes],
            )
            for bundle, (manifest, script, _) in zip(parts, loaded, strict=True)
        ]
    )
    if problem:
        raise BundleError(f"{path}: {problem}")

    if renumber:
        outcomes = _renumber_story(Path(path), parts, loaded, **kwargs)
    else:
        outcomes = [(b, validate_bundle(b, write=False, **kwargs)) for b in parts]
    if write:
        _commit_all(outcomes, validator=validator)
    return outcomes


def _commit_all(outcomes: list[tuple[Path, ValidationResult]], *, validator: str) -> None:
    """Re-stamp every checked part, saying which were written if one fails."""
    written: list[str] = []
    for bundle, result in outcomes:
        try:
            commit_validation(bundle, result, validator=validator)
        except OSError as exc:
            raise BundleError(
                f"{bundle}: could not be re-stamped ({exc}). Every part was checked "
                "first; re-stamped before this one: "
                + (", ".join(written) if written else "none")
            ) from exc
        written.append(f"{Path(bundle).resolve().name}/")


def _renumber_story(
    root: Path, bundles: list[Path], loaded: list, **kwargs
) -> list[tuple[Path, ValidationResult]]:
    """Renumber every part of a story as one sequence, and check each; the
    caller writes them once every part has passed."""
    index = root / STORY_INDEX
    if index.is_file():
        try:
            parts = json.loads(index.read_text(encoding="utf-8")).get("parts") or []
        except Exception:
            parts = []
        pending = [
            str(p.get("number"))
            for p in parts
            if isinstance(p, dict) and p.get("status", "written") != "written"
        ]
        if pending:
            raise ConfigError(
                f"--renumber refused: part(s) {', '.join(pending)} of {root} are not "
                "written yet, and a later `generate --resume` numbers them from the "
                "run's checkpoint, which renumbering here would collide with. "
                "Renumber once every part is written."
            )

    # Every part loads, and is checked, before any is written: a story
    # renumbered halfway is worse than one not renumbered at all.
    story_ids = {m.part.story_id for m, _, _ in loaded}
    if len(story_ids) != 1:
        raise ConfigError(
            f"--renumber refused: the bundles under {root} do not all belong to one "
            f"story ({sorted(story_ids)})"
        )
    mapping: dict[str, str] = {}
    renumbered: list[Script] = []
    next_number = 1
    for _, script, _ in loaded:
        fresh, part_map = renumber_scenes(script, start=next_number)
        next_number += len(part_map)
        mapping.update(part_map)
        renumbered.append(fresh)

    every = [s.scene_id for script in renumbered for s in script.scenes]
    out = []
    for number, bundle in enumerate(bundles):
        earlier = [s.scene_id for script in renumbered[:number] for s in script.scenes]
        out.append(
            (
                bundle,
                validate_bundle(
                    bundle,
                    write=False,
                    renumber_map=mapping,
                    story_scene_ids=every,
                    prior_ids=earlier,
                    **kwargs,
                ),
            )
        )
    return out


def validate_bundle(
    path: Path,
    *,
    gate_config: GateConfig | None = None,
    overrides: GateOverrides | None = None,
    validator: str = "mnp-story",
    write: bool = True,
    gate_policy: str | None = None,
    renumber: bool = False,
    renumber_map: dict[str, str] | None = None,
    story_scene_ids: list[str] | None = None,
    prior_ids: list[str] | None = None,
) -> ValidationResult:
    """Re-run the gates on a bundle, recompute its hashes, and re-stamp it.

    Raises `BundleError` if the bundle cannot be loaded at all — a script that
    no longer satisfies the contract is not something to re-stamp, because
    `mnp-produce` would reject it on the next line anyway and the operator
    needs the schema error, not a verdict.

    The gates run under the settings the run that wrote the bundle used
    (`run_gate_settings`), `overrides` taking precedence for this validation
    only (`resolve_gates`). An explicit `gate_config` replaces the resolution
    outright; `gate_policy` then defaults to the run's.

    `renumber` renumbers this bundle's scenes from 0001, and is refused for
    one part of a multi-part story: its ids continue the earlier parts', and
    its continuity cites them. `validate_story` renumbers a whole story and
    passes the story-wide `renumber_map`, `story_scene_ids` and the earlier
    parts' renumbered `prior_ids` here.
    """
    path = Path(path)
    manifest, script, on_disk_plan = _load_for_repair(path)
    sidecars = load_sidecars(path)

    if sidecars.unreadable:
        raise BundleError(
            f"{path}: story-side files exist but do not parse — "
            + "; ".join(sidecars.unreadable)
        )

    if renumber and renumber_map is None:
        if not manifest.part.is_only:
            raise ConfigError(
                f"--renumber refused on {path.resolve().name}: it is part "
                f"{manifest.part.number} of {manifest.part.of}, and a story has one "
                "scene-id sequence (PRD 3.4) — renumbering one part alone would "
                "restart it at 0001, clash with the other parts, and leave their "
                "continuity citing the old ids. Run `mnp-story validate "
                f"{path.resolve().parent} --renumber` to renumber every part together."
            )
        _, renumber_map = renumber_scenes(script)

    # Before the plan is re-derived and the hashes recomputed, so both
    # describe the script that will actually be written; and before the
    # gates, so they judge the renumbered ids and the re-pointed citations.
    renumbered: dict[str, str] = {}
    relinked: dict[str, int] = {}
    cleared: list[str] = []
    if renumber_map is not None:
        script = apply_renumbering(script, renumber_map)
        mine = {s.scene_id for s in script.scenes}
        renumbered = {
            old: new for old, new in renumber_map.items() if old != new and new in mine
        }
        if sidecars.ledger is not None:
            sidecars.ledger, count, cleared = renumber_ledger(sidecars.ledger, renumber_map)
            relinked["continuity.json"] = count

    old_plan = on_disk_plan or script.plan.model_dump(mode="json")
    plan, _ = rederive_plan(script)
    script = script.model_copy(update={"plan": plan})
    plan_drift = [
        (name, old_plan.get(name), getattr(plan, name))
        for name in _DRIFT_FIELDS
        if old_plan.get(name) != getattr(plan, name)
    ]

    run_settings = run_gate_settings(path, manifest)
    if gate_config is not None:
        recorded = run_settings
        policy = gate_policy or recorded.policy or "regenerate"
        settings = gate_settings_for(
            gate_config,
            policy=policy,
            banned_phrases_file=(
                Path(recorded.banned_phrases_file) if recorded.banned_phrases_file else None
            ),
        )
        config, notes = gate_config, []
    else:
        if gate_policy is not None:
            overrides = dataclasses.replace(overrides or GateOverrides(), policy=gate_policy)
        config, policy, settings, notes = resolve_gates(
            manifest, overrides, recorded=run_settings, folder=path
        )

    # An earlier part copied without `.work/` is scoped by the arcs in its
    # script; otherwise it would be judged against the whole outline, every
    # later question due and the final tier owed. Only then: a single or
    # final part answers to the whole outline, and scoping it by its script
    # let a story whose last arc was deleted by hand validate clean.
    scoped_by_script = not manifest.part.is_last and not sidecars.plans
    inputs = build_gate_inputs(
        bible=sidecars.bible,
        outline=sidecars.outline,
        ledger=sidecars.ledger,
        plans=sidecars.plans,
        arcs_in_scope=(
            tuple(dict.fromkeys(c.arc_id for c in script.chapters if c.arc_id))
            if scoped_by_script
            else ()
        ),
    )
    # The manifest knows where the part sits even without an outline.
    inputs.story_continues = inputs.story_continues or not manifest.part.is_last

    own = [s.scene_id for s in script.scenes]
    if prior_ids is None and not manifest.part.is_only:
        # A part validated on its own; `validate_story` checks the whole
        # story's sequence before it calls here with `prior_ids`.
        _check_against_siblings(path, manifest, own)
    if prior_ids is None:
        prior, _ = prior_scene_ids(path, manifest) if not manifest.part.is_only else ([], True)
    else:
        prior = list(prior_ids)
    if story_scene_ids is None:
        # Earlier and later parts, so a thread closed in an earlier video
        # still counts. Empty for a single-part story: its own scenes are the
        # whole story.
        story_scene_ids = (
            list(dict.fromkeys([*prior, *sibling_scene_ids(path), *own]))
            if not manifest.part.is_only
            else []
        )
    report = run_gates(
        script,
        config,
        story_scene_ids=story_scene_ids,
        **inputs.as_kwargs(),
    )

    hashes = compute_hashes(script)
    old = manifest.hashes
    changed_scenes = [
        scene_id
        for scene_id, digest in hashes.scenes.items()
        if old.scenes.get(scene_id) != digest
    ]
    split = bool(old.audio) and bool(old.images)
    if split:
        changed_audio = [
            sid for sid, digest in hashes.audio.items() if old.audio.get(sid) != digest
        ]
        changed_images = [
            sid for sid, digest in hashes.images.items() if old.images.get(sid) != digest
        ]
    else:
        # A manifest from before the split cannot say which half moved.
        changed_audio, changed_images = list(changed_scenes), list(changed_scenes)
    changed_variants = [
        f"{character_id}/{variant_id}"
        for character_id, variants in hashes.characters.items()
        for variant_id, digest in variants.items()
        if old.characters.get(character_id, {}).get(variant_id) != digest
    ]

    result = ValidationResult(
        manifest=manifest,
        script=script,
        gates=report,
        inputs=inputs,
        sidecars=sidecars,
        changed_scenes=changed_scenes,
        changed_audio=changed_audio,
        changed_images=changed_images,
        hashes_split=split,
        added_scenes=[sid for sid in hashes.scenes if sid not in old.scenes],
        removed_scenes=[sid for sid in old.scenes if sid not in hashes.scenes],
        changed_variants=changed_variants,
        plan_drift=plan_drift,
        gate_policy=policy,
        gate_settings=settings,
        settings_notes=notes,
        renumbered=renumbered,
        relinked=relinked,
        cleared_citations=cleared,
        style_changed=old.style != hashes.style,
        prior_scene_ids=prior,
        variant_notes=variant_notes(script),
        cast_promotable=promotable(script, config),
        hashes=hashes,
        renumber_map=renumber_map,
    )

    if write:
        commit_validation(path, result, validator=validator)

    return result


def commit_validation(path: Path, result: ValidationResult, *, validator: str) -> None:
    """Re-stamp `path` with a result `validate_bundle(write=False)` returned."""
    _restamp(
        Path(path),
        result,
        hashes=result.hashes if result.hashes is not None else compute_hashes(result.script),
        validator=validator,
        renumber_map=result.renumber_map,
    )
    result.written = True


#: Plan fields `validate` re-derives and reports drift in.
_DRIFT_FIELDS = (
    "chapter_count",
    "total_scenes",
    "total_words",
    "estimated_narration_s",
    "estimated_final_s",
)


def _restamp(
    path: Path,
    result: ValidationResult,
    *,
    hashes,
    validator: str,
    renumber_map: dict[str, str] | None = None,
) -> None:
    """Write the re-derived script and the refreshed manifest, in that order.

    `validated_at` is read after the script is on disk, not before. The
    staleness check falls back to comparing `script.json`'s mtime against
    it, so a timestamp taken first would make every validation produce a
    bundle that looks edited-since. The manifest is sealed last
    (`seal_manifest`), so a copy of the bundle is judged by content.

    Renumbering re-points every citation in the same restamp: the ledger's
    closures and the audit findings, in `.work/` and in the run's report.
    """
    script = result.script
    _write_json(path / "script.json", script.model_dump(mode="json", exclude_none=True))
    _write_text(path / "transcript.txt", render_transcript(script))
    if renumber_map is not None:
        _relink_files(path, result, renumber_map)
    _write_json(
        path / "validation_report.json",
        {
            "validated_at": datetime.now(UTC).isoformat(),
            "validator": validator,
            "verdict": result.verdict,
            "gates": gate_payload(result.gates),
            "gates_not_run": result.not_checked,
            "gate_settings": result.gate_settings.model_dump(mode="json"),
            "changed_scenes": result.changed_scenes,
            "changed_audio": result.changed_audio,
            "changed_images": result.changed_images,
            "added_scenes": result.added_scenes,
            "removed_scenes": result.removed_scenes,
            "changed_variants": result.changed_variants,
            "renumbered": result.renumbered,
            "relinked": result.relinked,
            "cleared_citations": result.cleared_citations,
            "variant_notes": result.variant_notes,
            # Reported, never applied: gate 10's promotions on this bundle's
            # own counts (PRD 6.8, 8.2). Never in the verdict.
            "cast_promotable": [p.model_dump(mode="json") for p in result.cast_promotable],
            "plan_drift": [
                {"field": f, "was": was, "now": now} for f, was, now in result.plan_drift
            ],
        },
    )

    now = datetime.now(UTC)
    part = result.manifest.part
    if not part.is_only:
        part = part.model_copy(
            update={"prior_scene_ids": compress_scene_ids(result.prior_scene_ids)}
        )
    manifest = result.manifest.model_copy(
        update={
            "validated_at": now,
            "validator": validator,
            "part": part,
            "gates": result.manifest.gates.model_copy(update={"quality": result.verdict}),
            "plan": result.manifest.plan.model_copy(
                update={
                    "chapter_count": script.plan.chapter_count,
                    "total_scenes": script.plan.total_scenes,
                    "total_words": script.plan.total_words,
                    "estimated_narration_s": script.plan.estimated_narration_s,
                    "estimated_final_s": script.plan.estimated_final_s,
                }
            ),
            "hashes": hashes,
            "gate_settings": result.gate_settings,
        }
    )
    manifest = seal_manifest(manifest)
    _write_json(path / "bundle.json", manifest.model_dump(mode="json"))
    result.manifest = manifest


def _relink_files(path: Path, result: ValidationResult, mapping: dict[str, str]) -> None:
    """Write the renumbered citations: continuity, audit findings, the run's report."""
    if result.sidecars.ledger is not None and (path / "continuity.json").is_file():
        _write_json(path / "continuity.json", continuity_document(result.sidecars.ledger))

    audits = 0
    for audit_file in sorted((path / ".work").glob("*.audit.json")):
        try:
            data = json.loads(audit_file.read_text(encoding="utf-8"))
        except Exception:
            continue  # not ours to repair; the audit is provenance
        audits += _relink_findings(data.get("contradictions"), mapping)
        _write_json(audit_file, data)
    result.relinked[".work/*.audit.json"] = audits

    quality = path / "quality_report.json"
    if quality.is_file():
        try:
            data = json.loads(quality.read_text(encoding="utf-8"))
        except Exception:
            return
        # The reconciliation audit's unresolved findings cite scenes too
        # (PRD 6.9); null for a story written one chapter at a time.
        reconciliation = data.get("reconciliation")
        result.relinked["quality_report.json"] = (
            _relink_findings(data.get("unresolved_contradictions"), mapping)
            + _relink_findings(data.get("minor_contradictions"), mapping)
            + _relink_findings(
                reconciliation.get("unresolved") if isinstance(reconciliation, dict) else None,
                mapping,
            )
        )
        _write_json(quality, data)


def _relink_findings(findings, mapping: dict[str, str]) -> int:
    count = 0
    for finding in findings if isinstance(findings, list) else []:
        if isinstance(finding, dict) and isinstance(finding.get("scene_id"), str):
            fresh = _relink(finding["scene_id"], mapping)
            if fresh != finding["scene_id"]:
                finding["scene_id"] = fresh
                count += 1
    return count


def _write_json(target: Path, payload: object) -> None:
    _write_text(target, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def _write_text(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    # Through a temporary file no link can sit at — a bundle validated from
    # the web may hold a planted `script.json.part` — moved over the target
    # and retried while a reader (mnp-web) holds it open on Windows.
    write_file(target, text)


__all__ = [
    "GateOverrides",
    "Sidecars",
    "ValidationResult",
    "commit_validation",
    "load_sidecars",
    "part_bundles",
    "rederive_plan",
    "resolve_gates",
    "sibling_bundles",
    "story_parts",
    "validate_bundle",
    "validate_story",
]
