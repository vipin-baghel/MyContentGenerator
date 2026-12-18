"""What a folder's checkpoint holds: `mnp-story show --what checkpoint`. PRD 12.7.

mnp-web cannot parse `.work/story_state.json` — it is the story side's
internal, versioned resume state — so it used to guess from file times whose
checkpoint a folder held (an `outline`'s own, or a later run's) and whether a
finished-looking story had a run left to resume. A copy that does not keep
times (`cp -r`, a zip, some sync tools) made every guess wrong at once. This
reads the checkpoint itself and says, from what it holds:

* **whose it is** (`kind`): an outline's, agreed for the blueprint and the arc
  outline only, or a prose run's; what it was agreed for (`agreed`);
* **what it holds** (`holds`, `parts`): the passes, the chapters written, the
  parts gated and delivered, a `--force` cleanup still owed;
* **what it would take to continue** (`resume`, `continuation`): what a
  `generate --resume` within its agreement buys, and the next step beyond it,
  counted as the run counts them (`runner.work_left`, `agreement_gap`);
* **how to ask for that exactly** (`resume_flags`): the settings its identity
  records, as the flags a resume must be given;
* **whether the folder agrees with it** (`folder`): each part's bundle
  compared with the checkpoint's chapters as a bundle carries them and with
  what it would write outside them (title, style, cast and looks), the
  outline files with its blueprint and outline, and its own `updated_at`
  against the bundles' `generated_at` — times written inside the files, which
  a copy carries, never the files' own;
* **whether anything is writing the story now** (`lock`): the writer lock's
  `probe` (`mnp_core.infra.lock`) — `held`, and the holder's `pid`,
  `command` and `since` — so a caller refuses a second writer before it
  starts one, rather than learning it from the refusal.

Read-only and free. A folder with no checkpoint answers `exists: false`; one
that will not read answers `readable: false` with the `problem`. Every key is
always present, null or empty where it does not apply, so a reader reads one
shape.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from mnp_core.infra.errors import MnpError
from mnp_core.infra.lock import probe as probe_lock
from mnp_core.models.bundle import BundleManifest, describe_error, read_manifest
from mnp_core.models.parts import find_parts

from mnp_story.duration import DurationPlan
from mnp_story.models import Outline, StoryBible
from mnp_story.runner import Part, StoryRunner, agreement_gap, work_left
from mnp_story.state import (
    READABLE_VERSIONS,
    STATE_FILE,
    Agreement,
    StoryState,
    assumed_usd_of,
    recorded_shape,
)

#: The keys every answer carries, with what they hold when nothing applies.
EMPTY: dict[str, object] = {
    "path": None,
    "exists": False,
    "readable": False,
    "problem": None,
    "state_version": None,
    "updated_at": None,
    "stage": None,
    "kind": None,
    "agreed": None,
    "holds": None,
    "parts": [],
    "spend": None,
    "identity": None,
    "resume_flags": None,
    "models": {},
    "write_mode": None,
    "resume": None,
    "continuation": None,
    "folder": None,
    "regenerated": [],
    "lock": None,
}


def story_root(folder: Path) -> Path:
    """Where a story's checkpoint lives: the folder, or for one part of a
    story in parts (by its manifest, never its name) the story's root."""
    folder = Path(folder)
    if (folder / "bundle.json").is_file():
        try:
            manifest = read_manifest(folder, program="mnp-story")
        except MnpError:
            return folder
        if manifest.part.of > 1:
            return folder.parent
    return folder


