"""Discover and summarise the stories under the stories root. PRD 12.5 "Library".

Read-only, and it reads the bundles themselves: the filesystem is the database
(PRD 12.4). Four shapes are recognised, as `mnp-story` leaves them:

* **bundle** — one video: `bundle.json` and `script.json` in the directory.
* **multipart** — a story told across videos: `story.json` beside `part_NN/`
  bundles, some of which may still be planned.
* **outline** — `mnp-story outline`'s review bundle: the blueprint and arc
  outline, and no prose. Since `outline` checkpoints, usually with the
  checkpoint `generate --resume` continues to buy the prose.
* **in_progress** — a run's checkpoint (`.work/story_state.json`) with no
  finished bundle yet: running now, or interrupted — including a run's
  checkpoint beside an outline's files, once the checkpoint says it is not
  the outline's own (`labelled`).

A run this server supervises into a folder that holds none of these yet is
listed too, from the job index (`run_only_story`, `routes.library`).

What `generate --resume` would do in a folder is `StoryInfo.continuation`:
resume an unfinished run, buy the prose of an outline, or buy the next part
of a story bought a part at a time. It is `mnp-story show --what checkpoint`'s
answer (`mnp_web.checkpoints`), attached by `labelled` on the screens that
offer it; `read_story` itself starts no process, so the Produce screen, which
offers none, still starts nothing. A story whose checkpoint could not be read
is offered no continuation, and says why (`checkpoint_unread`).

Anything else that looks like a story but will not read is still listed, as
an `incomplete` story with the problem — a directory that fails to parse is
the one the operator most needs to see, and a page that crashed on it would
hide every other story too.

`bundle.json` and `script.json` are parsed with the contract models in
`mnp_core`; `story.json` with `mnp_core.models.bundle.StoryIndex`. The
checkpoint is never parsed — it is the story side's internal, versioned
resume state — and no file's time decides anything: whose a checkpoint is,
and whether a run stopped, used to be guessed from mtimes, which a copy that
does not keep them made wrong everywhere at once. Nothing here computes what
the story side would: the verdict is the one `bundle.json` carries, and
staleness is `mnp_core`'s own check, the one production refuses on.

Nothing is opened from outside the stories root, links included: not a story
directory, not a `part_NN` junction inside one, and not a file inside either
(`inside`). A bundle arrives as a tar or a git checkout, both of which keep
links, and a `transcript.txt` pointing at `../../.env` is otherwise a page
that shows the operator's API key.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import threading
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from mnp_core.infra.errors import BundleError
from mnp_core.infra.redaction import Redactor
from mnp_core.models.bundle import (
    BUNDLE_VERSION,
    CONTRACT_FILES,
    STORY_INDEX,
    BundleManifest,
    Spend,
    StoryIndex,
    compute_hashes,
    expand_scene_ids,
    load_bundle,
    validation_problem,
)
from mnp_core.models.parts import find_parts
from mnp_core.models.script import Script
from pydantic import ValidationError

from mnp_web.checkpoints import CHECKPOINT, NEXT_PART, PROSE, RESUME, CheckpointView
from mnp_web.commands import RESERVED_NAMES, Roots

#: What `mnp-story outline` writes for review.
BIBLE, OUTLINE, OUTLINE_PLAN = "story_bible.json", "outline.json", "plan.json"

#: How deep under the stories root a story may sit: `stories/x/` and
#: `stories/drafts/x/` both work; a story's own subdirectories are not walked.
MAX_DEPTH = 3

_PART_DIR = re.compile(r"^part_(\d+)$")

#: Worst last, as `mnp-story validate --json` orders them for a story's verdict.
VERDICT_ORDER = ("pass", "pass_with_warnings", "fail")

#: The redactor of the story being read (`read_story`), applied to every
#: problem text before it is cut to length (`_short`, `tidy`). The template
#: redacts too, but only whole secrets: cut first, the first eleven
#: characters of a password pasted into `plan.json` were shown.
_REDACT: ContextVar[Callable[[str], str] | None] = ContextVar("library_redact", default=None)


def _redacted(text: str) -> str:
    redact = _REDACT.get()
    return redact(text) if redact is not None else text


BUNDLE = "bundle"
MULTIPART = "multipart"
OUTLINE_ONLY = "outline"
IN_PROGRESS = "in_progress"
INCOMPLETE = "incomplete"
#: Not a shape on disk: a folder a run this server supervises is writing that
#: holds nothing yet — an outline's first minute, before its blueprint
#: (`run_only_story`). Listed from the job index, never discovered.
RUN_ONLY = "run_only"

KIND_LABELS = {
    BUNDLE: "Single video",
    MULTIPART: "Multi-part story",
    OUTLINE_ONLY: "Outline only",
    IN_PROGRESS: "Run in progress or interrupted",
    INCOMPLETE: "Incomplete",
    RUN_ONLY: "Run started, nothing written yet",
}

# What `generate --resume` does in a folder (`StoryInfo.continuation`) is
# named as `show --what checkpoint` names it: `RESUME` a run that stopped
# before it finished, buy the `PROSE` of an outline, or buy the `NEXT_PART`
# of a story bought with `--through-part` (`mnp_web.checkpoints`).

#: The kinds a continuation is offered for: never a folder that does not
#: read as a story.
CONTINUABLE = frozenset({BUNDLE, MULTIPART, OUTLINE_ONLY, IN_PROGRESS})


# -- one bundle ----------------------------------------------------------------


@dataclass
class BundleInfo:
    """One bundle directory, read without trusting it."""

    path: Path
    #: Relative to the stories root, `/`-separated: what a URL carries.
    rel: str
    manifest: BundleManifest | None = None
    script: Script | None = None
    problems: list[str] = field(default_factory=list)
    #: Why the stamp cannot be trusted (edited since validation), or None.
    stale: str | None = None

    @property
    def verdict(self) -> str | None:
        return self.manifest.gates.quality if self.manifest else None

    @property
    def loaded(self) -> bool:
        """Whether both files read: the manifest, and the script through the
        loader production uses. A stamp beside a script that will not load
        describes nothing that can be produced."""
        return self.manifest is not None and self.script is not None

    @property
    def title(self) -> str:
        if self.manifest and self.manifest.part.title:
            return self.manifest.part.title
        if self.script:
            return self.script.title
        return self.path.name

    @property
    def chapter_ids(self) -> list[str]:
        return [c.chapter_id for c in self.script.chapters] if self.script else []

    @property
    def chapters(self) -> list[tuple[str, str]]:
        """`(chapter_id, title)`, in order."""
        return [(c.chapter_id, c.title) for c in self.script.chapters] if self.script else []


def read_bundle(root: Path, path: Path) -> BundleInfo:
    """Parse `bundle.json` and `script.json` with the contract models.

    The manifest is parsed on its own first, so a broken script still leaves
    the verdict and the plan to show. The script then goes through
    `load_bundle` — the loader production uses — so the version and identity
    checks are `mnp_core`'s, not a copy of them.
    """
    info = BundleInfo(path=path, rel=_rel(root, path))
    manifest_path = path / "bundle.json"
    if not manifest_path.is_file():
        info.problems.append("bundle.json is missing")
    else:
        try:
            info.manifest = BundleManifest.model_validate_json(_read(root, manifest_path))
        except ValidationError as exc:
            info.problems.append(f"bundle.json is not a valid manifest: {_errors(exc)}")
        except (OSError, ValueError) as exc:
            info.problems.append(_unreadable("bundle.json", exc))

    if info.manifest is not None and info.manifest.bundle_version > BUNDLE_VERSION:
        info.problems.append(
            f"bundle_version {info.manifest.bundle_version} is newer than this "
            f"mnp-web reads ({BUNDLE_VERSION}); upgrade mnp-web"
        )
        return info

    if info.manifest is not None:
        try:
            # `load_bundle` opens both files itself, so both are checked here.
            for name in ("bundle.json", "script.json"):
                if (path / name).exists() and not inside(root, path / name):
                    raise OutsideRoot(_outside(name))
            _, info.script = load_bundle(path, require_validated=False)
        except OutsideRoot as exc:
            info.problems.append(str(exc))
        except BundleError as exc:
            cause = exc.__cause__
            if isinstance(cause, ValidationError):
                # Where and what, never the input: pydantic cuts a long value
                # in the middle, which leaves half a pasted key that nothing
                # downstream recognises as one.
                info.problems.append(
                    f"{info.rel}/script.json: failed contract validation — {_errors(cause)}"
                )
            else:
                info.problems.append(tidy(str(exc), root))
        except (OSError, ValueError) as exc:
            info.problems.append(_unreadable("script.json", exc))
        stale = validation_problem(path, info.manifest)
        info.stale = tidy(stale, root) if stale else None
    elif (path / "script.json").is_file():
        info.problems.append("script.json has no usable bundle.json beside it")
    return info


# -- one story -----------------------------------------------------------------


#: What each `PartInfo.state` is called on a page: `found` and `partial` are
#: the index's own words, and meant nothing to an operator on a part tab.
PART_STATE_WORDS = {
    "written": "written",
    "found": "not listed in story.json",
    "partial": "partly written",
    "planned": "planned, no prose yet",
    "unreadable": "does not read",
    "missing": "bundle missing",
}


@dataclass
class PartInfo:
    number: int
    #: `written`, `partial`, `planned` — as `story.json` says — or `found`
    #: for a part directory the index does not list.
    status: str
    title: str = ""
    arcs: list[str] = field(default_factory=list)
    chapters: list[str] = field(default_factory=list)
    bundle: BundleInfo | None = None
    #: The verdict `story.json` recorded. Stale once `validate` has run on
    #: the part; `verdict` is the one to show.
    indexed_verdict: str | None = None
    #: Its directory is a link out of the stories root, so it was not read.
    linked_out: bool = False

    @property
    def verdict(self) -> str | None:
        """The part's stamp, when its bundle loaded; a stamp beside a script
        that will not load is not a verdict on anything."""
        return self.bundle.verdict if self.bundle and self.bundle.loaded else None

    @property
    def state(self) -> str:
        """What to call the part when it has no verdict to show."""
        if self.linked_out or (self.bundle is not None and not self.bundle.loaded):
            return "unreadable"
        if self.bundle is None and self.status == "written":
            return "missing"
        return self.status

    @property
    def state_words(self) -> str:
        """`state`, as a page says it (`PART_STATE_WORDS`)."""
        return PART_STATE_WORDS.get(self.state, self.state)


@dataclass(frozen=True)
class StaleReason:
    """Why a bundle's stamp no longer vouches for it, in words — one account
    for every screen that says so (Library, Story, Edit, Produce), classified
    as `mnp_core.models.bundle.validation_problem` decides it."""

    #: `never` validated; `missing` — a contract file is gone; `script`
    #: changed since; `unsealed` — a `bundle.json`
    #: newer than a stamp that predates `manifest_hash`, which a copy that
    #: reset the file times cannot be told from; `manifest` changed since.
    kind: str
    #: A clause: "script.json was edited after its last validation".
    clause: str
    #: What more there is to know, or "".
    note: str = ""
    #: `mnp_core`'s own words, without the command it ends with (which names
    #: the bundle relative to wherever the reader stands).
    detail: str = ""

    @property
    def sentence(self) -> str:
        """`clause` standing on its own: "It was never validated"."""
        if self.clause.startswith("it "):
            return "I" + self.clause[1:]
        return self.clause


_RUN_VALIDATE = re.compile(r"\s*Run `mnp-story validate[^`]*`[^.]*\.?\s*$")


def stale_reason(bundle: BundleInfo) -> StaleReason | None:
    """Why `bundle` is stale (`BundleInfo.stale`), or None when it is not.

    The Library and Story screens said "script.json was edited" for every
    stale bundle — for one never validated, and for an unedited one copied
    with `cp -r` before `bundle.json` sealed itself — while Produce and Edit
    gave `mnp_core`'s reason: three accounts of one fact, one of them false."""
    if not bundle.stale or bundle.manifest is None:
        return None
    manifest = bundle.manifest
    detail = _RUN_VALIDATE.sub("", bundle.stale)
    if manifest.validated_at is None:
        return StaleReason("never", "it was never validated", detail=detail)
    # A contract file gone is stale too (`validation_problem`), and was told
    # as "script.json was edited" — there is no script to have edited.
    gone = next((n for n in CONTRACT_FILES if not (bundle.path / n).is_file()), None)
    if gone is not None:
        return StaleReason("missing", f"{gone} is missing", detail=detail)
    script_changed = (
        bundle.script is None or compute_hashes(bundle.script).script != manifest.hashes.script
    )
    if script_changed:
        return StaleReason(
            "script", "script.json was edited after its last validation", detail=detail
        )
    if not manifest.manifest_hash:
        return StaleReason(
            "unsealed",
            "bundle.json is newer than its last validation",
            note=(
                "It was stamped before bundle.json sealed itself, so a bundle.json newer "
                "than the stamp cannot be told from an edited one — a copy that reset the "
                "file times reads as changed too. One validation fixes that for good."
            ),
            detail=detail,
        )
    return StaleReason(
        "manifest", "bundle.json was changed after its last validation", detail=detail
    )


