"""Pass 1h — assemble and write the story bundle. PRD sections 4.5, 5.1.

This is where story-side internals become the contract. `build_script` is the
only place that converts a `StoryBible` into `script.json`, and it is
deliberately the only place: everything `mnp-produce` will ever see passes
through this one function, so the boundary has exactly one crossing point to
audit.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.files import write_text as write_file
from mnp_core.models.bundle import (
    BUNDLE_VERSION,
    STORY_INDEX,
    BundleGates,
    BundleManifest,
    BundlePart,
    BundlePlan,
    GateSettings,
    Spend,
    StoryIndex,
    StoryIndexPart,
    compress_scene_ids,
    compute_hashes,
    seal_manifest,
)
from mnp_core.models.script import Chapter, Plan, Script, Style

from mnp_story.appearance import contract_cast, looks_report, select_looks, variant_maps
from mnp_story.duration import DurationPlan, narration_seconds
from mnp_story.gates import GateConfig, GateReport
from mnp_story.ledger import PHRASE_BAN_THRESHOLD, Ledger
from mnp_story.runner import StoryResult

log = logging.getLogger(__name__)


def build_script(
    bible,
    plan: DurationPlan,
    chapters: list[Chapter],
    *,
    bundle_id: str,
    premise: str | None = None,
    record: Ledger | None = None,
) -> Script:
    """Convert story-side state into the contract document.

    The `style` block is populated here rather than left for production to
    infer, which is what lets `mnp-produce` run without ever opening
    `story_bible.json` (PRD 4.5).

    `record` is the continuity record as this bundle's last chapter left it.
    Of the looks it holds, the ones this bundle's chapters carry — at most
    the contract's four per character, the blueprint's own v1 among them
    while it is drawn or everything fits (`appearance.select_looks`, PRD
    8.3) — become the character's variants, and every scene's
    `character_variants` is the latest carried look begun by it. With no
    record, every character has v1 alone.
    """
    selection = select_looks(chapters, bible, record)
    chapters = variant_maps(chapters, bible, record, selection=selection)
    total_words = sum(c.word_count for c in chapters)
    total_scenes = sum(len(c.scenes) for c in chapters)
    narration_s = narration_seconds(total_words, plan.words_per_minute)

    return Script(
        schema_version=1,
        bundle_id=bundle_id,
        title=bible.title,
        premise=premise,
        plan=Plan(
            target_duration_s=plan.target_duration_s,
            words_per_minute=plan.words_per_minute,
            chapter_count=len(chapters),
            total_scenes=total_scenes,
            total_words=max(total_words, 1),
            estimated_narration_s=max(narration_s, 1.0),
            assembly_overhead_s=plan.assembly_overhead_s,
            estimated_final_s=max(narration_s + plan.assembly_overhead_s, 60.0),
        ),
        style=Style(
            visual_identity=bible.world.visual_identity,
            genre_tags=[],
            narration_voice=bible.narration_voice,
        ),
        characters=contract_cast(bible, record, chapters, selection=selection),
        chapters=chapters,
    )


def render_transcript(script: Script) -> str:
    """The human review artifact. Chapter headings and narration, nothing else.

    Reading 27,000 words inside JSON escapes is miserable, and the review step
    is the entire point of the boundary.
    """
    blocks: list[str] = [script.title, "=" * len(script.title), ""]
    for chapter in script.chapters:
        heading = f"{chapter.chapter_id.replace('_', ' ').upper()} — {chapter.title}"
        blocks += [heading, "-" * len(heading), ""]
        blocks += [s.narration for s in chapter.scenes]
        if chapter.cliffhanger:
            blocks += ["", f"[cliffhanger: {chapter.cliffhanger}]"]
        blocks.append("")
    return "\n\n".join(blocks).strip() + "\n"


def gate_stats(gate) -> dict:
    """One gate's figures as a report carries them: private ones (`_phrases`)
    dropped. For every report of a gate run, so none carries fewer."""
    return {k: v for k, v in (gate.stats or {}).items() if not k.startswith("_")}


def gate_payload(gates: GateReport | None) -> list[dict]:
    """Gate results as JSON. Private stats (`_phrases`) are dropped."""
    if gates is None:
        return []
    return [
        {
            "name": g.name,
            "severity": g.severity.value,
            "passed": g.passed,
            "stats": gate_stats(g),
            "findings": [str(f) for f in g.findings[:20]],
            # Rules the gate did not judge, and why (a sample too small for a
            # statistical rule): a pass, but not of those rules.
            "not_judged": list(g.not_judged),
        }
        for g in gates.results
    ]


def quality_report(
    result: StoryResult,
    *,
    gates: GateReport | None = None,
    gate_settings: GateSettings | None = None,
    looks: list[dict] | None = None,
) -> dict:
    """The report for one bundle. `gates` narrows it to a single part;
    `looks` is the bundle's own choice of looks (`appearance.looks_report`)."""
    gates = gates if gates is not None else result.gates
    return {
        # Under the run's policy, as `bundle.json` stamps it. Under the
        # default it was, so `--gate-failure fail` wrote a report saying
        # `pass_with_warnings` beside a manifest saying `fail`, and a reader
        # comparing the two took the run's own report for a stale one.
        "verdict": gates.verdict_under(result.gate_policy) if gates else result.gate_verdict,
        "regenerations": result.regenerations,
        # Story-wide, like `regenerations`. A measured run spent its six and
        # skipped a gate rewrite, and the only trace was a log line: from
        # the bundle, a story that ran out of repairs looked exactly like one
        # that never needed them.
        "regeneration_budget": {
            "used": result.regenerations,
            "max": result.max_regenerations,
            "exhausted": result.regenerations >= result.max_regenerations,
            "skipped": list(result.skipped_repairs),
        },
        "contradictions_found": result.contradictions_fixed,
        # Story-wide, like `warnings`. The majors a chapter was accepted
        # with, as the audit wrote them. The report used to carry only the
        # count and a warning line saying how many, so what the claim was,
        # what it contradicted and the fix the audit proposed lived only in
        # `.work/`, which a bundle is allowed to be copied without.
        "unresolved_contradictions": [
            {"chapter_id": chapter_id, **finding.model_dump(mode="json")}
            for chapter_id, report in result.audits.items()
            for finding in report.major
        ],
        # Story-wide, in the same shape: the minor findings on each chapter's
        # shipped prose. Reported, never regenerated (PRD 6.7) — and they
        # used to be reported nowhere but `.work/*.audit.json`.
        "minor_contradictions": [
            {"chapter_id": chapter_id, **finding.model_dump(mode="json")}
            for chapter_id, report in result.audits.items()
            for finding in report.minor
        ],
        # Story-wide too: the chapters whose prose, as it ships, the
        # consistency audit read. Without it an empty list above said the
        # same thing for a clean story and for one written with `--no-audit`,
        # and a reader could not tell "none found" from "none looked for".
        "audited_chapters": [
            c.chapter_id for c in result.chapters if c.chapter_id in result.audits
        ],
        "gates": gate_payload(gates),
        # Gates the run could not run — the name gate with no protected-names
        # list. Listed apart from `gates`, under the name `validate`'s report
        # uses, so neither report can read as having checked it.
        "gates_not_run": list(gates.not_run) if gates else [],
        # The settings the verdict was reached under, as `bundle.json`
        # records them for `validate` to reproduce.
        "gate_settings": (gate_settings.model_dump(mode="json") if gate_settings else None),
        # Story-wide: the cast members the cast-discipline gate moved down a
        # tier, and why (PRD 6.8 gate 10). The tier is a contract field
        # production reads — a principal gets a full reference-sheet set, a
        # recurring character a bust, a minor one none — so this is a change
        # to what gets drawn, not only to a count.
        # `displaced_by` only where a promotion displaced the member, so a
        # demotion to fit the caps reads as it always has.
        "cast_demotions": [
            d.model_dump(mode="json", exclude_none=True) for d in result.cast_demotions
        ],
        # Story-wide, likewise: the cast members moved up a tier because the
        # story keeps them on screen in a large share of its scenes (PRD 6.8
        # gate 10, 8.2) — a principal gets the full reference-sheet set and
        # consistency QA a recurring character does not.
        "cast_promotions": [p.model_dump(mode="json") for p in result.cast_promotions],
        # Story-wide: the reconciliation audit of arcs written in parallel
        # (PRD 6.9) — the arcs checked against those before them, the ones
        # not checked and why, the chapters rewritten for a contradiction and
        # the findings left unresolved. Null for a story written one chapter
        # at a time, which has nothing to reconcile: a report never implies
        # a check that did not run.
        "reconciliation": result.reconciliation,
        # Story-wide: how many times the record was compacted to fit its
        # prompt budget (PRD 6.6). `continuity.json` keeps every fact as
        # written either way; this says the later chapters were written
        # against merged summaries of the oldest.
        "compactions": result.compactions_total,
        # Story-wide: every chapter an operator had written again with
        # `mnp-story regen-chapter` (PRD 11.2), kept or discarded with why,
        # oldest first. What was known when this part's report was written.
        "regenerated": list(result.regenerated),
        # This bundle's own: each character whose looks outnumber what a
        # bundle carries (PRD 8.3), with the looks it carries and drops and
        # how many of its scenes are drawn behind the story, by how many
        # changes at most. Empty when every character's looks fit.
        "looks": list(looks or []),
        "warnings": result.warnings,
    }