def describe_checkpoint(folder: Path) -> dict:
    """The checkpoint that governs `folder`, as `show --what checkpoint` reports it."""
    root = story_root(folder)
    path = root / ".work" / STATE_FILE
    out = {**EMPTY, "path": str(path), "exists": path.is_file()}
    # Whether a writer holds the story now, and who — answered with or
    # without a checkpoint, since a new run's folder has none yet. Read-only:
    # a probe creates nothing and takes the lock for an instant at most.
    out["lock"] = probe_lock(folder)
    if not out["exists"]:
        return out
    try:
        state = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        out["problem"] = f"it cannot be read: {describe_error(exc)}"
        return out
    if state.state_version not in READABLE_VERSIONS:
        out["state_version"] = state.state_version
        out["problem"] = (
            f"it was written by state version {state.state_version}; this build "
            f"reads {', '.join(map(str, READABLE_VERSIONS))}"
        )
        return out

    agreed = state.agreed
    costs = state.costs or {}
    out.update(
        readable=True,
        state_version=state.state_version,
        updated_at=state.updated_at.isoformat() if state.updated_at else None,
        stage=state.stage,
        kind=agreed.scope if agreed is not None else "unknown",
        agreed=agreed.as_json() if agreed is not None else None,
        spend={
            "spent_usd": round(float(costs.get("total_usd", 0.0)), 4),
            "calls": int(costs.get("calls", 0)),
            "failed_calls": int(costs.get("failed_calls", 0)),
            "unknown_cost_calls": int(costs.get("unknown_cost_calls", 0)),
            # The price assumed for those calls, which a resume's ceiling
            # counts (in a checkpoint from before it was kept, those calls at
            # the measured average: `assumed_usd_of`).
            "assumed_usd": round(assumed_usd_of(costs), 4),
        },
        identity=dict(state.identity) or None,
        models=dict(state.models),
        write_mode=(
            "parallel" if state.arc_ledgers else "sequential" if state.chapters else None
        ),
        regenerated=[r.model_dump(mode="json") for r in state.regenerated],
    )
    shape = recorded_shape(state.identity)
    parts = _parts(state, shape.plan if shape else None, shape.arcs_range if shape else None)
    delivered = {p.number for p in parts if p.number in state.parts_gated and p.is_written}
    out["holds"] = {
        "blueprint": state.bible is not None,
        "title": state.bible.title if state.bible is not None else None,
        "outline": state.outline is not None,
        "arcs": len(state.outline.arcs) if state.outline is not None else 0,
        "story_chapters": state.outline.total_chapters if state.outline is not None else 0,
        "chapter_plans": len(state.plans),
        "chapters_written": [c.chapter_id for c in state.chapters],
        "held_passes": state.held_passes,
        "parts_gated": {str(n): v for n, v in sorted(state.parts_gated.items())},
        "parts_delivered": sorted(delivered),
        "force_cleanup": list(state.force_cleanup) if state.force_cleanup is not None else None,
        "compactions": state.compactions,
    }
    folder_report, bundles = _folder(root, state, parts, shape)
    out["folder"] = folder_report
    through = agreed.through_part if agreed is not None else None
    out["parts"] = [
        {
            "number": p.number,
            "arcs": p.arc_ids,
            "chapters": [pl.chapter_id for pl in p.plans],
            "written": [c.chapter_id for c in p.chapters],
            "status": _status(p),
            "gated": state.parts_gated.get(p.number) if p.number in state.parts_gated else None,
            "delivered": p.number in delivered,
            "agreed": agreed is not None
            and agreed.scope == "prose"
            and (through is None or p.number <= through),
        }
        for p in parts
    ]
    if shape is None:
        out["problem"] = (
            "its run's settings are not recorded in a form this build reads (an earlier "
            "build wrote it), so what a resume would buy cannot be counted"
            if state.bible is not None or state.chapters
            else None
        )
        return out

    out["resume_flags"] = _resume_flags(state, shape)
    out["resume"], out["continuation"] = _resume(state, shape, parts, delivered, bundles)
    return out


def _parts(
    state: StoryState, plan: DurationPlan | None, arcs_range: tuple[int, int] | None
) -> list[Part]:
    """The story's parts with their plans and chapters, or none while there
    is no outline (or no plan to split it by)."""
    if state.outline is None or plan is None or arcs_range is None:
        return []
    runner = StoryRunner(
        provider=None,  # type: ignore[arg-type]  # never called
        plan=plan,
        arcs_range=arcs_range,
        chapter_workers=2 if state.arc_ledgers else 1,
    )
    try:
        return runner.parts_of(state)
    except ValueError:
        return []


def _status(part: Part) -> str:
    """As `story.json` says it: `written`, `partial` or `planned`."""
    if part.is_written:
        return "written"
    return "partial" if part.chapters else "planned"