@dataclass
class StoryInfo:
    path: Path
    rel: str
    kind: str = INCOMPLETE
    title: str = ""
    premise: str = ""
    #: Every bundle that exists: the one, or each written part in order.
    bundles: list[BundleInfo] = field(default_factory=list)
    #: Every part, written or not. Multi-part stories only.
    parts: list[PartInfo] = field(default_factory=list)
    index: StoryIndex | None = None
    spend: Spend | None = None
    #: The price the CLI assumed for calls of unknown cost beside `spend`,
    #: which its ceiling counts — a checkpoint's (`show --what checkpoint`'s
    #: `spend.assumed_usd`); a bundle's spend never carries it, so 0 there.
    spend_assumed_usd: float = 0.0
    #: Why `spend` is None, in words.
    spend_note: str = ""
    problems: list[str] = field(default_factory=list)
    #: `plan.json` of an outline-only bundle, as written.
    outline_plan: dict = field(default_factory=dict)
    has_bible: bool = False
    has_outline: bool = False
    has_originality: bool = False
    #: Whether `.work/story_state.json` is here. What it holds is the
    #: `checkpoint` view's to say.
    has_checkpoint: bool = False
    #: `mnp-story show --what checkpoint`'s reading of it (`labelled`), or
    #: None where it was not asked: no checkpoint, or a screen that offers
    #: no continuation and so starts no process (Produce).
    checkpoint: CheckpointView | None = None
    generated_at: datetime | None = None
    #: A link to a directory outside the stories root: listed, never read.
    linked_out: bool = False
    #: A run in progress's folder can hold an `outline` run's blueprint,
    #: which a run started fresh there neither reads nor rewrites until it
    #: finishes: its title, named as the outline's and never as the story's.
    earlier_outline_title: str = ""
    #: An outline folder whose checkpoint holds the blueprint beside it and
    #: no arc outline yet, beside an `outline.json` that is not its own — an
    #: earlier outline run's, which the prose will not be written from
    #: (`labelled`): never presented as this outline's.
    earlier_arc_outline: bool = False
    #: What reading the outline's files found wrong (`_read_outline`), kept
    #: apart so a run's checkpoint beside them does not wear them (`labelled`).
    outline_problems: list[str] = field(default_factory=list)
    #: A single bundle at the root of a folder that is also a story in parts
    #: (`story.json`, `part_NN/`): what a single-part `--force` rerun of a
    #: multi-part folder leaves. Read and reported, never silently ignored.
    root_bundle: BundleInfo | None = None
    #: Why the bundles here cannot be taken as one story's parts — a part
    #: claimed by two folders (a backup copy left beside it), parts of two
    #: stories — as `mnp_core.models.parts` finds it, which is what
    #: `mnp-story validate` refuses on. No verdict is shown while any holds.
    part_conflicts: list[str] = field(default_factory=list)

    # -- what the library shows -------------------------------------------

    @property
    def kind_label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)

    @property
    def verdicts(self) -> list[tuple[int, str]]:
        """`(part number, verdict)` for every bundle whose manifest reads."""
        return [
            (b.manifest.part.number, b.manifest.gates.quality)
            for b in self.bundles
            if b.manifest is not None
        ]

    @property
    def ambiguous(self) -> bool:
        """Two stories in one folder: parts, and a single bundle at the root."""
        return self.kind == MULTIPART and self.root_bundle is not None

    @property
    def asks_checkpoint(self) -> bool:
        """Whether a screen that offers continuations reads this story's
        checkpoint: there is one, the folder is under the root and is one
        story of a kind a continuation is offered for."""
        return (
            self.has_checkpoint
            and not self.linked_out
            and not self.ambiguous
            and self.kind in CONTINUABLE
        )

    @property
    def checkpoint_known(self) -> bool:
        """Whether mnp-story read the checkpoint here, so its labels hold."""
        return self.checkpoint is not None and self.checkpoint.known

    @property
    def checkpoint_unread(self) -> str:
        """Why a checkpoint here was asked for and not read, in words — the
        screens say this instead of guessing — or "" when it was read, or
        not asked."""
        if not self.has_checkpoint or self.checkpoint is None:
            return ""
        return self.checkpoint.why_unread

    @property
    def checkpoint_saved(self) -> datetime | None:
        """When the checkpoint was last saved, as it records itself."""
        return self.checkpoint.updated_at if self.checkpoint_known else None

    @property
    def sidecars_are_earlier(self) -> bool:
        """Whether the blueprint and outline here may not be the story's: in a
        run's folder before it writes its bundle, files that are not the
        blueprint its checkpoint holds (`outline_files`), or that nothing
        could compare with it because the checkpoint was not read.
        `generate` keeps its own blueprint in its checkpoint until the end,
        so one started fresh here writes a different one."""
        if self.kind != IN_PROGRESS or not (self.has_bible or self.has_outline):
            return False
        return not (self.checkpoint_known and self.checkpoint.outline_file(BIBLE) == "matches")

    @property
    def writes_outline_prose(self) -> bool:
        """A run's checkpoint, no bundle yet, and the blueprint beside it the
        checkpoint's own: the prose of the outline written here, in progress
        or interrupted (`generate --resume` of the outline's checkpoint)."""
        return (
            self.kind == IN_PROGRESS
            and self.checkpoint_known
            and self.checkpoint.writes_outline_prose
        )

    @property
    def continuation(self) -> str | None:
        """What `generate --resume` would do here, or None: `RESUME` an
        unfinished run, buy the `PROSE` of an outline, or buy the
        `NEXT_PART` of a story bought a part at a time — as `show --what
        checkpoint` says it. None whenever its checkpoint was not read:
        nothing here guesses."""
        if not self.asks_checkpoint or not self.checkpoint_known:
            return None
        return self.checkpoint.continuation  # type: ignore[union-attr]

    @property
    def unfinished_run(self) -> bool:
        """Whether a run here stopped before it finished its work, by its
        checkpoint (`continuation` `resume`)."""
        return self.continuation == RESUME

    @property
    def checkpoint_only(self) -> bool:
        """A run's checkpoint and no file at all: an `outline` or a `generate`
        stopped before it wrote one — which, its checkpoint says (`kind`)."""
        return self.kind == IN_PROGRESS and not (
            self.has_bible or self.has_outline or self.has_originality or self.outline_plan
        )

    @property
    def resume_through_part(self) -> int | None:
        """For a resume, the last part the run it continues agreed to buy
        (`resume.as_agreed.through_part`); None for every part."""
        if self.continuation != RESUME:
            return None
        return self.checkpoint.resume_scope  # type: ignore[union-attr]

    @property
    def outline_checkpoint(self) -> bool:
        """Whether this folder's checkpoint is an outline's, which `generate
        --resume` continues into the prose, keeping what it holds."""
        return self.continuation == PROSE

    @property
    def outline_is_checkpoints(self) -> bool:
        """Whether the blueprint and arc outline shown here are exactly the
        ones the checkpoint holds (`folder.outline_files`: both `matches`):
        only then are they "the ones reviewed here" that the prose is
        written from."""
        return (
            self.checkpoint_known
            and self.checkpoint.outline_file(BIBLE) == "matches"  # type: ignore[union-attr]
            and self.checkpoint.outline_file(OUTLINE) == "matches"  # type: ignore[union-attr]
        )

    @property
    def next_part(self) -> int | None:
        """For a story bought a part at a time, the part `generate --resume
        --through-part N` buys next, as its checkpoint counts it."""
        if self.continuation != NEXT_PART:
            return None
        return self.checkpoint.next_part  # type: ignore[union-attr]

    @property
    def verdict(self) -> str | None:
        """The current verdict: the worst any bundle's `bundle.json` carries.

        Never `story.json`'s or `quality_report.json`'s, which `validate` does
        not rewrite: after a fix and a re-check both still say what the run
        found, and presenting that as current is the stale verdict this
        screen exists to avoid.

        None unless every bundle that should be here loaded (`complete`):
        the worst of the parts that read is otherwise the best the story
        could be, standing in for the part that did not. None too for a
        folder that holds two stories (`ambiguous`): which one is current
        is not something a page can tell.
        """
        if not self.complete or self.ambiguous:
            return None
        found = [v for _, v in self.verdicts]
        if not found:
            return None
        return max(found, key=lambda v: VERDICT_ORDER.index(v) if v in VERDICT_ORDER else -1)

    @property
    def complete(self) -> bool:
        """Whether every bundle this story should have loaded: no written part
        missing or unreadable, no script that failed the contract, and no two
        bundles claiming one part (`part_conflicts`)."""
        if self.kind == MULTIPART:
            return not self.part_conflicts and all(
                p.state not in ("missing", "unreadable") for p in self.parts
            )
        return all(b.loaded for b in self.bundles)

    @property
    def parts_total(self) -> int:
        if self.kind == MULTIPART:
            declared = [b.manifest.part.of for b in self.bundles if b.manifest]
            return max([len(self.parts), *declared])
        if self.kind == OUTLINE_ONLY:
            return max(_int(self.outline_plan.get("parts")) or 1, 1)
        return 1

    @property
    def parts_written(self) -> int:
        return len([b for b in self.bundles if b.manifest is not None])

    def _plan_sum(self, name: str) -> float | None:
        values = [getattr(b.manifest.plan, name) for b in self.bundles if b.manifest]
        return sum(values) if values else None

    @property
    def target_s(self) -> float | None:
        if self.kind == OUTLINE_ONLY:
            return _number(self.outline_plan.get("target_duration_s"))
        return self._plan_sum("target_duration_s")

    @property
    def projected_s(self) -> float | None:
        if self.kind == OUTLINE_ONLY:
            return _number(self.outline_plan.get("estimated_final_s"))
        return self._plan_sum("estimated_final_s")

    @property
    def duration_is_per_part(self) -> bool:
        """An outline's plan gives one part's figures; the story is N of them."""
        return self.kind == OUTLINE_ONLY and self.parts_total > 1

    @property
    def chapters(self) -> int | None:
        if self.kind == OUTLINE_ONLY:
            return _int(
                self.outline_plan.get("story_chapter_count")
                or self.outline_plan.get("chapter_count")
            )
        total = self._plan_sum("chapter_count")
        return int(total) if total is not None else None

    @property
    def words(self) -> int | None:
        total = self._plan_sum("total_words")
        return int(total) if total is not None else None

    @property
    def validated_at(self) -> datetime | None:
        stamps = [b.manifest.validated_at for b in self.bundles if b.manifest]
        stamps = [s for s in stamps if s is not None]
        return max(stamps, key=_utc) if stamps else None

    @property
    def stale(self) -> list[BundleInfo]:
        return [b for b in self.bundles if b.stale]

    @property
    def stale_kind(self) -> str | None:
        """Why the stale bundles' stamps no longer vouch for them
        (`StaleReason.kind`) when they share one reason — what the verdict
        sentence says; None when none is stale or their reasons differ."""
        kinds = {r.kind for r in (stale_reason(b) for b in self.stale) if r is not None}
        return kinds.pop() if len(kinds) == 1 else None

    def earlier_parts_changed(self, part: PartInfo) -> bool:
        """Whether the parts before `part` no longer hold the scene ids its
        stamp was taken against (`BundlePart.prior_scene_ids`, which
        `validate` records from the parts on disk).

        A part's promised answers may cite an earlier part's scenes, so a cut
        there changes this part's verdict without changing a byte of it: its
        stamp still reads `pass`, and production would take it. Only `validate`
        can say whether the verdict moved; this says the stamp was taken
        against different siblings, from the contract's own fields. False
        when it cannot tell: nothing recorded, or an earlier part unreadable."""
        manifest = part.bundle.manifest if part.bundle is not None else None
        if self.kind != MULTIPART or manifest is None or not manifest.part.prior_scene_ids:
            return False
        earlier = [p for p in self.parts if p.number < part.number]
        if any(p.bundle is None or p.bundle.script is None for p in earlier):
            return False
        now = [s.scene_id for p in earlier for s in p.bundle.script.scenes]  # type: ignore[union-attr]
        return expand_scene_ids(manifest.part.prior_scene_ids) != now

    @property
    def parts_behind(self) -> list[PartInfo]:
        """The parts `earlier_parts_changed` flags."""
        return [p for p in self.parts if self.earlier_parts_changed(p)]

    @property
    def all_problems(self) -> list[str]:
        out = list(self.problems)
        for bundle in self.bundles:
            prefix = f"{bundle.path.name}: " if self.kind == MULTIPART else ""
            out += [prefix + p for p in bundle.problems]
        return out

    @property
    def models(self) -> dict[str, str]:
        for bundle in self.bundles:
            if bundle.manifest and bundle.manifest.generator_models:
                return bundle.manifest.generator_models
        return {}

    @property
    def generated_by(self) -> str:
        if self.index is not None:
            return self.index.generated_by
        for bundle in self.bundles:
            if bundle.manifest:
                return bundle.manifest.generated_by
        return ""

    def part(self, number: int | None) -> PartInfo | None:
        for part in self.parts:
            if part.number == number:
                return part
        return None

    @property
    def first_readable(self) -> BundleInfo | None:
        """The bundle whose blueprint and outline stand for the story's.

        Every part carries the same `story_bible.json` and `outline.json` —
        the blueprint and outline are the whole story's — so any written part
        will do; the first is the one a reader starts from.
        """
        for bundle in self.bundles:
            if (bundle.path / BIBLE).is_file() or (bundle.path / OUTLINE).is_file():
                return bundle
        return self.bundles[0] if self.bundles else None

    @property
    def sidecar_dir(self) -> Path:
        """Where this story's blueprint, outline and originality report are."""
        if self.kind in (BUNDLE, MULTIPART) and self.first_readable is not None:
            return self.first_readable.path
        return self.path


