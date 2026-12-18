"""The Edit screen's reads and writes: one scene of `script.json` at a time.

PRD 4.5 makes hand-editing a first-class workflow — fix a line, rename a
character, cut a scene, then `mnp-story validate`, which re-stamps the bundle —
and PRD 12.5 puts it in a browser. This module is everything that screen does
to a bundle, and it does as little as it can:

* **Only `script.json` is written**, and in it only the fields asked for: the
  file is loaded as JSON, the one scene's `narration`, `image_prompt` or cast
  (`characters_in_scene` with each one's look, `character_variants`) is
  replaced, a chapter's `title` or `cliffhanger`, a scene is removed or one is
  added after another (`plan.total_scenes` following it, as the contract
  checks), the whole result is checked against the
  contract's own model (`mnp_core.models.script.Script`), and it is written
  the way mnp-story writes it — `json.dumps(payload, indent=2,
  ensure_ascii=False) + "\\n"`, through a temporary file created beside it
  under a random name and moved over it (`mnp_core.infra.files.write_text`),
  never through a name a bundle could already hold as a link. Nothing else
  in the bundle is touched; `transcript.txt`, `bundle.json` and the reports
  stay as the last validation left them until `validate` runs.
* **Before the first edit after a validation**, the validated `script.json` is
  copied to `.work/edits/`, so the edits can be discarded before they are
  validated. Staleness is decided by content (`hashes.script`), so a restored
  copy is the validated file again and needs no re-validation. After a
  validation — a failing one included, which leaves nothing to discard — the
  newest copy that differs from the script is offered back (`restore`).
* **An edit is refused rather than merged** when `script.json` is not what the
  page read (its fingerprint: the sha256 of its bytes) — another tab, a hand
  edit, a run — and while a run is active on the story (`Supervisor.hold`).
  The bytes are compared again just before the file is replaced, so the
  window a writer outside this server can land in is the rename itself.
* **Bounds are the contract's.** Lengths and counts are read from the model's
  own field metadata, never copied here, so a contract change moves the
  screen with it; the looks a scene may name are the contract's own
  `Character.variants_at`, the rule `Script` refuses any other by.
* **A scene added gets an id no scene of the story has held**: the next free
  letter suffix of the scene it follows (`0097` → `0097a`, after `0097a` →
  `0097b`), never one in any part's script, stamp or kept copy, nor one a
  promised answer cites — scene ids are identities, and a reused one would
  let a stale citation land on a scene that never answered it.

Nothing here computes what the story side would. The per-scene "edited since
the last validation" marks compare `mnp_core`'s own hashes with the manifest's
— the check production refuses on — and what an edit invalidates, the gate
verdict and the plan counts are `validate`'s to say. A look offered as a
default is copied from the nearest earlier scene that names one, never
derived.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import re
import string
import threading
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from mnp_core.infra import files
from mnp_core.infra.errors import BundleError, MnpError
from mnp_core.infra.lock import StoryLock, StoryLocked
from mnp_core.infra.lock import probe as probe_lock
from mnp_core.infra.redaction import Redactor
from mnp_core.models.bundle import (
    BUNDLE_VERSION,
    BundleHashes,
    BundleManifest,
    check_bundle_id,
    compute_hashes,
    describe_error,
    expand_scene_ids,
    read_manifest,
    validation_problem,
)
from mnp_core.models.script import (
    CHAPTER_ID_RE,
    SCENE_ID_RE,
    Chapter,
    Character,
    Plan,
    Scene,
    Script,
)
from pydantic import BaseModel, ValidationError

from mnp_web.library import (
    BUNDLE,
    IN_PROGRESS,
    INCOMPLETE,
    MULTIPART,
    OUTLINE_ONLY,
    BundleInfo,
    PartInfo,
    StoryInfo,
    inside,
    link_out,
    tidy,
)

#: The scene text the screen edits on a scene's card, in the order it shows
#: them. Its cast and looks are edited on a page of their own (`save_cast`);
#: its id, beat and emphasis are shown and never sent.
EDITABLE_FIELDS = ("narration", "image_prompt")
FIELD_LABELS = {"narration": "Narration", "image_prompt": "Image prompt"}

#: A chapter's text the screen edits: both are copied from the plan, and
#: both go on the chapter's title card and into the transcript.
CHAPTER_FIELDS = ("title", "cliffhanger")
CHAPTER_LABELS = {"title": "Title", "cliffhanger": "Cliffhanger"}

#: Where the validated copies are kept, inside the bundle.
EDITS_DIR = Path(".work") / "edits"
#: How many of the newest copies are kept: each is one validated version of
#: the script. The first one kept — the script as the run wrote it, before
#: any edit here — is kept besides, whatever its age.
MAX_BACKUPS = 10
_BACKUP = re.compile(r"^script\.(?P<when>\d{8}T\d{6}Z)(?:-(?P<n>\d+))?\.json$")
_PART = re.compile(r"^part_\d+$")

#: Larger than any script (PRD 13.1: a bundle's text is under 2 MB).
MAX_SCRIPT_BYTES = 16 * 1024 * 1024

#: Characters no narration or prompt should hold: C0 controls but tab and
#: newline. They survive JSON and break the tools downstream of it.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

#: Serialises every write this screen makes, and `validate` from it: two
#: tabs saving at once must not read the same version and both write.
_WRITING = threading.Lock()


# -- the contract's bounds -------------------------------------------------------------


def length_bounds(model: type[BaseModel], name: str) -> tuple[int | None, int | None]:
    """`(min_length, max_length)` of a field, from the model's own metadata."""
    low = high = None
    for item in model.model_fields[name].metadata:
        low = getattr(item, "min_length", low)
        high = getattr(item, "max_length", high)
    return low, high


def number_floor(model: type[BaseModel], name: str) -> int | None:
    """The `ge` bound of a numeric field, from the model's own metadata."""
    floor = None
    for item in model.model_fields[name].metadata:
        floor = getattr(item, "ge", floor)
    return floor


def number_ceiling(model: type[BaseModel], name: str) -> int | None:
    """The `le` bound of a numeric field, from the model's own metadata."""
    ceiling = None
    for item in model.model_fields[name].metadata:
        ceiling = getattr(item, "le", ceiling)
    return ceiling


@dataclass(frozen=True)
class Bounds:
    low: int | None
    high: int | None


def field_bounds() -> dict[str, Bounds]:
    """The length bounds of each editable scene field, as the contract has them."""
    return {name: Bounds(*length_bounds(Scene, name)) for name in EDITABLE_FIELDS}


def chapter_bounds() -> dict[str, Bounds]:
    """The length bounds of a chapter's title and cliffhanger, as the contract has them."""
    return {name: Bounds(*length_bounds(Chapter, name)) for name in CHAPTER_FIELDS}


def fewest_scenes_per_chapter() -> int:
    return length_bounds(Chapter, "scenes")[0] or 0


def fewest_scenes() -> int:
    return number_floor(Plan, "total_scenes") or 0


def most_scenes_per_chapter() -> int | None:
    return length_bounds(Chapter, "scenes")[1]


def most_scenes() -> int | None:
    return number_ceiling(Plan, "total_scenes")


def most_in_scene() -> int | None:
    """How many characters a scene may name, as the contract bounds it."""
    return length_bounds(Scene, "characters_in_scene")[1]


# -- input -----------------------------------------------------------------------------