def gate_settings_for(
    cfg: GateConfig, *, policy: str, banned_phrases_file: Path | str | None = None
) -> GateSettings:
    """The settings a verdict was reached under, as the bundle records them.

    `banned_phrases_file` is the list's path when one was given; None means
    the packaged list. Recorded as `recorded_list_path` gives it — a relative
    path as typed, an absolute one by its file name alone, since a bundle
    carries no absolute path (NFR12) — with the hash of the phrases the gates
    ran with (`phrases_digest`). `validate` re-uses a list only when one with
    that content is at hand (`validate.recorded_phrases`), and otherwise says
    the setting was not honoured.
    """
    named = recorded_list_path(banned_phrases_file) if banned_phrases_file else None
    return GateSettings(
        policy=policy,
        max_principal=cfg.max_principal,
        max_recurring=cfg.max_recurring,
        max_minor=cfg.max_minor,
        duration_tolerance=cfg.duration_tolerance,
        banned_phrases_file=named,
        banned_phrases_sha256=phrases_digest(cfg.banned_phrases) if named else None,
        banned_phrases=len(cfg.banned_phrases),
        protected_names=len(cfg.protected_names),
    )


#: The smallest count `continuity_document` keeps: a phrase seen once is no
#: repetition, and no ban threshold reads below it.
REPEATED = min(2, PHRASE_BAN_THRESHOLD)