def read_story(root: Path, path: Path, *, redactor: Redactor | None = None) -> StoryInfo:
    """Summarise one story directory. Never raises: a problem is a row.

    `redactor` is applied to every problem text before it is shortened."""
    story = StoryInfo(path=path, rel=_rel(root, path), title=path.name)
    token = _REDACT.set(redactor.redact if redactor is not None else None)
    try:
        _classify(root, story)
    except Exception as exc:  # the page must list every story, whatever this one is
        story.kind = INCOMPLETE
        story.problems.append(f"could not be read: {type(exc).__name__}: {_short(exc)}")
    finally:
        _REDACT.reset(token)
    return story


def run_only_story(root: Path, path: Path) -> StoryInfo:
    """The row for a folder a run is writing that holds nothing to read yet.

    `outline` writes its files when its passes are done, and `generate` its
    bundle at the end, so for the first minutes of a run into a new folder
    there is no folder, or an empty one: discovery finds nothing, and the
    Library showed no row for the run the Runs screen listed. Built from the
    job index by the caller (`routes.library`); nothing here is read."""
    story = StoryInfo(path=path, rel=_rel(root, path), kind=RUN_ONLY, title=path.name)
    story.spend_note = "not known until the run writes its bundle"
    return story


def _classify(root: Path, story: StoryInfo) -> None:
    path = story.path
    story.has_checkpoint = (path / CHECKPOINT).is_file()
    story.has_bible = (path / BIBLE).is_file()
    story.has_outline = (path / OUTLINE).is_file()
    story.has_originality = (path / "originality_report.json").is_file()

    single = (path / "bundle.json").is_file() or (path / "script.json").is_file()
    if (path / STORY_INDEX).is_file() or _part_dirs(path):
        _read_multipart(root, story)
        if single:
            _root_bundle_beside_parts(root, story)
    elif single:
        _read_single(root, story)
    elif story.has_bible or story.has_outline:
        # An outline's files, with or without a checkpoint. Whether that
        # checkpoint is the outline's own — or a later run's, which makes
        # this a run in progress beside an earlier outline — is its view's
        # to say (`labelled`), never the files' times.
        _read_outline(root, story)
    elif story.has_checkpoint:
        # A checkpoint and no file at all: `generate` writes its bundle only
        # at the end, and `outline` its files after its last pass.
        story.kind = IN_PROGRESS
        story.spend_note = "not known until the run writes its bundle"
        story.outline_plan = _outline_plan(root, path, story)
    else:
        story.kind = INCOMPLETE
        story.problems.append("no bundle, outline or checkpoint found")