def normalise(text: str) -> str:
    """What is stored for what was typed: line breaks as `\\n` (a browser
    sends a textarea's as CRLF), NFC — the form the hashes are taken in —
    and no leading or trailing whitespace, which the contract strips anyway."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", text).strip()


def text_problem(name: str, text: str, redactor: Redactor) -> str | None:
    """Why `text` (already `normalise`d) cannot be `name`, in words, or None."""
    label = FIELD_LABELS[name]
    if not text:
        if name == "narration":
            return (
                "The narration cannot be empty. A scene with nothing to narrate is a cut "
                "scene: use Cut this scene instead."
            )
        return f"The {label.lower()} cannot be empty: every scene is drawn from one."
    return _bounded(
        label,
        text,
        field_bounds()[name],
        redactor,
        too_long="Cut it, or split the moment across two scenes: Add a scene after this one.",
    )


def chapter_text_problem(name: str, text: str, redactor: Redactor) -> str | None:
    """Why `text` (already `normalise`d) cannot be a chapter's `name`, or None.
    A blank cliffhanger is not refused here: whether the chapter owes one is
    said beside the form (`blank_cliffhanger_note`), and asked about."""
    label = CHAPTER_LABELS[name]
    if not text:
        if name == "title":
            return "The title cannot be empty: it goes on the chapter's title card."
        return None
    if name == "title" and "\n" in text:
        return "The title is one line: it goes on the chapter's title card."
    return _bounded(label, text, chapter_bounds()[name], redactor, too_long="Shorten it.")


def _bounded(label: str, text: str, bounds: Bounds, redactor: Redactor, *, too_long: str):
    """The checks every typed field gets: no control character, the
    contract's length bounds, and nothing shaped like a secret."""
    if _CONTROL.search(text):
        return f"The {label.lower()} holds a control character, which nothing downstream reads."
    if bounds.low is not None and len(text) < bounds.low:
        return (
            f"The {label.lower()} is {len(text)} characters; the contract needs at least "
            f"{bounds.low}."
        )
    if bounds.high is not None and len(text) > bounds.high:
        return (
            f"The {label.lower()} is {len(text):,} characters; the contract allows at most "
            f"{bounds.high}. {too_long}"
        )
    if redactor.redact(text) != text:
        return (
            f"The {label.lower()} holds what looks like a secret — an API key, a token or "
            "a password — which would be written into the bundle and sent on to "
            "production. Not saved."
        )
    return None


def locked(value: str | None, redactor: Redactor) -> bool:
    """Whether a stored value holds what looks like a secret. Such a field is
    never offered for editing: the page can only show it redacted, and saving
    what it shows would write the redaction marker over the text."""
    return bool(value) and redactor.redact(value) != value


# -- errors ----------------------------------------------------------------------------


class EditRefused(Exception):
    """An edit that was not made. Nothing was written."""

    def __init__(self, message: str, *, status: int = 409) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class NotEditable(EditRefused):
    """This bundle is not one the screen edits, and why."""


class StaleFingerprint(EditRefused):
    """`script.json` is not what the page read: it changed since."""

    def __init__(self, current: Snapshot) -> None:
        super().__init__(
            "script.json has changed since this page read it — in another tab, by hand, "
            "or by a run — so nothing was saved. Reload the page to edit the current "
            "file.",
            status=409,
        )
        self.current = current


class Unwritable(EditRefused):
    """The filesystem refused the write: nothing was changed.

    On Windows a file another program holds open — an editor, a sync client,
    a virus scanner — cannot be replaced, and `mnp_core.infra.files.replace`
    gives up after about 1.4 s; a read-only file or folder refuses at once.
    Raised as an ordinary refusal, so the page says so and keeps what was
    typed: an unhandled error was a bare 500, which HTMX drops without a word.
    """

    def __init__(self, exc: OSError, *, outcome: str = "nothing was saved") -> None:
        why = exc.strerror or type(exc).__name__
        super().__init__(
            f"script.json could not be written ({why}): it is read-only, or another "
            "program — an editor, a sync client, a virus scanner — is holding it open. "
            f"So {outcome}. Close it, or make it writable, and try again.",
            status=409,
        )


class LockedElsewhere(EditRefused):
    """Another writer holds the story's lock (`mnp_core.infra.lock`): a
    `mnp-story` in a terminal, a run this server did not start, another
    server. One writer per story folder, so nothing was changed."""

    def __init__(self, lock: dict, *, outcome: str = "nothing was saved") -> None:
        who = lock.get("command") or "another process"
        facts = [
            f"pid {lock['pid']}" if lock.get("pid") is not None else "",
            f"since {lock['since']}" if lock.get("since") else "",
        ]
        shown = ", ".join(f for f in facts if f)
        super().__init__(
            f"{who}{f' ({shown})' if shown else ''} is writing this story now, outside "
            f"this page, so {outcome}. Try again when it has finished.",
            status=409,
        )
        self.lock = lock


# -- where the edit goes ---------------------------------------------------------------


@dataclass
class Target:
    """The bundle a request edits, or why there is none."""

    story: StoryInfo
    part: PartInfo | None = None
    bundle: BundleInfo | None = None
    refusal: str = ""

    @property
    def path(self) -> Path | None:
        return self.bundle.path if self.bundle is not None else None

    @property
    def part_number(self) -> int | None:
        return self.part.number if self.part is not None else None


def locate(story: StoryInfo, part: int | None) -> Target:
    """The bundle of `story` (and of its part `part`, in a story in parts) the
    screen would edit, or a `Target` whose `refusal` says why not."""
    target = Target(story=story)
    if story.linked_out:
        target.refusal = "It is a link to a folder outside the stories root, so it is not read."
    elif story.kind == IN_PROGRESS:
        target.refusal = (
            "A run has checkpointed in this folder and has not written its bundle yet, so "
            "there is no script to edit. Once the run has written its bundle, it can be "
            "edited here."
        )
    elif story.kind == OUTLINE_ONLY:
        target.refusal = (
            "This is an outline — the blueprint and the arc outline — and it has no prose "
            "yet, so there are no scenes to edit."
        )
    elif story.kind == MULTIPART or story.parts:
        _locate_part(target, part)
    elif story.kind in (BUNDLE, INCOMPLETE) and story.bundles:
        # A single bundle, read or not: one that does not read is refused
        # with what is wrong, and — when its manifest reads — can still be
        # validated, which repairs what a hand edit most often breaks.
        _check_bundle(target, story.bundles[0])
    elif story.kind == INCOMPLETE:
        shown = "; ".join(story.all_problems[:3]) or "it does not read as a story"
        target.refusal = (
            f"This folder does not read as a story, so nothing in it is edited: {shown}."
        )
    else:
        target.refusal = "There is no bundle here to edit."
    return target


def _locate_part(target: Target, asked: int | None) -> None:
    story = target.story
    if story.ambiguous:
        target.refusal = (
            "This folder holds two stories — a single bundle at its root beside a story "
            "in parts — so which one an edit would change is not something this page can "
            "decide. Move whichever is not wanted out of the folder."
        )
        return
    if story.part_conflicts:
        target.refusal = (
            "Which bundles are this story's parts cannot be told — "
            + "; ".join(story.part_conflicts[:2])
            + ". mnp-story validate refuses the story until it can, so nothing here is "
            "edited either."
        )
        return
    numbers = [p.number for p in story.parts]
    written = [p.number for p in story.parts if p.bundle is not None]
    chosen = asked if asked in numbers else (written[0] if written else None)
    target.part = story.part(chosen)
    if target.part is None:
        target.refusal = (
            "No part of this story has been written yet, so there is nothing to edit."
        )
        return
    part = target.part
    if part.linked_out:
        target.refusal = (
            f"part_{part.number:02d}/ is a link out of the stories root, so it is not read."
        )
    elif part.bundle is None:
        target.refusal = (
            f"Part {part.number} has no bundle ({part.state_words}). There is nothing in it "
            "to edit until its prose is written."
        )
    elif part.status != "written":
        why = (
            "story.json, which says which parts are finished, does not list it"
            if part.status == "found"
            else f"story.json records it as {part.status}"
        )
        target.refusal = (
            f"Part {part.number} is not a finished part — {why} — so a later run may still "
            "rewrite it, and an edit could be lost. It is not edited here."
        )
    else:
        _check_bundle(target, part.bundle)


def _check_bundle(target: Target, bundle: BundleInfo) -> None:
    target.bundle = bundle
    if not bundle.loaded:
        shown = "; ".join(bundle.problems[:3]) or "it does not read"
        target.refusal = f"This bundle does not read, so it is not edited here: {shown}."