def _folder(
    root: Path, state: StoryState, parts: list[Part], shape
) -> tuple[dict, dict[int, dict]]:
    """Whether the folder agrees with the checkpoint: each written part's
    bundle, the outline files, and which is newer by the times written inside
    them. Returns the report and its bundle entries by part number."""
    bundles: list[dict] = []
    folders: dict[int, Path] = {}
    problem = None
    if len(parts) == 1:
        folders = {1: root}
    elif parts:
        found = find_parts(root)
        folders = dict(found.parts)
        if found.conflicts:
            problem = "; ".join(found.conflicts)
    runner = None
    if parts and shape is not None:
        runner = StoryRunner(
            provider=None,  # type: ignore[arg-type]  # never called
            plan=shape.plan,
            arcs_range=shape.arcs_range,
            chapter_workers=2 if state.arc_ledgers else 1,
        )
    stamps: list[datetime] = []
    for part in parts:
        where = folders.get(part.number)
        present = where is not None and (where / "script.json").is_file()
        if not present and not part.chapters:
            continue
        entry: dict = {
            "part": part.number,
            "bundle": str(where) if where is not None else None,
            "present": present,
            "matches_checkpoint": None,
            "edited_chapters": [],
            # Hand edits outside the chapters — the title, the style, a
            # character or a look — which a rewrite from the checkpoint
            # would revert as surely as a chapter's (`edited_fields`).
            "edited_fields": [],
            "problem": None,
        }
        if present and where is not None:
            manifest = _manifest(where)
            if manifest is None:
                entry["problem"] = "its bundle.json does not read"
            else:
                stamps.append(manifest.generated_at)
            if runner is not None and state.bible is not None and state.outline is not None:
                try:
                    changed = runner.edited_chapters(state, parts, part, where / "script.json")
                    fields = runner.edited_fields(state, parts, part, where / "script.json")
                except (OSError, ValueError) as exc:
                    entry["problem"] = f"its script.json does not load: {describe_error(exc)}"
                else:
                    entry["edited_chapters"] = changed
                    entry["edited_fields"] = fields
                    entry["matches_checkpoint"] = not changed and not fields
        bundles.append(entry)

    delivered = [p for p in parts if p.number in state.parts_gated and p.is_written]
    newest = max(stamps) if stamps else None
    return (
        {
            "bundles": bundles,
            # Every part the checkpoint records as delivered has a bundle
            # here whose chapters are the checkpoint's.
            "consistent": all(
                any(
                    b["part"] == p.number and b["present"] and b["matches_checkpoint"]
                    for b in bundles
                )
                for p in delivered
            ),
            "newer_than_bundles": (
                state.updated_at > newest
                if state.updated_at is not None and newest is not None
                else None
            ),
            "outline_files": {
                "story_bible.json": _same_file(
                    root / "story_bible.json", state.bible, StoryBible
                ),
                "outline.json": _same_file(root / "outline.json", state.outline, Outline),
            },
            "problem": problem,
        },
        {b["part"]: b for b in bundles},
    )


def _manifest(folder: Path) -> BundleManifest | None:
    try:
        return read_manifest(folder, program="mnp-story")
    except MnpError:
        return None


def _same_file(path: Path, held, model) -> str:
    """`matches`, `differs`, `absent` or `unreadable`: a blueprint or outline
    file beside the checkpoint against the one it holds (`absent` too when it
    holds none and the file is not there)."""
    if not path.is_file():
        return "absent"
    try:
        on_disk = model.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unreadable"
    if held is None:
        return "differs"
    return (
        "matches"
        if on_disk.model_dump(mode="json") == held.model_dump(mode="json")
        else "differs"
    )