#: `CheckpointView.kind` of an `outline` run's own checkpoint.
OUTLINE_KIND = "outline"


def labelled(story: StoryInfo, view: CheckpointView) -> StoryInfo:
    """`story` as its checkpoint's view has it: a copy, with `checkpoint`
    set — which every label that depends on the checkpoint reads — and, for
    a run's checkpoint beside an outline's files, the kind that is.

    An outline folder whose checkpoint is not an outline's (`kind` `prose`
    or `unknown`) holds a run started there since, in progress or stopped:
    titled by the blueprint its checkpoint holds, with its spend so far, and
    the files beside it named as the earlier outline's unless they are that
    blueprint (a `generate --resume` of the outline). So does one whose
    checkpoint is an outline's with another blueprint than the file beside
    it (`folder.outline_files`): a second `outline` into the folder, stopped
    before it wrote its files — `generate --resume` continues the blueprint
    the checkpoint holds, not the one shown. An outline's checkpoint that
    holds the blueprint beside it and no arc outline yet, with an
    `outline.json` beside it that is not its own, stays an outline, its arc
    outline marked as an earlier run's (`earlier_arc_outline`). One whose
    checkpoint could not be read stays an outline, with no continuation
    offered.

    Read-only, and a copy: `Library` keeps the file-read summary as it is.
    """
    out = dataclasses.replace(story, checkpoint=view)
    if not view.known:
        return out
    other_blueprint = view.kind == OUTLINE_KIND and view.outline_file(BIBLE) in (
        "differs",
        "unreadable",
    )
    became_run = story.kind == OUTLINE_ONLY and (view.kind != OUTLINE_KIND or other_blueprint)
    if (
        story.kind == OUTLINE_ONLY
        and not became_run
        and view.kind == OUTLINE_KIND
        and not view.holds.get("outline")
        and view.outline_file(OUTLINE) in ("differs", "unreadable")
    ):
        # Its own blueprint, and an earlier run's arc outline: what it
        # spent is its checkpoint's, not the earlier run's `plan.json`.
        out.earlier_arc_outline = True
        _checkpoint_spend(out, view)
    if became_run:
        out.kind = IN_PROGRESS
        out.problems = [p for p in story.problems if p not in story.outline_problems]
        out.spend, out.spend_note = None, "not known until the run writes its bundle"
        if view.outline_file(BIBLE) != "matches" and story.has_bible:
            out.earlier_outline_title = story.title
        out.premise = ""
    if out.kind == IN_PROGRESS:
        out.title = view.title or (story.title if view.writes_outline_prose else "")
        out.title = out.title or story.path.name
        flags = view.resume_flags
        if isinstance(flags.get("premise"), str) and flags["premise"]:
            out.premise = flags["premise"]
        _checkpoint_spend(out, view)
    return out