def offers_edit(story: StoryInfo) -> bool:
    """Whether the Library and Story screens offer the Edit screen for `story`:
    it has a written bundle that reads."""
    if story.linked_out or story.ambiguous or story.part_conflicts:
        return False
    if story.kind == BUNDLE:
        return bool(story.bundles) and story.bundles[0].loaded
    if story.kind == MULTIPART:
        return any(
            p.bundle is not None and p.bundle.loaded and p.status == "written"
            for p in story.parts
        )
    return False


def repairable(bundle: BundleInfo | None) -> bool:
    """Whether `validate`, run from the Edit screen, can repair `bundle`: its
    manifest reads — at a version the mnp-story beside this server knows,
    since both read `mnp_core`'s — and its script does not load. A hand cut
    that left `plan.total_scenes` behind is the commonest case, and
    `validate` re-derives exactly that."""
    return (
        bundle is not None
        and bundle.manifest is not None
        and bundle.manifest.bundle_version <= BUNDLE_VERSION
        and not bundle.loaded
    )


def offers_validate(story: StoryInfo) -> list[tuple[int | None, BundleInfo]]:
    """The bundles of `story` the Edit screen would offer to validate because
    their script does not load (`repairable`): `(part number or None, bundle)`.
    For the Library row and the Story screen's banner, which link there."""
    if story.linked_out or story.ambiguous:
        return []
    if story.kind == MULTIPART:
        return [
            (p.number, p.bundle)
            for p in story.parts
            if p.status == "written" and not p.linked_out and repairable(p.bundle)
        ]
    if story.kind in (BUNDLE, INCOMPLETE) and not story.parts and story.bundles:
        return [(None, story.bundles[0])] if repairable(story.bundles[0]) else []
    return []


# -- what is on disk -------------------------------------------------------------------


@dataclass(frozen=True)
class SceneChange:
    """How one scene differs from the last validation, by `mnp_core`'s hashes."""

    #: Not in the stamp at all: added by hand since.
    added: bool = False
    audio: bool = False
    image: bool = False
    #: The stamp predates the split audio and image hashes, so which half
    #: changed cannot be told until it is validated once.
    unsplit: bool = False


@dataclass
class Snapshot:
    """`script.json` and `bundle.json` as read in one go, with the fingerprint
    the page carries back."""

    bundle: Path
    raw: bytes
    data: dict
    script: Script
    manifest: BundleManifest
    hashes: BundleHashes

    @property
    def fingerprint(self) -> str:
        return fingerprint_of(self.raw)

    @property
    def edited(self) -> bool:
        """Whether `script.json` is no longer what was last validated."""
        return self.hashes.script != self.manifest.hashes.script

    def change(self, scene_id: str) -> SceneChange | None:
        stamped = self.manifest.hashes
        if scene_id not in stamped.scenes:
            return SceneChange(added=True, audio=True, image=True)
        if stamped.scenes[scene_id] == self.hashes.scenes.get(scene_id):
            return None
        if not stamped.audio or not stamped.images:
            return SceneChange(audio=True, image=True, unsplit=True)
        return SceneChange(
            audio=stamped.audio.get(scene_id) != self.hashes.audio.get(scene_id),
            image=stamped.images.get(scene_id) != self.hashes.images.get(scene_id),
        )

    @property
    def changed_ids(self) -> list[str]:
        """Scenes present and different from the stamp (added ones included)."""
        return [s.scene_id for s in self.script.scenes if self.change(s.scene_id)]

    @property
    def removed_ids(self) -> list[str]:
        """Scenes the stamp has and the script no longer does: cut."""
        present = {s.scene_id for s in self.script.scenes}
        return [sid for sid in self.manifest.hashes.scenes if sid not in present]

    @property
    def added_ids(self) -> list[str]:
        """Scenes the script has and the stamp does not: added since."""
        stamped = self.manifest.hashes.scenes
        return [s.scene_id for s in self.script.scenes if s.scene_id not in stamped]

    @property
    def stamp_problem(self) -> str | None:
        """Why the stamp cannot be trusted, as `mnp_core` (and so mnp-produce)
        decides it — or None."""
        return validation_problem(self.bundle, self.manifest)


def fingerprint_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _plain(path: Path) -> bool:
    """Whether `path` is itself, with no link anywhere in it: an edit to one
    story must never land in another through a link, inside the root or not.
    A path the platform cannot resolve at all (too long for Windows) is not."""
    try:
        return os.path.normcase(str(path.resolve())) == os.path.normcase(str(path.absolute()))
    except (OSError, RuntimeError, ValueError):
        return False


def check_folder(root: Path, bundle: Path) -> None:
    """Refuse a bundle folder that is a link, or leads out of the root: an
    edit or a re-stamp through it would change a bundle the page does not name."""
    if not inside(root, bundle) or not _plain(bundle):
        raise NotEditable(f"{bundle.name}/ is a link, so it is not edited or validated here.")


def check_validatable(root: Path, bundle: Path, *, doing: str = "validated") -> None:
    """Refuse a bundle `validate` should not be run on from here, nor edited:
    a folder that is a link, anything in it, its `.work/` or a `part_NN/` of
    it that leads out of the stories root (`library.link_out`) — mnp-story
    would read it, and the page shows what it reports — or a contract file
    that is a link, which `validate` rewrites. A story root is validated part
    by part, so each part folder is held to the same rule as the bundle.

    The Edit screen's reads go through this too (`read_snapshot`), so a save,
    a cut or a discard refuses exactly what `/api/validate` refuses — a
    `script.json.part` planted as a link out of the root included."""
    check_folder(root, bundle)
    try:
        shown = link_out(root, bundle)
    except (OSError, ValueError):
        shown = "."
    if shown is not None:
        raise NotEditable(
            f"{shown} is a link out of the stories root, so this bundle is not "
            f"{doing} here: mnp-story would read it."
        )
    try:
        parts = sorted(p for p in bundle.iterdir() if _PART.match(p.name) and p.is_dir())
    except (OSError, ValueError):
        parts = []
    for folder in (bundle, *parts):
        if folder != bundle and not _plain(folder):
            raise NotEditable(
                f"{folder.name}/ is a link, so this story is not {doing} here: validate "
                "rewrites the files in it."
            )
        for name in ("bundle.json", "script.json"):
            path = folder / name
            if path.exists() and not _plain(path):
                where = name if folder == bundle else f"{folder.name}/{name}"
                raise NotEditable(
                    f"{where} is a link, so this bundle is not {doing} here: validate "
                    "rewrites it."
                )


def read_snapshot(root: Path, bundle: Path) -> Snapshot:
    """Read the bundle as an edit sees it. Raises `NotEditable`, never a
    parser's exception.

    The manifest through `mnp_core`'s own reader (present, well-formed, a
    version this knows), the script through the contract model, and both
    named by the same `bundle_id` — the checks `load_bundle` makes. A bundle
    `validate` would not be run on (`check_validatable`: a folder, a file in
    it or in its `.work/` that is a link out of the root) is refused, and so
    is a contract file that is a link at all: an edit through it would change
    a file the page does not name.
    """
    check_validatable(root, bundle, doing="edited or validated")
    for name in ("bundle.json", "script.json"):
        path = bundle / name
        if not path.is_file():
            raise NotEditable(f"{name} is missing, so there is nothing to edit.")
        if not inside(root, path) or not _plain(path):
            raise NotEditable(f"{name} is a link, so it is not edited here.")
    script_path = bundle / "script.json"
    try:
        if script_path.stat().st_size > MAX_SCRIPT_BYTES:
            raise NotEditable("script.json is too large to be a script this screen edits.")
        raw = script_path.read_bytes()
    except OSError as exc:
        raise NotEditable(f"script.json could not be read: {exc.strerror}.") from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise NotEditable("script.json is not UTF-8 text.") from exc
    if text.startswith("\ufeff"):
        raise NotEditable(
            "script.json starts with a byte-order mark, which the contract's reader "
            "refuses. Save it as UTF-8 without one, then validate."
        )
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise NotEditable(f"script.json is not valid JSON: {_one_line(exc)}.") from exc
    if not isinstance(data, dict):
        raise NotEditable("script.json is not a JSON object.")
    try:
        manifest = read_manifest(bundle, program="mnp-web")
    except BundleError as exc:
        raise NotEditable(tidy(str(exc), root)) from exc
    try:
        script = Script.model_validate_json(text)
    except ValidationError as exc:
        raise NotEditable(
            f"script.json fails the contract, so it is not edited here: {describe_error(exc)}. "
            "Fix it by hand and validate."
        ) from exc
    try:
        check_bundle_id(bundle, manifest, script)
    except BundleError as exc:
        raise NotEditable(tidy(str(exc), root)) from exc
    return Snapshot(bundle, raw, data, script, manifest, compute_hashes(script))