def continuity_document(ledger: Ledger) -> dict:
    """The record as a bundle's `continuity.json` holds it.

    The whole record, but for the phrases counted once. `phrase_usage`
    counts every five-word run since chapter one, and nearly all of them
    occur once: about nine entries in ten of a ten-chapter part's file,
    which a four-hour part would carry past §13.1's 2 MB. Only a repeat is
    ever read — `Ledger.overused_phrases` bans what reached
    `PHRASE_BAN_THRESHOLD`, at least 2 — and only from the live record in
    the checkpoint (`.work/story_state.json`), which keeps every count,
    since the next chapter's count adds to them. Nothing reads a bundle's
    phrase table back into a run: a resume refolds the checkpoint's own
    per-chapter updates.
    """
    document = ledger.model_dump(mode="json")
    document["phrase_usage"] = {
        phrase: count for phrase, count in ledger.phrase_usage.items() if count >= REPEATED
    }
    return document


def file_name(path: Path | str) -> str:
    """The last component of `path`, split at either separator.

    A bundle written on Windows recorded `C:\\lists\\mine.txt`; read on POSIX,
    `Path` would take the whole string for the name.
    """
    return re.split(r"[\\/]", str(path).rstrip("\\/"))[-1]


def relative_parts(path: Path | str) -> tuple[str, ...] | None:
    """`path`'s components when it is relative on every system, else None.

    Read as a Windows path, which takes either separator, so `C:\\x`,
    `C:x`, `\\\\server\\x`, `\\x` and `/x` are all anchored and none is
    relative anywhere. `.` components are dropped.
    """
    windows = PureWindowsPath(str(path))
    if windows.drive or windows.root:
        return None
    parts = tuple(p for p in windows.parts if p not in ("", "."))
    return parts or None