def _checkpoint_spend(out: StoryInfo, view: CheckpointView) -> None:
    """`out`'s spend as its checkpoint records it, when it records one."""
    spend = view.spend
    if isinstance(spend.get("spent_usd"), (int, float)):
        out.spend = Spend(
            total_usd=max(float(spend["spent_usd"]), 0.0),
            calls=max(int(spend.get("calls") or 0), 0),
            failed_calls=int(spend.get("failed_calls") or 0),
            unknown_cost_calls=int(spend.get("unknown_cost_calls") or 0),
        )
        assumed = spend.get("assumed_usd")
        out.spend_assumed_usd = (
            max(float(assumed), 0.0)
            if isinstance(assumed, (int, float)) and not isinstance(assumed, bool)
            else 0.0
        )
        out.spend_note = ""


def _read_single(root: Path, story: StoryInfo) -> None:
    bundle = read_bundle(root, story.path)
    story.bundles = [bundle]
    story.kind = (
        BUNDLE if bundle.manifest is not None and bundle.script is not None else INCOMPLETE
    )
    story.title = bundle.title
    if bundle.script is not None and bundle.script.premise:
        story.premise = bundle.script.premise
    if bundle.manifest is not None:
        story.generated_at = bundle.manifest.generated_at
        story.spend = bundle.manifest.spend
    if story.spend is None:
        story.spend_note = (
            "not recorded: written before mnp-story recorded spend"
            if bundle.manifest is not None
            else "unknown: bundle.json, which records it, is unreadable"
        )