def _one_line(exc: BaseException, limit: int = 200) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# -- the validated copies --------------------------------------------------------------


def edits_dir(root: Path, bundle: Path) -> Path:
    """`<bundle>/.work/edits`, refused if any part of it is a link."""
    work = bundle / ".work"
    target = bundle / EDITS_DIR
    for path in (work, target):
        if path.exists() and (not inside(root, path) or not _plain(path)):
            raise EditRefused(
                f"{path.relative_to(bundle).as_posix()}/ is a link, so no copy of the "
                "validated script can be kept there, and nothing was saved."
            )
    return target


def _key(path: Path) -> tuple[str, int] | None:
    match = _BACKUP.match(path.name)
    if not match:
        return None
    return match["when"], int(match["n"] or 1)


def backups(root: Path, bundle: Path) -> list[Path]:
    """The kept copies, newest first.

    Newest by when each was written (its mtime), the name only breaking a
    tie: the name is the wall clock's, and ten copies named by a clock that
    ran ahead — or copied in from a machine whose clock did — sorted after
    every copy taken since, which pruning then deleted the moment it was
    taken."""
    folder = bundle / EDITS_DIR
    if not folder.is_dir() or not inside(root, folder):
        return []
    found = []
    for path in folder.iterdir():
        key = _key(path)
        if key is None:
            continue
        try:
            if not path.is_file():
                continue
            mtime = path.stat().st_mtime_ns
        except OSError:
            continue
        found.append(((mtime, key), path))
    return [p for _, p in sorted(found, reverse=True)]