def recorded_list_path(path: Path | str) -> str:
    """How a gate list's path is recorded in a bundle (`GateSettings`).

    A relative path as typed, with `/` separators — `config/lists/house.txt`
    — so a plain `validate` from the directory the run was started in finds
    it again (`validate.recorded_phrases`); an absolute path by its file name
    alone, since a bundle carries no absolute path (NFR12). Recorded by name
    alone, a list kept anywhere but the working directory's top was never
    found again, and every later validation degraded the verdict.
    """
    parts = relative_parts(path)
    return "/".join(parts) if parts else file_name(path)


def phrases_digest(phrases) -> str:
    """The content hash a banned-phrases list is recorded under.

    Over the phrases as loaded (`gates.load_banned_phrases`), one a line, not
    the file's bytes: a checkout that turns LF into CRLF, or a comment added,
    leaves the list the gates check unchanged, and so its hash.
    """
    return "sha256:" + hashlib.sha256("\n".join(phrases).encode("utf-8")).hexdigest()


#: What `write_bundle` writes at the top of a bundle directory. For a
#: pre-flight to say which are already there and would be overwritten
#: (`generate --dry-run`'s `replaces`); checked against a written bundle in
#: `tests/test_cli_json.py`.
BUNDLE_FILES = (
    "script.json",
    "transcript.txt",
    "story_bible.json",
    "outline.json",
    "continuity.json",
    "quality_report.json",
    "originality_report.json",
    "bundle.json",
)