def _read_multipart(root: Path, story: StoryInfo) -> None:
    path = story.path
    story.kind = MULTIPART
    index_path = path / STORY_INDEX
    if index_path.is_file():
        try:
            story.index = StoryIndex.model_validate_json(_read(root, index_path))
        except ValidationError as exc:
            story.problems.append(f"story.json is not a valid index: {_errors(exc)}")
        except (OSError, ValueError) as exc:
            story.problems.append(f"story.json could not be read: {_short(exc)}")
    else:
        story.problems.append("story.json is missing beside the part bundles")

    # Which bundles are the parts is read from their manifests — part.story_id,
    # number and of — exactly as `mnp-story validate` reads it
    # (`mnp_core.models.parts.find_parts`): grouped by folder name, a part_02
    # holding another story's bundle was shown Pass and Ready while the CLI
    # failed it. Never from `story.json`'s `bundle` field either, which is
    # only compared with folders found on disk: a path read out of a file is
    # not one to open. A part folder linked out of the root is not read.
    linked = {n: d for n, d in _part_dirs(path).items() if not inside(root, d)}
    found = find_parts(
        path,
        read_text=lambda p: _read(root, p),
        skip=lambda d: not inside(root, d),
    )
    story.part_conflicts = [_short(c, 800) for c in found.conflicts]
    story.problems += story.part_conflicts
    story.problems += [_short(i.note, 400) for i in found.ignored]
    listed = {p.number: p for p in (story.index.parts if story.index else [])}
    for number in sorted(set(found.parts) | set(listed) | set(linked)):
        entry = listed.get(number)
        where = found.parts.get(number)
        linked_out = where is None and number in linked
        bundle = None
        if linked_out:
            story.problems.append(_outside(f"part_{number:02d}/"))
        elif where is not None:
            bundle = read_bundle(root, where)
        part = PartInfo(
            number=number,
            status=entry.status if entry else "found",
            title=(entry.title if entry else "") or (bundle.title if bundle else ""),
            arcs=list(entry.arcs) if entry else [],
            # The script's own, when it loaded: `validate` re-derives the
            # bundle from it and never rewrites `story.json`'s list.
            chapters=(
                bundle.chapter_ids
                if bundle is not None and bundle.script is not None
                else list(entry.chapters)
                if entry
                else []
            ),
            bundle=bundle,
            indexed_verdict=entry.gates if entry else None,
            linked_out=linked_out,
        )
        missing = bundle is None and not linked_out
        if entry is not None and entry.status == "written" and missing:
            story.problems.append(
                f"part {number} is listed as written but no bundle of this story here claims it"
            )
        story.parts.append(part)
    story.bundles = [p.bundle for p in story.parts if p.bundle is not None]
    if not story.bundles and not story.index:
        story.kind = INCOMPLETE

    if story.index is not None:
        story.title = story.index.title or story.title
        story.premise = story.index.premise
        story.generated_at = story.index.generated_at
        story.spend = story.index.spend
        if story.spend is None:
            story.spend_note = "not recorded: written before mnp-story recorded spend"
    else:
        first = story.bundles[0] if story.bundles else None
        if first is not None and first.script is not None:
            story.title = first.script.title
            story.premise = first.script.premise or ""
        story.spend_note = "unknown: story.json, which records it, is missing or unreadable"
    if story.generated_at is None:
        stamps = [b.manifest.generated_at for b in story.bundles if b.manifest]
        story.generated_at = max(stamps, key=_utc) if stamps else None


def _root_bundle_beside_parts(root: Path, story: StoryInfo) -> None:
    """A single bundle at the root of a story in parts: both are read and the
    folder is reported as holding two stories.

    A single-part `generate --force` into a multi-part folder writes its
    bundle at the root and leaves `story.json` and `part_NN/` where they
    were. Classified by the parts alone, the bundle that run wrote was never
    shown — its "Read the story" link opened the old parts — while
    mnp-produce pointed at the folder would read the root script.
    """
    bundle = read_bundle(root, story.path)
    story.root_bundle = bundle
    what = []
    if bundle.manifest is not None:
        stamp = _utc(bundle.manifest.generated_at).astimezone(UTC)
        what.append(f"generated {stamp:%Y-%m-%d %H:%M} UTC")
        what.append(f"verdict {bundle.manifest.gates.quality}")
    if bundle.script is not None:
        what.append(f"“{bundle.script.title}”, {len(bundle.script.chapters)} chapters")
    described = f" ({'; '.join(what)})" if what else ""
    story.problems.append(
        f"this folder holds two stories: a single bundle at its root{described} beside "
        "the story in parts that story.json and part_NN/ describe. A single-part "
        "--force run into a multi-part folder leaves exactly this. mnp-produce pointed "
        "at the folder reads the root bundle; the parts are what is shown here. Move "
        "whichever is not wanted out of the folder."
        + (
            " Its checkpoint may be either story's run's, so no resume is offered here."
            if story.has_checkpoint
            else ""
        )
    )
    story.problems += [f"root bundle: {p}" for p in bundle.problems]