def _read_copy(path: Path) -> tuple[bytes, Script] | None:
    """A kept copy's bytes and script, or None for one that is not a plain
    file this screen would restore: a link, too large, or not a script."""
    try:
        if path.stat().st_size > MAX_SCRIPT_BYTES or not _plain(path):
            return None
        raw = path.read_bytes()
        return raw, Script.model_validate_json(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None


def undo_copy(root: Path, bundle: Path, manifest: BundleManifest) -> Path | None:
    """The newest kept copy that is exactly what `manifest` stamped — by
    content, the way staleness is decided — or None."""
    for path in backups(root, bundle):
        found = _read_copy(path)
        if found is None:
            continue
        _, script = found
        if script.bundle_id == manifest.bundle_id and (
            compute_hashes(script).script == manifest.hashes.script
        ):
            return path
    return None


def previous_copy(root: Path, bundle: Path, current: Snapshot) -> Path | None:
    """The newest kept copy of this bundle's script that is not what
    `script.json` holds now: the version from before the last edits.

    What a validation leaves no Discard for. `validate` re-stamps whatever it
    finds — a failing verdict included — so once it has run, the copy kept
    before the edits no longer matches the stamp, and Discard (`undo_copy`)
    will not offer it; this does, as a restore that then needs validating."""
    for path in backups(root, bundle):
        found = _read_copy(path)
        if found is None:
            continue
        raw, script = found
        if raw == current.raw or script.bundle_id != current.manifest.bundle_id:
            continue
        if compute_hashes(script).script == current.hashes.script:
            continue
        return path
    return None


def copy_taken_at(path: Path) -> datetime | None:
    """When a kept copy was taken, from its name — for the page to say."""
    key = _key(path)
    if key is None:
        return None
    try:
        return datetime.strptime(key[0], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def _first_copy(found: list[Path], bundle_id: str) -> Path | None:
    """The oldest kept copy that is this bundle's script: the first one this
    screen ever took, normally the script as the run wrote it."""
    for path in reversed(found):
        read = _read_copy(path)
        if read is not None and read[1].bundle_id == bundle_id:
            return path
    return None


def _prune(root: Path, bundle: Path, bundle_id: str, *, taken: Path) -> None:
    """Keep the `MAX_BACKUPS` newest copies, the one just `taken` — whatever
    order a clock put it in — and the first ever kept; remove the rest."""
    found = backups(root, bundle)
    keep = set(found[:MAX_BACKUPS]) | {taken}
    first = _first_copy(found, bundle_id)
    if first is not None:
        keep.add(first)
    for old in found:
        if old not in keep:
            with contextlib.suppress(OSError):
                old.unlink()


def _keep_validated(root: Path, current: Snapshot) -> None:
    """Before the first edit after a validation, copy the validated script."""
    if current.edited:
        return  # not the validated file: that one was kept before the first edit
    folder = edits_dir(root, current.bundle)
    if undo_copy(root, current.bundle, current.manifest) is not None:
        return  # already kept (a discard restored it, and this edits it again)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = folder / f"script.{stamp}.json"
    n = 1
    while target.exists() or target.is_symlink():
        n += 1
        target = folder / f"script.{stamp}-{n}.json"
    _write_bytes(target, current.raw)
    _prune(root, current.bundle, current.manifest.bundle_id, taken=target)


# -- writing ---------------------------------------------------------------------------


def dumps(payload: dict) -> str:
    """`script.json` as mnp-story writes it (`mnp_core.models.bundle.write_bundle`)."""
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _write_text(target: Path, text: str) -> None:
    """A temporary file beside `target`, created under a random name and
    moved over it — the way every bundle file is written, so a reader never
    sees half of one and a link at a guessable name is never written
    through. Text mode exactly as mnp-story writes, so the bytes are the ones
    it would write here."""
    files.write_text(target, text)


def _write_bytes(target: Path, raw: bytes) -> None:
    files.write_bytes(target, raw)


def _checked(payload: dict) -> str:
    """The payload as it would be written, once the contract accepts it."""
    text = dumps(payload)
    try:
        Script.model_validate_json(text)
    except ValidationError as exc:
        raise EditRefused(
            f"The contract refuses the result, so nothing was saved: {describe_error(exc)}.",
            status=422,
        ) from exc
    return text


def _find(data: dict, scene_id: str) -> tuple[int, int] | None:
    for ci, chapter in enumerate(data.get("chapters") or []):
        for si, scene in enumerate((chapter or {}).get("scenes") or []):
            if isinstance(scene, dict) and str(scene.get("scene_id", "")).strip() == scene_id:
                return ci, si
    return None


@contextlib.contextmanager
def exclusive(
    supervisor, bundle: Path, why: str, *, validating: bool = False
) -> Iterator[None]:
    """One writer at a time, and no run on `bundle` meanwhile: raises
    `mnp_web.runs.Conflict` when a run this server started is active on it,
    and `LockedElsewhere` when any other writer holds the story's lock — a
    terminal `mnp-story`, another server (`mnp_core.infra.lock`, the lock
    every mnp-story writer takes, on the story's root for a part).

    Here the lock is only looked at (`probe`, which writes nothing), so a
    holder is named before any work. The write itself takes it (`_commit`);
    `validate` takes it in its own process, so held here it would refuse
    its own validation (`validating`: the refusal's words) — a holder that
    arrives in between is refused by the child (`StoryLocked`)."""
    with _WRITING, supervisor.hold(bundle, why):
        held = probe_lock(bundle)
        if held["held"] and not held["this_process"]:
            raise LockedElsewhere(
                held,
                outcome="it was not validated" if validating else "nothing was saved",
            )
        yield


def _current(root: Path, bundle: Path, fingerprint: str | None) -> Snapshot:
    current = read_snapshot(root, bundle)
    if not fingerprint:
        raise EditRefused(
            "The page did not say which version of script.json it read, so nothing was "
            "saved. Reload it and try again.",
            status=400,
        )
    if current.fingerprint != fingerprint:
        raise StaleFingerprint(current)
    return current


def _unchanged(root: Path, bundle: Path, current: Snapshot) -> None:
    """Refuse if `script.json` is no longer the bytes `current` was read
    from. `_WRITING` and `Supervisor.hold` keep this server's own writers
    out, and the story's writer lock `_commit` holds around this keeps out
    every other mnp-story writer — a `validate` or `generate` in a
    terminal, a run or an Edit save of a second server. A program that
    takes no lock — an editor saving, a sync client — is not kept out, and
    between the read and the write its change would otherwise be
    overwritten without a word. Checked last, just before the replace, so
    the window left is the rename itself — which no platform here can make
    conditional."""
    try:
        now = (bundle / "script.json").read_bytes()
    except OSError as exc:
        raise NotEditable(f"script.json could not be read again: {exc.strerror}.") from exc
    if now != current.raw:
        raise StaleFingerprint(read_snapshot(root, bundle))


def _commit(
    root: Path, bundle: Path, current: Snapshot, content: str | bytes, *, outcome: str
) -> None:
    """Keep the validated copy, check nothing changed underneath, and replace
    `script.json` with `content`. The expensive work — the contract check,
    the copies — is done before the last comparison.

    Under the story's writer lock (`mnp_core.infra.lock`, on the story's root
    for a part), the one every mnp-story writer takes: a terminal `generate`
    or `validate` that took it since `exclusive` looked is a refusal here,
    before anything is written. Taken only around the write, so an edit that
    is refused, or changes nothing, touches nothing at all."""
    target = bundle / "script.json"
    try:
        lock = StoryLock(bundle, command="mnp-web edit").acquire()
    except StoryLocked as exc:
        raise LockedElsewhere(exc.as_json(), outcome=outcome) from exc
    except MnpError as exc:
        raise NotEditable(f"{exc} So {outcome}.") from exc
    try:
        _keep_validated(root, current)
        _unchanged(root, bundle, current)
        if isinstance(content, bytes):
            _write_bytes(target, content)
        else:
            _write_text(target, content)
    except OSError as exc:
        raise Unwritable(exc, outcome=outcome) from exc
    finally:
        lock.release()


@dataclass
class Saved:
    snapshot: Snapshot
    #: The fields that changed; empty when the text was what the file held.
    changed: list[str] = field(default_factory=list)


def save_scene(
    root: Path,
    bundle: Path,
    scene_id: str,
    *,
    fingerprint: str | None,
    values: dict[str, str],
    supervisor,
    redactor: Redactor,
) -> Saved:
    """Replace the given fields of one scene. `values` are `normalise`d and
    checked (`text_problem`) by the caller; only those that differ from what
    the file holds are written."""
    if not SCENE_ID_RE.fullmatch(scene_id):
        raise EditRefused(f"{scene_id!r} is not a scene id.", status=404)
    with exclusive(supervisor, bundle, "an edit is being saved"):
        current = _current(root, bundle, fingerprint)
        where = _find(current.data, scene_id)
        if where is None:
            raise EditRefused(f"Scene {scene_id} is not in this script.", status=404)
        ci, si = where
        scene = current.script.chapters[ci].scenes[si]
        changed = []
        for name, value in values.items():
            stored = getattr(scene, name)
            if normalise(stored) == value:
                continue
            if locked(stored, redactor):
                raise EditRefused(
                    f"The {FIELD_LABELS[name].lower()} of scene {scene_id} holds what looks "
                    "like a secret, so it is not edited here: edit script.json by hand.",
                    status=422,
                )
            changed.append(name)
        if not changed:
            return Saved(current)
        payload = copy.deepcopy(current.data)
        target = payload["chapters"][ci]["scenes"][si]
        for name in changed:
            target[name] = values[name]
        text = _checked(payload)
        _commit(root, bundle, current, text, outcome="nothing was saved")
        return Saved(read_snapshot(root, bundle), changed)


def delete_scene(
    root: Path,
    bundle: Path,
    scene_id: str,
    *,
    fingerprint: str | None,
    supervisor,
) -> Snapshot:
    """Cut one scene from its chapter. Its id is never reused: the gap stays.

    `plan.total_scenes` goes down with it — the one field the contract itself
    derives from the scene list, and checks against it. The counts the prose
    decides (`total_words`, the narration estimate) are `validate`'s to re-derive.
    """
    if not SCENE_ID_RE.fullmatch(scene_id):
        raise EditRefused(f"{scene_id!r} is not a scene id.", status=404)
    with exclusive(supervisor, bundle, "a scene is being cut"):
        current = _current(root, bundle, fingerprint)
        where = _find(current.data, scene_id)
        if where is None:
            raise EditRefused(f"Scene {scene_id} is not in this script.", status=404)
        ci, si = where
        chapter = current.script.chapters[ci]
        floor = fewest_scenes_per_chapter()
        if len(chapter.scenes) - 1 < floor:
            raise EditRefused(
                f"{chapter.chapter_id} has {len(chapter.scenes)} scenes, and the contract "
                f"needs at least {floor} in every chapter, so none can be cut from it.",
                status=422,
            )
        total = len(current.script.scenes)
        if total - 1 < fewest_scenes():
            raise EditRefused(
                f"This script has {total} scenes, and the contract needs at least "
                f"{fewest_scenes()}, so none can be cut from it.",
                status=422,
            )
        payload = copy.deepcopy(current.data)
        del payload["chapters"][ci]["scenes"][si]
        if isinstance(payload.get("plan"), dict):
            payload["plan"]["total_scenes"] = total - 1
        text = _checked(payload)
        _commit(root, bundle, current, text, outcome="nothing was cut")
        return read_snapshot(root, bundle)


# -- the ids a scene added may not take --------------------------------------------------


def scene_ids_in(data: object) -> set[str]:
    """Every scene id a script's JSON names, read loosely: a kept copy that no
    longer loads, or one from an older contract, still says which ids it held."""
    found: set[str] = set()
    chapters = data.get("chapters") if isinstance(data, dict) else None
    for chapter in chapters if isinstance(chapters, list) else []:
        scenes = chapter.get("scenes") if isinstance(chapter, dict) else None
        for scene in scenes if isinstance(scenes, list) else []:
            sid = scene.get("scene_id") if isinstance(scene, dict) else None
            if isinstance(sid, str) and SCENE_ID_RE.fullmatch(sid.strip()):
                found.add(sid.strip())
    return found


def _loose_json(root: Path, path: Path) -> object:
    """A JSON file inside the root, not a link and not oversized, or None."""
    try:
        if (
            not path.is_file()
            or not inside(root, path)
            or not _plain(path)
            or path.stat().st_size > MAX_SCRIPT_BYTES
        ):
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _manifest_ids(manifest: object) -> set[str]:
    """The ids a manifest's JSON names: its per-scene hashes (the scenes it
    stamped, a scene cut since included) and the earlier parts' ids it
    records (`BundlePart.prior_scene_ids`, through `mnp_core`'s own reader)."""
    if not isinstance(manifest, dict):
        return set()
    hashes = manifest.get("hashes")
    stamped = hashes.get("scenes") if isinstance(hashes, dict) else None
    part = manifest.get("part")
    prior = part.get("prior_scene_ids") if isinstance(part, dict) else None
    ids = {str(s) for s in stamped} if isinstance(stamped, dict) else set()
    ids |= set(expand_scene_ids(prior if isinstance(prior, list) else []))
    return {s for s in ids if SCENE_ID_RE.fullmatch(s)}


def ids_in_bundle(root: Path, bundle: Path) -> set[str]:
    """Every scene id this bundle holds or has held, as far as its files say:
    `script.json`, the ids `bundle.json` stamped and records of the parts
    before it, and every validated copy kept in `.work/edits/`."""
    ids = scene_ids_in(_loose_json(root, bundle / "script.json"))
    ids |= _manifest_ids(_loose_json(root, bundle / "bundle.json"))
    for kept in backups(root, bundle):
        ids |= scene_ids_in(_loose_json(root, kept))
    return ids


def ids_in_story(root: Path, bundles: Iterable[Path]) -> set[str]:
    """`ids_in_bundle` over every bundle of a story: its parts share one
    sequence of scene ids, so an id held in any part is held in all."""
    ids: set[str] = set()
    for bundle in bundles:
        ids |= ids_in_bundle(root, bundle)
    return ids


def next_scene_id(after: str, taken: Iterable[str]) -> str | None:
    """The id a scene added after `after` gets: the next letter suffix of its
    number that no scene has held — `0097` → `0097a`, after `0097a` → `0097b`
    — or None when all twenty-six are taken. Placed by array position, so
    `0097b` may sit before `0097a`: order is the array's, the id an identity."""
    held = set(taken)
    base = after[:4]
    for letter in string.ascii_lowercase:
        if base + letter not in held:
            return base + letter
    return None


# -- looks ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LookOption:
    """One look a scene may draw a character in, as the contract carries it."""

    variant_id: str
    from_chapter: str
    delta: str = ""
    appearance: str = ""
    #: `v1`, the blueprint's look.
    first: bool = False


@dataclass
class CastChoice:
    """One character of the script, as the cast form offers them for a scene."""

    character_id: str
    name: str
    tier: str
    role: str | None
    checked: bool
    #: The looks the contract lets this scene name (`Character.variants_at`).
    options: list[LookOption]
    #: The look shown chosen: a variant id, or "" for none named.
    chosen: str
    #: The scene names no look for them now: "none named" is offered, and kept
    #: unless another is chosen.
    offer_none: bool
    #: Where `chosen` came from, in words.
    source: str = ""
    #: Looks that begin after this scene's chapter, which it may not name yet.
    later: list[LookOption] = field(default_factory=list)


def _option(variant) -> LookOption:
    return LookOption(
        variant_id=variant.variant_id,
        from_chapter=variant.from_chapter,
        delta=variant.appearance_delta or "",
        appearance=variant.appearance,
        first=variant.variant_id == "v1",
    )


def nearest_look(
    script: Script,
    chapter_index: int,
    upto: int,
    character_id: str,
    earlier: Sequence[Script] = (),
) -> tuple[str, str] | None:
    """`(scene_id, variant_id)` of the nearest scene before position `upto` of
    chapter `chapter_index` that draws `character_id` in a named look — then
    the chapters before it, then the earlier parts', newest first. A copy of
    what a scene already says, never a look worked out here."""
    chapters = script.chapters
    ordered = [s for part in earlier for s in part.scenes]
    ordered += [s for c in chapters[:chapter_index] for s in c.scenes]
    ordered += chapters[chapter_index].scenes[:upto]
    for scene in reversed(ordered):
        if character_id in scene.character_variants:
            return scene.scene_id, scene.character_variants[character_id]
    return None


def cast_choices(
    script: Script,
    chapter_index: int,
    *,
    scene: Scene | None,
    upto: int,
    earlier: Sequence[Script] = (),
    typed_cast: Sequence[str] | None = None,
    typed_looks: dict[str, str] | None = None,
) -> list[CastChoice]:
    """Every character of the script, as the cast form offers them for
    `scene` (None: a scene about to be added at position `upto`).

    Each is offered the looks the contract lets a scene of this chapter name
    (`Character.variants_at`). The look shown chosen is what the scene
    already names for them; for someone the scene does not show, the look the
    nearest earlier scene draws them in (`nearest_look`), copied — unless a
    newer look has begun since, in a chapter before this one: that scene may
    be chapters back, and the story side draws the latest look begun by a
    scene (`appearance.variant_maps`), which `validate` would note the older
    one against. Then, and when no earlier scene names one, the latest look
    begun by this chapter (`Character.variant_for`: the look the chapter ends
    in), which is what production falls back to for a scene that names none —
    and so too when the nearest earlier scene is an earlier part's, in a look
    this bundle does not carry (a bundle carries at most four per character,
    chosen for its own chapters), which is said so.
    A newer look begun in this same chapter does not override the copy: it
    may begin after this scene. A character already in the scene with no
    look named keeps "none named" as the default, so saving an unchanged form
    changes nothing."""
    chapter = script.chapters[chapter_index]
    chapter_id = chapter.chapter_id
    in_scene = list(scene.characters_in_scene) if scene is not None else []
    named = dict(scene.character_variants) if scene is not None else {}
    checked = set(typed_cast) if typed_cast is not None else set(in_scene)
    out: list[CastChoice] = []
    for character in script.characters:
        cid = character.character_id
        begun = character.variants_at(chapter_id)
        options = [_option(v) for v in begun]
        later = [_option(v) for v in character.variants if v not in begun]
        ids = [o.variant_id for o in options]
        carried = {v.variant_id for v in character.variants}
        offer_none = cid in in_scene and cid not in named
        chosen, source = "", ""
        if typed_looks is not None and cid in typed_looks:
            chosen = typed_looks[cid] if typed_looks[cid] in ids else ""
            offer_none = offer_none or not chosen
            source = "as you chose it"
        elif cid in named:
            chosen, source = named[cid], "as the scene has it"
        elif offer_none:
            source = "the scene names no look for them"
        elif options:
            found = nearest_look(script, chapter_index, upto, cid, earlier)
            active = character.variant_for(chapter_id)
            latest = active.variant_id if active is not None else ids[-1]
            if (
                found is not None
                and found[1] in ids
                and (found[1] == latest or active is None or active.from_chapter == chapter_id)
            ):
                chosen, source = found[1], f"as scene {found[0]} draws them"
            elif found is not None and found[1] in ids:
                chosen = latest
                source = (
                    f"the latest look begun by {chapter_id}: scene {found[0]} draws them as "
                    f"{found[1]}, but {latest} has applied since {active.from_chapter}"
                )
            elif found is not None and found[1] not in carried:
                # An earlier part's look this bundle does not carry: a bundle
                # carries at most four per character, chosen for its own
                # chapters (PRD 8.3), so it cannot be copied.
                chosen = latest
                source = (
                    f"the latest look this bundle carries, begun by {chapter_id}: scene "
                    f"{found[0]} draws them as {found[1]}, which this bundle does not carry "
                    "(a bundle carries at most four looks per character)"
                )
            else:
                chosen = latest
                source = (
                    "no earlier scene names a look for them: the latest look begun by "
                    f"{chapter_id}, as production would pick"
                )
        out.append(
            CastChoice(
                character_id=cid,
                name=character.name,
                tier=character.tier,
                role=character.role,
                checked=cid in checked,
                options=options,
                chosen=chosen,
                offer_none=offer_none,
                source=source,
                later=later,
            )
        )
    return out


def parse_looks(values: Iterable[str]) -> dict[str, str]:
    """The cast form's look choices, each sent as `character_id=variant_id`
    (`character_id=` for none named)."""
    out: dict[str, str] = {}
    for value in values:
        cid, sep, vid = str(value).partition("=")
        if sep and cid.strip():
            out[cid.strip()] = vid.strip()
    return out


def cast_problem(
    script: Script, chapter_id: str, cast: Sequence[str], looks: dict[str, str]
) -> str | None:
    """Why `cast`, with `looks`, cannot be a scene of `chapter_id`, or None:
    someone the script does not list, more than the contract lets a scene
    name, or a look the contract refuses there (`Character.variants_at`)."""
    known: dict[str, Character] = {c.character_id: c for c in script.characters}
    unknown = [cid for cid in cast if cid not in known]
    if unknown:
        return (
            f"{', '.join(unknown)} {'is' if len(unknown) == 1 else 'are'} not in this "
            "script's cast, so no scene can show them."
        )
    most = most_in_scene()
    if most is not None and len(cast) > most:
        return (
            f"{len(cast)} characters were chosen; the contract lets a scene name at most "
            f"{most}. Leave the rest out, or describe them in the image prompt."
        )
    for cid in cast:
        vid = looks.get(cid) or ""
        if not vid:
            continue
        character = known[cid]
        if vid in {v.variant_id for v in character.variants_at(chapter_id)}:
            continue
        look = next((v for v in character.variants if v.variant_id == vid), None)
        if look is None:
            return f"{character.name} has no look {vid}."
        return (
            f"{character.name}'s look {vid} begins at {look.from_chapter}, after "
            f"{chapter_id}: the contract refuses a look before its chapter, so a scene "
            "here cannot be drawn in it."
        )
    return None


def _cast_values(
    current_cast: Sequence[str], chosen: Sequence[str], looks: dict[str, str]
) -> tuple[list[str], dict[str, str]]:
    """`characters_in_scene` and `character_variants` for a scene: whoever
    stays keeps their place, whoever joins follows in the order offered."""
    wanted = list(dict.fromkeys(chosen))
    cast = [c for c in current_cast if c in wanted] + [
        c for c in wanted if c not in current_cast
    ]
    return cast, {cid: looks[cid] for cid in cast if looks.get(cid)}


# -- a scene's cast ----------------------------------------------------------------------


def save_cast(
    root: Path,
    bundle: Path,
    scene_id: str,
    *,
    fingerprint: str | None,
    cast: Sequence[str],
    looks: dict[str, str],
    supervisor,
) -> Saved:
    """Replace one scene's `characters_in_scene` and `character_variants`.

    Nothing else in the scene moves — its image prompt says what it says, and
    the page says so. A cast change stales the scene's image (the contract's
    image hash covers both fields) and keeps its MP3."""
    if not SCENE_ID_RE.fullmatch(scene_id):
        raise EditRefused(f"{scene_id!r} is not a scene id.", status=404)
    with exclusive(supervisor, bundle, "a scene's cast is being saved"):
        current = _current(root, bundle, fingerprint)
        where = _find(current.data, scene_id)
        if where is None:
            raise EditRefused(f"Scene {scene_id} is not in this script.", status=404)
        ci, si = where
        chapter = current.script.chapters[ci]
        scene = chapter.scenes[si]
        wanted = list(dict.fromkeys(cast))
        problem = cast_problem(current.script, chapter.chapter_id, wanted, looks)
        if problem:
            raise EditRefused(problem, status=422)
        new_cast, variants = _cast_values(scene.characters_in_scene, wanted, looks)
        if new_cast == list(scene.characters_in_scene) and variants == dict(
            scene.character_variants
        ):
            return Saved(current)
        payload = copy.deepcopy(current.data)
        target = payload["chapters"][ci]["scenes"][si]
        target["characters_in_scene"] = new_cast
        target["character_variants"] = variants
        text = _checked(payload)
        _commit(root, bundle, current, text, outcome="nothing was saved")
        return Saved(read_snapshot(root, bundle), ["characters_in_scene", "character_variants"])


# -- a scene added ---------------------------------------------------------------------


def insert_scene(
    root: Path,
    bundle: Path,
    after: str,
    *,
    fingerprint: str | None,
    values: dict[str, str],
    cast: Sequence[str],
    looks: dict[str, str],
    taken: Iterable[str],
    supervisor,
) -> tuple[Snapshot, str]:
    """Add a scene right after `after`, in its chapter. Returns the bundle as
    it now reads and the new scene's id.

    `values` are its `narration` and `image_prompt`, `normalise`d and checked
    (`text_problem`) by the caller. Its id is the next free letter suffix of
    `after` (`next_scene_id`) among `taken` — the ids the story's other
    bundles and records hold, which the caller gathers — and every id this
    bundle holds or has held, read again here under the lock. It is drawn in
    the beat of the scene it follows (`beat_index`, copied), with no emphasis.
    `plan.total_scenes` goes up with it, as the contract checks; the counts
    the prose decides are `validate`'s to re-derive."""
    if not SCENE_ID_RE.fullmatch(after):
        raise EditRefused(f"{after!r} is not a scene id.", status=404)
    with exclusive(supervisor, bundle, "a scene is being added"):
        current = _current(root, bundle, fingerprint)
        where = _find(current.data, after)
        if where is None:
            raise EditRefused(f"Scene {after} is not in this script.", status=404)
        ci, si = where
        chapter = current.script.chapters[ci]
        refusal = insert_refusal(current, ci)
        if refusal:
            raise EditRefused(refusal, status=422)
        wanted = list(dict.fromkeys(cast))
        problem = cast_problem(current.script, chapter.chapter_id, wanted, looks)
        if problem:
            raise EditRefused(problem, status=422)
        held = set(taken) | ids_in_bundle(root, bundle)
        new_id = next_scene_id(after, held)
        if new_id is None:
            raise EditRefused(
                f"Every letter after {after[:4]} — {after[:4]}a to {after[:4]}z — is an id "
                "a scene of this story holds or has held, and an id is never reused, so no "
                "scene can be added here. Add it after another scene.",
                status=422,
            )
        new_cast, variants = _cast_values([], wanted, looks)
        scene: dict = {
            "scene_id": new_id,
            "narration": values["narration"],
            "image_prompt": values["image_prompt"],
            "characters_in_scene": new_cast,
            "character_variants": variants,
        }
        payload = copy.deepcopy(current.data)
        scenes = payload["chapters"][ci]["scenes"]
        beat = scenes[si].get("beat_index") if isinstance(scenes[si], dict) else None
        if isinstance(beat, int) and not isinstance(beat, bool):
            scene["beat_index"] = beat
        scenes.insert(si + 1, scene)
        if isinstance(payload.get("plan"), dict):
            payload["plan"]["total_scenes"] = len(current.script.scenes) + 1
        text = _checked(payload)
        _commit(root, bundle, current, text, outcome="nothing was added")
        return read_snapshot(root, bundle), new_id


def insert_refusal(snapshot: Snapshot, chapter_index: int) -> str:
    """Why no scene can be added to this chapter, from the contract's own
    ceilings: a chapter already holding the most scenes it may, or a script
    holding the most in all — or ""."""
    chapter = snapshot.script.chapters[chapter_index]
    most = most_scenes_per_chapter()
    if most is not None and len(chapter.scenes) + 1 > most:
        return (
            f"{chapter.chapter_id} has {len(chapter.scenes)} scenes, the most the contract "
            "allows in a chapter, so none can be added to it."
        )
    top = most_scenes()
    total = len(snapshot.script.scenes)
    if top is not None and total + 1 > top:
        return (
            f"This script has {total:,} scenes, the most the contract allows, so none can "
            "be added to it."
        )
    return ""


# -- a chapter's title and cliffhanger ---------------------------------------------------


def owes_cliffhanger(snapshot: Snapshot, chapter_id: str) -> bool:
    """Whether validate's chapter-endings check judges this chapter: every
    chapter but the story's last — a part's last included when the story goes
    on past it (`BundlePart.is_last`, the contract's own answer). Stated here
    only to say what a blank cliffhanger will bring, as the gate report says
    it (`reports.CLIFFHANGERS`); the verdict is validate's."""
    chapters = snapshot.script.chapters
    last = bool(chapters) and chapters[-1].chapter_id == chapter_id
    return not (last and snapshot.manifest.part.is_last)


def blank_cliffhanger_note(snapshot: Snapshot, chapter_id: str) -> str:
    """What validate will report of this chapter with no cliffhanger, in words."""
    part = snapshot.manifest.part
    chapters = snapshot.script.chapters
    last = bool(chapters) and chapters[-1].chapter_id == chapter_id
    if not owes_cliffhanger(snapshot, chapter_id):
        return (
            f"{chapter_id} is the story's last chapter, which owes no cliffhanger: validate "
            "does not ask for one here, so leaving it blank changes no check."
        )
    why = (
        f" — this one too, though it ends part {part.number}: the story goes on in part "
        f"{part.number + 1}, and the hook is what carries a viewer into it"
        if last
        else ""
    )
    return (
        f"Left blank, {chapter_id} ends without a cliffhanger, and validate reports it under "
        f"Chapter endings: every chapter but the story's last should end on a hook{why}. "
        "It is a soft check — the verdict is at best pass with warnings, and fail under a "
        "policy that fails soft checks too (validate --strict, or a run's --gate-failure "
        "fail) — and no rewrite of the prose adds one: the hook is this field."
    )


class BlankCliffhanger(EditRefused):
    """A cliffhanger the chapter owes, blanked without saying so was meant."""

    def __init__(self, note: str) -> None:
        super().__init__(
            f"{note} Nothing was saved: tick “Leave it without a cliffhanger” to blank it "
            "anyway.",
            status=422,
        )


def _chapter_at(data: dict, chapter_id: str) -> int | None:
    for ci, chapter in enumerate(data.get("chapters") or []):
        if isinstance(chapter, dict) and str(chapter.get("chapter_id", "")).strip() == (
            chapter_id
        ):
            return ci
    return None


def save_chapter(
    root: Path,
    bundle: Path,
    chapter_id: str,
    *,
    fingerprint: str | None,
    values: dict[str, str],
    blank_confirmed: bool,
    supervisor,
    redactor: Redactor,
) -> Saved:
    """Replace a chapter's `title` and `cliffhanger`. `values` are
    `normalise`d and checked (`chapter_text_problem`) by the caller; only
    those that differ from what the file holds are written. A blank
    cliffhanger is removed from the chapter, as mnp-story writes one it does
    not have — and, when the chapter owes one (`owes_cliffhanger`), only
    with `blank_confirmed` (`BlankCliffhanger`)."""
    if not CHAPTER_ID_RE.fullmatch(chapter_id):
        raise EditRefused(f"{chapter_id!r} is not a chapter id.", status=404)
    with exclusive(supervisor, bundle, "a chapter is being saved"):
        current = _current(root, bundle, fingerprint)
        ci = _chapter_at(current.data, chapter_id)
        if ci is None:
            raise EditRefused(f"{chapter_id} is not in this script.", status=404)
        chapter = current.script.chapters[ci]
        changed = []
        for name, value in values.items():
            stored = getattr(chapter, name) or ""
            if normalise(stored) == value:
                continue
            if locked(stored, redactor):
                raise EditRefused(
                    f"The {CHAPTER_LABELS[name].lower()} of {chapter_id} holds what looks "
                    "like a secret, so it is not edited here: edit script.json by hand.",
                    status=422,
                )
            changed.append(name)
        if not changed:
            return Saved(current)
        if (
            "cliffhanger" in changed
            and not values["cliffhanger"]
            and owes_cliffhanger(current, chapter_id)
            and not blank_confirmed
        ):
            raise BlankCliffhanger(blank_cliffhanger_note(current, chapter_id))
        payload = copy.deepcopy(current.data)
        target = payload["chapters"][ci]
        for name in changed:
            if name == "cliffhanger" and not values[name]:
                target.pop("cliffhanger", None)
            else:
                target[name] = values[name]
        text = _checked(payload)
        _commit(root, bundle, current, text, outcome="nothing was saved")
        return Saved(read_snapshot(root, bundle), changed)


def chapters_changed(snapshot: Snapshot, kept: Path | None) -> list[str]:
    """The chapters whose title or cliffhanger differs from `kept`, the
    validated copy kept before the first edit (`undo_copy`) — the stamp
    hashes no chapter text, so only that copy can say. Empty without one."""
    if not snapshot.edited:
        return []
    found = _read_copy(kept) if kept is not None else None
    if found is None:
        return []
    before = {c.chapter_id: (c.title, c.cliffhanger or "") for c in found[1].chapters}
    return [
        c.chapter_id
        for c in snapshot.script.chapters
        if c.chapter_id in before and before[c.chapter_id] != (c.title, c.cliffhanger or "")
    ]


def discard(root: Path, bundle: Path, *, fingerprint: str | None, supervisor) -> Snapshot:
    """Put back the validated copy kept before the first edit."""
    with exclusive(supervisor, bundle, "edits are being discarded"):
        current = _current(root, bundle, fingerprint)
        if not current.edited:
            raise EditRefused(
                "There is nothing to discard: script.json is what was last validated."
            )
        kept = undo_copy(root, bundle, current.manifest)
        if kept is None:
            raise EditRefused(
                "No copy of the validated script.json is kept here — the edits were made "
                "outside this screen, or the copy is gone — so they cannot be discarded "
                "from it. Validate the edits, or restore script.json by hand."
            )
        try:
            content = kept.read_bytes()
        except OSError as exc:
            raise Unwritable(exc, outcome="nothing was discarded") from exc
        _commit(root, bundle, current, content, outcome="nothing was discarded")
        return read_snapshot(root, bundle)


def restore(
    root: Path, bundle: Path, *, fingerprint: str | None, supervisor
) -> tuple[Snapshot, Path]:
    """Put back the version kept before the last edits (`previous_copy`),
    over a script that is what was last validated.

    For after a validation, which leaves no Discard: a cut a promised answer
    cited, validated and stamped `fail`, cannot be undone on this screen any
    other way. It is an edit like any other — the validated script is kept
    first, so Discard undoes the restore — and the bundle needs validating
    after it, which the page says."""
    with exclusive(supervisor, bundle, "a kept copy is being restored"):
        current = _current(root, bundle, fingerprint)
        if current.edited:
            raise EditRefused(
                "script.json has edits since its last validation, so no earlier version is "
                "restored over them: discard them or validate them first. Nothing was "
                "restored."
            )
        kept = previous_copy(root, bundle, current)
        if kept is None:
            raise EditRefused(
                "No earlier version of script.json is kept here to restore, so nothing was "
                "restored."
            )
        try:
            content = kept.read_bytes()
        except OSError as exc:
            raise Unwritable(exc, outcome="nothing was restored") from exc
        _commit(root, bundle, current, content, outcome="nothing was restored")
        return read_snapshot(root, bundle), kept


__all__ = [
    "CHAPTER_FIELDS",
    "CHAPTER_LABELS",
    "EDITABLE_FIELDS",
    "EDITS_DIR",
    "FIELD_LABELS",
    "MAX_BACKUPS",
    "BlankCliffhanger",
    "Bounds",
    "CastChoice",
    "EditRefused",
    "LockedElsewhere",
    "LookOption",
    "NotEditable",
    "Saved",
    "SceneChange",
    "Snapshot",
    "StaleFingerprint",
    "Target",
    "Unwritable",
    "backups",
    "blank_cliffhanger_note",
    "cast_choices",
    "cast_problem",
    "chapter_bounds",
    "chapter_text_problem",
    "chapters_changed",
    "check_folder",
    "check_validatable",
    "copy_taken_at",
    "delete_scene",
    "discard",
    "dumps",
    "exclusive",
    "fewest_scenes",
    "fewest_scenes_per_chapter",
    "field_bounds",
    "fingerprint_of",
    "ids_in_bundle",
    "ids_in_story",
    "insert_refusal",
    "insert_scene",
    "length_bounds",
    "locate",
    "locked",
    "most_in_scene",
    "most_scenes",
    "most_scenes_per_chapter",
    "nearest_look",
    "next_scene_id",
    "normalise",
    "number_ceiling",
    "number_floor",
    "offers_edit",
    "offers_validate",
    "owes_cliffhanger",
    "parse_looks",
    "previous_copy",
    "read_snapshot",
    "repairable",
    "restore",
    "save_cast",
    "save_chapter",
    "save_scene",
    "scene_ids_in",
    "text_problem",
    "undo_copy",
]