def write_story(
    path: Path,
    result: StoryResult,
    plan: DurationPlan,
    *,
    premise: str,
    generator: str,
    models: dict[str, str],
    costs: CostTracker | None = None,
    gate_settings: GateSettings | None = None,
    keep_delivered: bool = True,
) -> list[Script]:
    """Write the story: one bundle per part, plus an index when there are many.

    A single-part story writes exactly what it always wrote, directly into
    `path`. Nothing about the one-video case pays for the many-video one.

    Several parts each get their own complete bundle under `path/part_NN/`,
    because a part is what `mnp-produce` renders and the bundle contract is
    the thing it reads. Keeping each part a whole bundle means production
    never learns that parts exist.

    `costs` is the run's tracker, which a resume has already folded the
    checkpoint's spend into, so what is recorded is the story's cost so far.
    It goes in `bundle.json` for one part and in `story.json` for several —
    once, because no call is attributed to a single part.

    `gate_settings` are the settings the run gated under, recorded in every
    bundle so `validate` reproduces the verdict (`GateSettings`).

    `keep_delivered=False` writes every part, delivered or not: for a
    `--force` run that has not written its story yet, whatever is in the
    folder is the earlier story's (`StoryResult.force_cleanup`), and a part
    this run gated before it stopped was kept as that story's `script.json`.
    """
    path = Path(path)
    spend = Spend.model_validate(costs.summary()) if costs is not None else None
    if not keep_delivered:
        for part in result.parts:
            part.delivered = False
    if not result.is_multipart:
        only = result.parts[0] if result.parts else None
        kept = _delivered_script(path, only, result, plan)
        if kept is not None:
            return [kept]
        return [
            write_bundle(
                path,
                result,
                plan,
                premise=premise,
                generator=generator,
                models=models,
                spend=spend,
                gate_settings=gate_settings,
            )
        ]

    story_id = _story_id(path, result)
    scripts: list[Script] = []
    # Only parts whose prose exists, all of it. `--through-part` plans the
    # whole story and buys one video at a time, so a later part is a real,
    # known plan with nothing written against it yet — and a bundle with no
    # chapters is not a bundle, it is a contract violation. A part the
    # ceiling stopped partway is `partial` until a resume finishes it.
    for part in result.parts:
        if not part.is_written:
            continue
        target = path / f"part_{part.number:02d}"
        kept = _delivered_script(target, part, result, plan, story_id=story_id)
        if kept is not None:
            scripts.append(kept)
            continue
        scripts.append(
            write_bundle(
                target,
                result,
                plan,
                premise=premise,
                generator=generator,
                models=models,
                part=part,
                story_id=story_id,
                gate_settings=gate_settings,
                # The earlier parts as they stand on disk, a kept part's hand
                # edits included, so this part validates on its own.
                prior_scene_ids=[s.scene_id for done in scripts for s in done.scenes],
            )
        )

    # Through the model in mnp_core, so what a reader of `story.json` parses
    # is what this writes, not a second description of it.
    index = StoryIndex(
        story_id=story_id,
        title=result.bible.title,
        premise=premise,
        parts=[
            StoryIndexPart(
                number=p.number,
                bundle=f"part_{p.number:02d}" if p.is_written else None,
                status=("written" if p.is_written else "partial" if p.chapters else "planned"),
                title=_part_title(result, p),
                arcs=p.arc_ids,
                chapters=(
                    [c.chapter_id for c in p.chapters]
                    if p.is_written
                    else [pl.chapter_id for pl in p.plans]
                ),
                words=p.total_words,
                gates=p.gate_verdict if p.is_written else None,
            )
            for p in result.parts
        ],
        total_words=result.total_words,
        generated_by=generator,
        generated_at=datetime.now(UTC),
        spend=spend,
    )
    _write(path / STORY_INDEX, index.model_dump(mode="json"))
    return scripts