def _read_outline(root: Path, story: StoryInfo) -> None:
    path = story.path
    story.kind = OUTLINE_ONLY
    if story.has_bible:
        story.title = _bible_title(root, path, story) or story.title
    else:
        # Not read: opening a file that is not there put the OS's error, and
        # the stories root's absolute path, on the row.
        story.outline_problems.append(
            "story_bible.json is missing: this folder holds an arc outline without the "
            "blueprint it was planned from"
        )
    if not story.has_outline:
        story.outline_problems.append(
            "blueprint only: the arc outline was never written (the run stopped after "
            "the blueprint)"
        )
    story.problems += story.outline_problems
    plan_path = path / OUTLINE_PLAN
    if plan_path.is_file():
        try:
            plan = json.loads(_read(root, plan_path))
        except (OSError, ValueError) as exc:
            story.problems.append(_unreadable(OUTLINE_PLAN, exc))
            plan = None
        if isinstance(plan, dict):
            # Converted here, where a bad value is a problem on the row, and
            # not when a template renders it, where it is a page that fails.
            if plan.get("parts") is not None and _int(plan.get("parts")) is None:
                story.problems.append(
                    f"plan.json: parts is {_short(repr(plan.get('parts')), 60)}, not a number"
                )
            story.outline_plan = plan
            story.premise = str(plan.get("premise") or "")
            story.generated_at = _when(plan.get("generated_at"))
            try:
                story.spend = Spend.model_validate(plan.get("costs"))
            except ValidationError:
                story.spend = None
    if story.spend is None:
        story.spend_note = "not recorded"
    if story.generated_at is None:
        stamp = (path / OUTLINE) if story.has_outline else (path / BIBLE)
        story.generated_at = datetime.fromtimestamp(stamp.stat().st_mtime, UTC)


def _outline_plan(root: Path, path: Path, story: StoryInfo) -> dict:
    """`plan.json` as a dict, or {} when absent or unreadable (said)."""
    plan_path = path / OUTLINE_PLAN
    if not plan_path.is_file():
        return {}
    try:
        plan = json.loads(_read(root, plan_path))
    except (OSError, ValueError) as exc:
        story.problems.append(_unreadable(OUTLINE_PLAN, exc))
        return {}
    return plan if isinstance(plan, dict) else {}


def _bible_title(root: Path, path: Path, story: StoryInfo) -> str:
    """The blueprint's title, for a directory with no script to name it.

    Read as plain JSON rather than through the story side's model, which this
    module cannot import (PRD 12.3); the Story screen shows the blueprint
    itself through `mnp-story show`.
    """
    try:
        data = json.loads(_read(root, path / BIBLE))
    except (OSError, ValueError) as exc:
        story.problems.append(_unreadable(BIBLE, exc))
        return ""
    title = data.get("title") if isinstance(data, dict) else None
    return title if isinstance(title, str) else ""


def _unreadable(name: str, exc: OSError | ValueError) -> str:
    """Why `name` would not read, without the path the OS puts in its error
    (`[Errno 2] No such file or directory: '<the whole path>'`): the stories
    root's place on this machine is nothing a page needs to show. JSON's own
    errors give a position, never the text."""
    if isinstance(exc, OutsideRoot):
        return str(exc)
    if isinstance(exc, OSError):
        return f"{name} could not be read: {exc.strerror or type(exc).__name__}"
    return f"{name} could not be read: {_short(exc)}"


# -- discovery ------------------------------------------------------------------


def looks_like_story(path: Path) -> bool:
    return (
        any(
            (path / name).is_file()
            for name in (STORY_INDEX, "bundle.json", "script.json", BIBLE, OUTLINE)
        )
        or (path / CHECKPOINT).is_file()
        or bool(_part_dirs(path))
    )


def discover(
    root: Path, *, skip: Iterable[Path] = (), max_depth: int = MAX_DEPTH
) -> list[Path]:
    """Every story directory under `root`, shallowest first.

    Hidden directories (`.work`, a workspace) are never walked, nor is a
    story's inside. A directory that is a link out of the root is returned
    so it can be reported — `read_story` is never called on it.
    """
    root = root.resolve()
    skipped = {p.resolve() for p in skip}
    found: list[Path] = []

    def visit(directory: Path, depth: int) -> None:
        try:
            children = sorted(
                (p for p in directory.iterdir() if not p.name.startswith(".")),
                key=lambda p: p.name.lower(),
            )
        except OSError:
            return
        for child in children:
            try:
                if not child.is_dir():
                    continue
                resolved = child.resolve()
            except OSError:
                continue
            if resolved in skipped:
                continue
            if not resolved.is_relative_to(root):
                found.append(child)
                continue
            if looks_like_story(child):
                found.append(child)
            elif depth < max_depth:
                visit(child, depth + 1)

    visit(root, 1)
    return found


class Library:
    """The stories under a root, re-read only when their files change.

    Parsing a long `script.json` is tens of milliseconds, so each story's
    summary is kept against the size and mtime of the files it was read
    from; a page view costs a directory walk and a few `stat` calls.
    """

    def __init__(
        self, root: Path, *, skip: Iterable[Path] = (), redactor: Redactor | None = None
    ) -> None:
        self.root = root.resolve()
        self.skip = [p.resolve() for p in skip]
        #: The app's, so a problem text is redacted before it is shortened.
        self.redactor = redactor
        self._cache: dict[Path, tuple[tuple, StoryInfo]] = {}
        self._lock = threading.Lock()

    def stories(self) -> list[StoryInfo]:
        out = [self.story(path) for path in discover(self.root, skip=self.skip)]
        out.sort(
            key=lambda s: (
                s.generated_at is None,
                -(_utc(s.generated_at).timestamp()) if s.generated_at else 0,
                s.rel.lower(),
            )
        )
        return out

    def story(self, path: Path) -> StoryInfo:
        if not path.resolve().is_relative_to(self.root):
            story = StoryInfo(
                path=path, rel=_rel(self.root, path), title=path.name, linked_out=True
            )
            story.problems.append(
                "is a link to a directory outside the stories root, so it is not read"
            )
            return story
        signature = _signature(path)
        with self._lock:
            hit = self._cache.get(path)
        if hit is not None and hit[0] == signature:
            return hit[1]
        story = read_story(self.root, path, redactor=self.redactor)
        with self._lock:
            if len(self._cache) > 512:
                self._cache.clear()
            self._cache[path] = (signature, story)
        return story


def _signature(path: Path) -> tuple:
    """Size and mtime of everything a summary is read from."""
    names = [
        STORY_INDEX,
        "bundle.json",
        "script.json",
        BIBLE,
        OUTLINE,
        OUTLINE_PLAN,
        "originality_report.json",
        str(CHECKPOINT),
    ]
    targets = [path / n for n in names]
    # Every subfolder, not only the `part_NN` ones: parts are found by their
    # manifests (`find_parts`), so a renamed part or a backup copy dropped
    # beside them changes the summary too.
    for part in _bundle_dirs(path):
        targets += [part / "bundle.json", part / "script.json", part / BIBLE, part / OUTLINE]
    out = []
    for target in targets:
        try:
            stat = target.stat()
            out.append((str(target), stat.st_mtime_ns, stat.st_size))
        except OSError:
            out.append((str(target), None, None))
    return tuple(out)


# -- paths -----------------------------------------------------------------------