def _flag_seconds(seconds: int) -> str:
    """A duration as a flag takes it, exactly: `3h`, `90m`, or `725s`."""
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def _resume_flags(state: StoryState, shape) -> dict:
    """The settings the checkpoint's identity records, as the `generate`
    options a resume of it must be given — named as `schema --json` names
    them — and the run's own scope. `model` is the one model every held pass
    was written with, when they share one; `audit_model` the audit's, when
    it differs."""
    plan, (low, high) = shape.plan, shape.arcs_range
    agreed = state.agreed
    held = {name: state.models[name] for name in state.held_passes if name in state.models}
    shared = {m for n, m in held.items() if n != "audit"}
    model = next(iter(shared)) if len(shared) == 1 else None
    audit = held.get("audit")
    return {
        "premise": state.premise or str(state.identity.get("premise") or ""),
        "duration": _flag_seconds(plan.target_duration_s),
        "parts": plan.parts,
        "chapter_length": _flag_seconds(shape.chapter_length_s),
        "wpm": plan.words_per_minute,
        "arcs": f"{low}-{high}",
        # Only 1 or more matters (`state.check_write_mode`); 2 is the least
        # that continues a parallel run.
        "chapter_workers": 2 if state.arc_ledgers else 1,
        # The run's own scope, 0 for every part. An outline's leaves both
        # the scope and the audit to the run that buys the prose.
        "through_part": (agreed.through_part or 0) if agreed and agreed.scope == "prose" else 0,
        "no_audit": (not agreed.audit) if agreed and agreed.scope == "prose" else None,
        "model": model,
        "audit_model": audit if audit and audit != model else None,
    }


def _work(state: StoryState, shape, *, through_part: int | None, audit: bool) -> dict:
    """What `generate --resume` with this scope buys, and whether it asks."""
    kwargs = dict(through_part=through_part, run_audit=audit, run_originality=True)
    left = work_left(
        state,
        shape.plan,
        shape.arcs_range,
        chapter_workers=2 if state.arc_ledgers else 1,
        **kwargs,
    )
    gap = agreement_gap(state, shape.plan, shape.arcs_range, **kwargs)
    return {
        "through_part": through_part,
        "audit": audit,
        "work_left": left.counts(1),
        "buys_anything": left.anything,
        "needs_confirmation": bool(gap),
        "reason": gap or None,
    }


def _resume(
    state: StoryState,
    shape,
    parts: list[Part],
    delivered: set[int],
    bundles: dict[int, dict],
) -> tuple[dict, str | None]:
    """`resume` and `continuation`.

    `as_agreed` is a resume with the scope its run was confirmed for: what
    it buys, unasked (none for an outline's checkpoint, whose agreement
    covers no prose). `next` is the step beyond it: the prose, after an
    outline; the next part, after a `--through-part` run that finished its
    own. `continuation` names what `generate --resume` does here: `resume`
    an unfinished run — chapters or plans left in its scope, a `--force`
    cleanup owed, or a written part in scope the resume would still gate or
    write (`_owed`) — buy the `prose` of an outline, or buy the next `part`;
    null when there is nothing to do.
    """
    agreed = state.agreed or Agreement(scope="prose")
    if state.agreed is not None and agreed.scope == "outline":
        return (
            {
                "as_agreed": None,
                "next": _work(state, shape, through_part=None, audit=True),
            },
            "prose",
        )
    as_agreed = _work(state, shape, through_part=agreed.through_part, audit=agreed.audit)
    in_scope = [
        p for p in parts if agreed.through_part is None or p.number <= agreed.through_part
    ]
    owed = any(_owed(p, p.number in delivered, bundles.get(p.number)) for p in in_scope)
    unfinished = as_agreed["buys_anything"] or owed or state.force_cleanup is not None
    following = None
    if agreed.through_part is not None and agreed.through_part < shape.plan.parts:
        step = _work(state, shape, through_part=agreed.through_part + 1, audit=agreed.audit)
        following = step if step["buys_anything"] else None
    continuation = "resume" if unfinished else "part" if following is not None else None
    return {"as_agreed": as_agreed, "next": following}, continuation


def _owed(part: Part, delivered: bool, bundle: dict | None) -> bool:
    """Whether a resume would still gate or write this part, as the runner
    decides it: a written part gated by an earlier call is kept as it is, but
    written if its bundle is not here; one not gated is gated and written —
    unless its bundle was edited since (or no longer reads), which the resume
    keeps as delivered (`StoryRunner._keep_edited_parts`)."""
    if not part.is_written:
        return False
    present = bundle is not None and bool(bundle["present"])
    if delivered:
        return not present
    return not present or bundle["matches_checkpoint"] is True


__all__ = ["EMPTY", "describe_checkpoint", "story_root"]