def _story_id(path: Path, result: StoryResult) -> str:
    """The story's id: the one its delivered parts already carry, else the folder's.

    Derived from the folder on every call, a story written with `-o .` by an
    earlier build (whose parts say `story`), or one whose folder was renamed
    between `--through-part 1` and the resume, came out with two ids — and
    sibling detection and `validate --renumber` go by `part.story_id`, so its
    parts no longer saw each other. A part an earlier invocation of this run
    delivered (`Part.delivered`) is this story's, so its id is kept; a
    `--force` re-roll delivers nothing, so it takes the folder's as before.
    """
    for part in result.parts:
        if not part.delivered:
            continue
        manifest = path / f"part_{part.number:02d}" / "bundle.json"
        try:
            kept = str((json.loads(manifest.read_text(encoding="utf-8"))["part"])["story_id"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if kept.strip():
            return kept
    return path.resolve().name or "story"


def _delivered_script(
    path: Path, part, result: StoryResult, plan: DurationPlan, *, story_id: str = ""
):
    """The script of a part an earlier invocation wrote, left exactly as it is.

    `None` when there is nothing to keep — the part is new, or its bundle
    never reached the disk — and the part is written as usual. Kept whole:
    rewriting it from the checkpoint silently reverted any hand edit made
    since, and re-stamping `validated_at` told `mnp-produce` the reverted
    script had been checked. The script is read back only to report on; one
    an edit left unreadable is described from the checkpoint instead.

    Its verdict is the one its `bundle.json` carries, which `validate` keeps
    current, not the runner's re-gate of the checkpoint's copy: a part fixed
    by hand and validated failed the next `--through-part 2 --resume` with
    exit 11, and a version-1 part its bundle called a failure read as a pass.
    """
    if part is None or not part.delivered or not (path / "script.json").is_file():
        return None
    log.info("%s was written by an earlier run; left as it is", path)
    bundle_id = ""
    try:
        manifest = json.loads((path / "bundle.json").read_text(encoding="utf-8"))
        bundle_id = str(manifest.get("bundle_id") or "")
        part.recorded_verdict = str(manifest["gates"]["quality"])
        part.gates = None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # no verdict of its own to report; the re-gate stands
    try:
        return Script.model_validate_json((path / "script.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # Described, never written: the id its manifest carries — a bundle's
        # id is never rewritten — or the one it would have been given.
        if not 3 <= len(bundle_id) <= MAX_BUNDLE_ID:
            bundle_id = (
                _bundle_id(path, story_id=story_id, part_number=part.number)
                if story_id
                else _bundle_id(path)
            )
        return build_script(
            result.bible,
            plan,
            part.chapters,
            bundle_id=bundle_id,
            record=part.ledger or result.ledger,
        )


def _part_title(result: StoryResult, part) -> str:
    """Name a part after the arc it ends on — the beat it was cut at."""
    base = result.bible.title
    if not part.arcs:
        return f"{base} — Part {part.number}"
    return f"{base} — Part {part.number}: {part.arcs[-1].title}"


def write_bundle(
    path: Path,
    result: StoryResult,
    plan: DurationPlan,
    *,
    premise: str,
    generator: str,
    models: dict[str, str],
    part=None,
    story_id: str = "",
    spend: Spend | None = None,
    gate_settings: GateSettings | None = None,
    prior_scene_ids: list[str] | tuple[str, ...] = (),
    bundle_id: str = "",
) -> Script:
    """Write every file of one bundle and return the contract that was written.

    `spend` only for a single-part story; see `BundleManifest.spend`.
    `prior_scene_ids` are the earlier parts' scenes, recorded in the part so
    it validates away from its siblings (`BundlePart.prior_scene_ids`).
    `bundle_id` is the id a bundle being written again already carries,
    which is never rewritten (`rewrite_part`); otherwise it is derived.
    """
    path = Path(path)
    work = path / ".work"
    work.mkdir(parents=True, exist_ok=True)

    chapters = part.chapters if part is not None else result.chapters
    gates = part.gates if part is not None else result.gates
    plans = part.plans if part is not None else result.plans
    verdict = part.gate_verdict if part is not None else result.gate_verdict

    of = len(result.parts) if result.parts else 1
    # A part is named for its story, not its folder: every part's folder is
    # `part_NN`, so two unrelated stories' part ones shared the id `part_01`
    # — the id production seeds every image from and tells stories apart by
    # (PRD 8.7, 10.4).
    bundle_id = bundle_id or (
        _bundle_id(path, story_id=story_id, part_number=part.number)
        if part is not None and story_id and of > 1
        else _bundle_id(path)
    )
    # The record as this part left it, not as the story did. `validate` reads
    # it (`continuity.json`) to re-run the structural gates, so handing part
    # one the final ledger would show its open questions already answered and
    # pass a gate that should fail; and its looks are the part's variants, so
    # part one carries none a later part introduced.
    ledger = part.ledger if part is not None and part.ledger else result.ledger
    script = build_script(
        result.bible, plan, chapters, bundle_id=bundle_id, premise=premise, record=ledger
    )
    looks = looks_report(chapters, result.bible, ledger)
    manifest_part = BundlePart(
        number=part.number if part is not None else 1,
        of=of,
        story_id=story_id or bundle_id,
        title=_part_title(result, part) if part is not None else result.bible.title,
        prior_scene_ids=compress_scene_ids(prior_scene_ids),
    )

    generated_at = datetime.now(UTC)
    audited = result.bible_result.originality
    manifest = BundleManifest(
        bundle_version=BUNDLE_VERSION,
        bundle_id=bundle_id,
        part=manifest_part,
        generated_by=generator,
        # Both stamped below, once the files they vouch for are on disk.
        generated_at=generated_at,
        generator_models=models,
        validated_at=generated_at,
        validator=generator,
        gates=BundleGates(
            quality=verdict,
            # A skipped audit is `not_checked`, never a verdict it did not
            # reach (`--no-originality-audit`).
            originality=audited.overlap_type if audited else "not_checked",
        ),
        plan=BundlePlan(
            target_duration_s=script.plan.target_duration_s,
            words_per_minute=script.plan.words_per_minute,
            total_words=script.plan.total_words,
            chapter_count=script.plan.chapter_count,
            total_scenes=script.plan.total_scenes,
            estimated_narration_s=script.plan.estimated_narration_s,
            assembly_overhead_s=script.plan.assembly_overhead_s,
            estimated_final_s=script.plan.estimated_final_s,
        ),
        hashes=compute_hashes(script),
        spend=spend if part is None else None,
        gate_settings=gate_settings,
    )

    # Contract first, manifest last: a crash between them leaves a manifest
    # older than its script, which the ingest check catches loudly. The
    # reverse would promise hashes for a script that was never written.
    _write(path / "script.json", script.model_dump(mode="json", exclude_none=True))
    _write_text(path / "transcript.txt", render_transcript(script))
    _write(path / "story_bible.json", result.bible.model_dump(mode="json"))
    _write(path / "outline.json", result.outline.model_dump(mode="json"))
    _write(path / "continuity.json", continuity_document(ledger))
    _write(
        path / "quality_report.json",
        quality_report(result, gates=gates, gate_settings=gate_settings, looks=looks),
    )
    _write(path / "originality_report.json", originality_report(result, gate_settings))
    for plan_entry in plans:
        _write(
            work / f"{plan_entry.chapter_id}.plan.json",
            plan_entry.model_dump(mode="json"),
        )
    written = {c.chapter_id for c in chapters}
    for chapter_id, report in result.audits.items():
        if chapter_id in written:
            _write(work / f"{chapter_id}.audit.json", report.model_dump(mode="json"))

    # Written and validated in the same breath: the run just checked every
    # gate, so stamping it is honest. The stamp is taken after every file it
    # vouches for is on disk, as `validate` takes its own: taken first, a
    # write slowed past the clock's slack — a reader holding a file open on
    # Windows, a virus scan — left a fresh bundle looking edited. One moment
    # for both, so `validated_at == generated_at` still means "never
    # re-stamped since the run" to a reader choosing which report to show.
    stamp = datetime.now(UTC)
    manifest = manifest.model_copy(update={"generated_at": stamp, "validated_at": stamp})
    _write(path / "bundle.json", seal_manifest(manifest).model_dump(mode="json"))

    return script


def rewrite_part(
    folder: Path,
    result: StoryResult,
    part,
    plan: DurationPlan,
    *,
    manifest: BundleManifest,
    premise: str,
    generator: str,
    models: dict[str, str],
    costs: CostTracker | None = None,
    gate_settings: GateSettings | None = None,
    prior_scene_ids: list[str] | tuple[str, ...] = (),
) -> Script:
    """Write one part's bundle again, and leave every other part as it is.

    For `mnp-story regen-chapter` (PRD 11.2), once a chapter of `part` has
    been written again and the part re-gated: stamped as `generate` stamps
    a bundle — its gates were just run, so the verdict is honest — under
    the id and story id it already carries, which nothing rewrites. A single
    video's `bundle.json` records the story's spend, as `write_story` does;
    for a story in parts `story.json` does, and only this part's entry in
    it changes (`_update_index`). `manifest` is the bundle's own.
    """
    spend = Spend.model_validate(costs.summary()) if costs is not None else None
    single = not result.is_multipart
    script = write_bundle(
        folder,
        result,
        plan,
        premise=premise,
        generator=generator,
        models=models,
        part=None if single else part,
        story_id="" if single else manifest.part.story_id,
        spend=spend if single else None,
        gate_settings=gate_settings,
        prior_scene_ids=prior_scene_ids,
        bundle_id=manifest.bundle_id,
    )
    if not single:
        _update_index(Path(folder).parent / STORY_INDEX, part, spend)
    return script


def _update_index(path: Path, part, spend: Spend | None) -> None:
    """`story.json` with `part`'s entry as it now stands — its words, its
    verdict, its chapters — the total and the spend; every other entry kept.
    One that is absent or will not read is left alone, and said so."""
    try:
        index = StoryIndex.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("%s not updated for part %s: %s", path, part.number, exc)
        return
    entries = [
        entry.model_copy(
            update={
                "words": part.total_words,
                "gates": part.gate_verdict,
                "chapters": [c.chapter_id for c in part.chapters],
                "status": "written",
                "bundle": entry.bundle or f"part_{part.number:02d}",
            }
        )
        if entry.number == part.number
        else entry
        for entry in index.parts
    ]
    updated = index.model_copy(
        update={
            "parts": entries,
            "total_words": sum(entry.words for entry in entries),
            "spend": spend if spend is not None else index.spend,
        }
    )
    _write(path, updated.model_dump(mode="json"))


def originality_report(result: StoryResult, gate_settings: GateSettings | None) -> dict:
    """`originality_report.json`, saying so when the name gate did not run.

    The blueprint's report calls the name gate `pass` whenever nothing
    collided — including when no list was loaded (`--no-name-gate`), which
    is a check that never happened. The run's settings know how many names
    were checked; a resumed run's blueprint result does not.
    """
    report = result.bible_result.report()
    gate = report.get("name_gate")
    if (
        gate_settings is not None
        and gate_settings.protected_names == 0
        and isinstance(gate, dict)
        and not gate.get("collisions")
    ):
        gate["result"] = "not_run"
    return report


#: `Script.bundle_id`'s bound. A derived id longer than this reached the
#: Script constructor at bundle write, after every paid call.
MAX_BUNDLE_ID = next(
    m.max_length
    for m in Script.model_fields["bundle_id"].metadata
    if getattr(m, "max_length", None)
)


def _fit(stem: str, suffix: str = "", *, limit: int = MAX_BUNDLE_ID) -> str:
    """`stem + suffix` within `limit`: the stem cut and a short hash of it
    kept, so two long names that share a prefix still get different ids."""
    if len(stem) + len(suffix) <= limit:
        return stem + suffix
    digest = hashlib.sha256(stem.encode("utf-8")).hexdigest()[:8]
    return f"{stem[: limit - len(suffix) - len(digest) - 1]}_{digest}{suffix}"


def _bundle_id(path: Path, *, story_id: str = "", part_number: int | None = None) -> str:
    """The bundle id, derived from the folder — or for a part, from its story.

    The contract wants at least three characters and at most eighty, and
    this is derived from whatever the operator passed to `-o`. `-o out/x`
    used to reach the Script constructor and come back as a pydantic
    traceback, after the whole run had been paid for — the least recoverable
    moment possible for a complaint about a directory name — and so did any
    name over eighty characters. Padding and cutting are the right answer
    rather than refusing: the id is provenance, not meaning, and nothing
    downstream is worse off for `x` becoming `x_story`, or a long name
    losing its tail to a hash.

    A part's id is `<story_id>_part_NN`: its folder is always `part_NN`, so
    an id taken from the folder was the same for every story's part one.
    Only ever applied when a bundle is first written — `validate` never
    rewrites a bundle's id, so a bundle written before this keeps its own.
    """
    if part_number is not None and story_id:
        return _fit(story_id, f"_part_{part_number:02d}")
    bundle_id = path.resolve().name if not path.name else path.name
    bundle_id = bundle_id or "story"
    if len(bundle_id) < 3:
        bundle_id = f"{bundle_id}_story"
    return _fit(bundle_id)


def _write(target: Path, payload: object) -> None:
    _write_text(target, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def _write_text(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    # Through a temporary file no link can sit at, moved over the target and
    # retried while a reader (mnp-web) holds it open on Windows.
    write_file(target, text)