def resolve_story_path(roots: Roots, raw: str) -> Path | None:
    """The story directory a URL names, or None.

    A URL carries a path relative to the stories root, as the library writes
    it. Anything else — absolute, a drive, `..` out of the root, a link that
    leads out of it, the root itself, something that is not a directory —
    is None, and the caller answers 404 without saying which: the reply to a
    probe should not describe the filesystem. The containment check is the
    one every other path this module accepts goes through (`Roots.resolve`).

    So is a segment Windows reads as something other than the folder it
    names (`windows_alias`): a device (`nul`, `con.txt`), an alternate data
    stream (`solo:x`), or a name it silently shortens (`solo.` is `solo`).
    None of them can be a story folder there, and PRD 5.3 holds a bundle
    folder to names every platform can create.
    """
    if not raw or "\x00" in raw or "\\" in raw:
        return None
    candidate = Path(raw)
    if candidate.is_absolute() or candidate.drive or candidate.anchor:
        return None
    if any(windows_alias(part) for part in raw.split("/")):
        return None
    # A hidden folder — a story's `.work/`, a workspace — is never a story:
    # discovery does not walk into one, so no page names one either.
    if any(part.startswith(".") and part not in (".", "..") for part in raw.split("/")):
        return None
    try:
        resolved = roots.resolve("bundle", raw)
    except (ValueError, OSError):
        return None
    try:
        if resolved == roots.workspace or resolved.is_relative_to(roots.workspace):
            return None
        if not resolved.is_dir():
            return None
    except OSError:
        return None
    return resolved


def windows_alias(segment: str) -> bool:
    """Whether Windows reads `segment` as something other than a folder of
    that name: a reserved device (`NUL`, `com1.json` — PRD 5.3's list, with
    or without an extension), an alternate data stream (`name:stream`), or a
    name it shortens by dropping a trailing dot or space. `.` and `..` are
    the containment check's business, not this one's."""
    if segment in ("", ".", ".."):
        return False
    if ":" in segment or segment[-1] in ". ":
        return True
    return segment.split(".")[0].rstrip(" ").upper() in RESERVED_NAMES


# -- helpers ---------------------------------------------------------------------


def _part_dirs(path: Path) -> dict[int, Path]:
    try:
        return {
            int(m.group(1)): child
            for child in path.iterdir()
            if (m := _PART_DIR.match(child.name)) and child.is_dir()
        }
    except OSError:
        return {}


def _bundle_dirs(path: Path) -> list[Path]:
    """Every visible subfolder, sorted: where `find_parts` looks for parts."""
    try:
        return sorted(
            child
            for child in path.iterdir()
            if not child.name.startswith(".") and child.is_dir()
        )
    except OSError:
        return []


def _rel(root: Path, path: Path) -> str:
    """The path under the root as written (a link keeps its own name), else
    as resolved."""
    root = root.resolve()
    for candidate in (path, path.resolve()):
        try:
            return candidate.relative_to(root).as_posix()
        except ValueError:
            continue
    return path.name


class OutsideRoot(OSError):
    """A file or directory that is a link out of the stories root: never opened."""


def inside(root: Path, path: Path) -> bool:
    """Whether `path`, with every link in it followed, is under `root`.

    The one containment check for what is opened inside a story. The story
    directory's own check (`Library.story`) is not enough: a `part_NN`
    junction, or a `transcript.txt` symlink, inside a story that is itself
    under the root leads wherever it points.
    """
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        # ValueError: a path too long for Windows to resolve at all.
        return False


def link_out(root: Path, folder: Path) -> str | None:
    """The first thing a command given `folder` would reach through a link
    out of the stories root — the folder itself, a file in it or in its
    `.work/`, a `part_NN/` and anything in that — as a path relative to
    `folder` (`.` for the folder); or None when nothing does.

    For what the web hands to mnp-story rather than opens itself: `show`
    reads the sidecars, and `validate` reads every part and rewrites its
    contract files, so a `script.json` symlink to a file outside the root
    would otherwise be read and written through.
    """
    if not inside(root, folder):
        return "."
    queue = [folder]
    while queue:
        current = queue.pop(0)
        for sub in (current, current / ".work"):
            try:
                children = sorted(sub.iterdir()) if sub.is_dir() else []
            except (OSError, ValueError):
                children = []
            for child in children:
                if not inside(root, child):
                    return child.relative_to(folder).as_posix()
                top = current == folder and sub == folder
                if top and _PART_DIR.match(child.name) and child.is_dir():
                    queue.append(child)
    return None


def _outside(name: str) -> str:
    return f"{name} is a link out of the stories root, so it is not read"


def _read(root: Path, path: Path) -> str:
    if not inside(root, path):
        raise OutsideRoot(_outside(path.name))
    return path.read_text(encoding="utf-8")


def _utc(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _when(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return _utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except ValueError:
        return None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _int(value: object) -> int | None:
    number = _number(value)
    return int(number) if number is not None else None


def _short(exc: BaseException | str, limit: int = 240) -> str:
    """One line of `exc`, redacted and then cut: never cut first, which can
    split a secret into a piece no redactor recognises."""
    text = " ".join(_redacted(str(exc)).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _errors(exc: ValidationError, limit: int = 3) -> str:
    """A pydantic error as a line a person reads, without echoing the input."""
    parts = [
        f"{'.'.join(str(p) for p in e['loc']) or 'document'}: {e['msg']}"
        for e in exc.errors()[:limit]
    ]
    more = len(exc.errors()) - limit
    return "; ".join(parts) + (f"; and {more} more" if more > 0 else "")


def tidy(message: str, root: Path) -> str:
    """A core error without the absolute path in front, or pydantic's footer.
    Redacted before it is cut (`_short`)."""
    base = str(root.resolve())
    text = _redacted(message).replace(base + os.sep, "").replace(base, ".")
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and "errors.pydantic.dev" not in line
    ]
    joined = " ".join(lines[:6])
    return joined if len(joined) <= 400 else joined[:399] + "…"


__all__ = [
    "BUNDLE",
    "CHECKPOINT",
    "CONTINUABLE",
    "INCOMPLETE",
    "IN_PROGRESS",
    "MULTIPART",
    "NEXT_PART",
    "OUTLINE_ONLY",
    "PART_STATE_WORDS",
    "PROSE",
    "RESUME",
    "RUN_ONLY",
    "BundleInfo",
    "Library",
    "OutsideRoot",
    "PartInfo",
    "StaleReason",
    "StoryInfo",
    "discover",
    "inside",
    "labelled",
    "looks_like_story",
    "read_bundle",
    "read_story",
    "resolve_story_path",
    "run_only_story",
    "stale_reason",
    "tidy",
    "windows_alias",
]
