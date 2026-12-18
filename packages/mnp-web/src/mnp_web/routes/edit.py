"""The Edit screen. PRD 12.5 "Edit", against the hand-edit workflow of PRD 4.5.

    GET  /story/{path}/edit                     one bundle's chapters and scenes
    POST /story/{path}/edit/scene/{id}          save one scene's narration and
                                                image prompt
    POST /story/{path}/edit/scene/{id}/delete   cut one scene (confirmed)
    GET  /story/{path}/edit/scene/{id}/insert   the form for a scene added after it
    POST /story/{path}/edit/scene/{id}/insert   add it, with the next free letter id
    GET  /story/{path}/edit/scene/{id}/cast     who is in the scene, and in which look
    POST /story/{path}/edit/scene/{id}/cast     save that
    POST /story/{path}/edit/chapter/{ch}        save a chapter's title and cliffhanger
    POST /story/{path}/edit/discard             put back the validated copy
    POST /story/{path}/edit/restore             put back the version kept before
                                                the last edits, after a validation
    POST /story/{path}/edit/validate            `mnp-story validate <bundle> --json`

`?part=N` chooses the part of a story told in parts, one part at a time, as
the Story screen's part tabs do. A POST names the story, never a part folder:
`/story/<story>/part_NN/edit/...` is not an address here (404), or it would
read a part as a bundle of its own and skip what the screen refuses for a
part — one `story.json` does not list as finished, a folder holding two
stories.

A scene is saved on its own: HTMX swaps its card, and the status block — the
banner, the fingerprint every form sends, the Validate and Discard actions —
comes back beside it out of band. Every form is an ordinary one too, so the
screen works without JavaScript: a save then answers with the whole page.

A scene added and a scene's cast have a page each (the forms there offer every
character of the script, too many for every card), reached from the scene's
card and answering with the whole Edit screen; a chapter's title and
cliffhanger are a form in the chapter's heading, saved like a scene.

What is written, and how, is `mnp_web.edits`. The GETs write nothing, like
every other screen; only these POSTs write, and only `script.json` and
`.work/edits/`. `validate` is the free CLI command, asked through
`commands.build_free` like every other call made without a confirmation, and
its answer is shown as it gives it: the verdict, every gate in words
(`reports`), what the edits invalidate downstream, and the plan's drift — and,
for a part of a story in parts, what a free `validate --dry-run` of the whole
story says of the other parts, whose promised answers may cite a scene just
cut here.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from mnp_core.models.script import CHAPTER_ID_RE, SCENE_ID_RE, Chapter, Scene, Script

from mnp_web import reports, views
from mnp_web.commands import RequestError, build_free
from mnp_web.edits import (
    CHAPTER_FIELDS,
    EDITABLE_FIELDS,
    CastChoice,
    EditRefused,
    LockedElsewhere,
    NotEditable,
    SceneChange,
    Snapshot,
    StaleFingerprint,
    Target,
    blank_cliffhanger_note,
    cast_choices,
    chapter_bounds,
    chapter_text_problem,
    chapters_changed,
    check_validatable,
    copy_taken_at,
    delete_scene,
    discard,
    exclusive,
    fewest_scenes,
    fewest_scenes_per_chapter,
    field_bounds,
    fingerprint_of,
    ids_in_bundle,
    ids_in_story,
    insert_refusal,
    insert_scene,
    locate,
    locked,
    most_in_scene,
    next_scene_id,
    normalise,
    owes_cliffhanger,
    parse_looks,
    previous_copy,
    read_snapshot,
    repairable,
    restore,
    save_cast,
    save_chapter,
    save_scene,
    text_problem,
    undo_copy,
)
from mnp_web.launch import roots
from mnp_web.library import (
    MULTIPART,
    BundleInfo,
    StoryInfo,
    inside,
    looks_like_story,
    read_bundle,
    resolve_story_path,
    stale_reason,
    tidy,
)
from mnp_web.routes import story as story_screen
from mnp_web.routes.produce import PRODUCIBLE
from mnp_web.runs import Conflict
from mnp_web.storycli import StoryCLI, StoryCLIError

router = APIRouter()

_PART_DIR = re.compile(r"^part_(\d+)$")

PartQuery = Annotated[int | None, Query(ge=1, le=99)]
FormText = Annotated[str | None, Form()]
#: The cast form's checkboxes (`cast`, one per character ticked) and look
#: choices (`looks`, `character_id=variant_id` per character offered).
FormList = Annotated[list[str], Form()]

#: How far past a field's contract maximum typed text is still shown back
#: when a save is refused. Beyond it the page says how long it was instead:
#: echoing a megabyte into a textarea helps nobody, and every value a page
#: prints goes through the redactor.
ECHO_MARGIN = 400


# -- what a page shows -----------------------------------------------------------------


@dataclass
class SceneView:
    scene_id: str
    narration: str
    image_prompt: str
    #: `Name`, or `Name (v2)` when the scene selects a later look.
    cast: list[str]
    emphasis: str | None
    words: int
    change: SceneChange | None
    #: Fields holding what looks like a secret: shown redacted, never editable.
    locked: dict[str, bool]
    #: Whether cutting it would leave its chapter or the script below the
    #: contract's minimum.
    can_cut: bool = True
    notice: str = ""
    problem: str = ""
    #: What was typed, kept when a save is refused.
    typed: dict[str, str] = field(default_factory=dict)
    #: What was typed and is too long to show back: field -> its length.
    too_long: dict[str, int] = field(default_factory=dict)
    #: When the file changed under the page: the scene as it reads now
    #: (`{}` when it is no longer there).
    current: dict[str, str] | None = None
    #: Cut by this request: the card says so and offers nothing.
    cut: bool = False
    #: Not in a file this page can show (`_bare`): only why, and what was typed.
    bare: bool = False
    #: The promised answers the continuity record says this scene gives —
    #: this part's, and a later part's, which cite it too (`_cited`). A cut
    #: leaves each unanswered, and validation fails on thread closure.
    answers: list[str] = field(default_factory=list)
    #: Whether a scene can be added after it: its chapter and the script are
    #: below the contract's ceilings.
    can_insert: bool = True
    #: What the last validation noted about this scene's looks, in words.
    look_notes: list[str] = field(default_factory=list)

    def value(self, name: str) -> str:
        return self.typed.get(name, getattr(self, name))


@dataclass
class ChapterView:
    chapter_id: str
    title: str
    cliffhanger: str | None
    scenes: list[SceneView]
    #: Whether validate's chapter-endings check judges it (`owes_cliffhanger`),
    #: and what a blank one brings, in words.
    owes_cliffhanger: bool = True
    blank_note: str = ""
    #: Fields holding what looks like a secret: shown redacted, never editable.
    locked: dict[str, bool] = field(default_factory=dict)
    notice: str = ""
    problem: str = ""
    #: What was typed, kept when a save is refused; `blank` when the box to
    #: leave it without a cliffhanger was ticked.
    typed: dict[str, str] = field(default_factory=dict)
    too_long: dict[str, int] = field(default_factory=dict)
    #: When the file changed under the page: the chapter as it reads now.
    current: dict[str, str] | None = None

    def value(self, name: str) -> str:
        return self.typed.get(name, getattr(self, name) or "")

    @property
    def editable(self) -> bool:
        return not any(self.locked.values())


@dataclass
class Status:
    """The banner and actions above the scenes, from one snapshot."""

    fingerprint: str
    edited: bool
    changed: int
    removed: list[str]
    #: A validated copy is kept that Discard can put back.
    undo: bool
    #: Why the stamp is not trusted when the script is not what changed.
    stamp_problem: str | None
    verdict: str
    validated_at: Any
    problem: str = ""
    oob: bool = False
    #: What `stamp_problem` adds, in words (`library.stale_reason`).
    stamp_note: str = ""
    #: `mnp-story validate <this bundle>`, with its absolute path.
    command: str = ""
    #: The bundle as stamped can be produced: a verdict production takes, and
    #: a stamp that still vouches for the files.
    producible: bool = False
    #: The version from before the last edits, when one is kept and the
    #: script is what was last validated: offered back (`edits.restore`).
    previous: str = ""
    previous_at: Any = None
    #: `mnp-story` can be run from here: Validate is offered only then.
    can_validate: bool = True
    #: A protected-names list is configured for this server's children.
    names_configured: bool = False
    #: The parts before this one have changed since it was stamped.
    behind: bool = False
    #: Scenes added since the last validation (not in the stamp).
    added: list[str] = field(default_factory=list)
    #: Chapters whose title or cliffhanger differs from the validated copy.
    chapters_changed: list[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return self.changed + len(self.removed)

    @property
    def summary(self) -> str:
        """What has changed since the last validation, in a clause."""
        bits = [f"{len(self.added)} added"] if self.added else []
        bits += [f"{len(self.removed)} cut"] if self.removed else []
        scenes = (
            f"{views.plural(self.count, 'scene')} edited since the last validation"
            + (f" ({', '.join(bits)})" if bits else "")
            if self.count
            else ""
        )
        chapters = (
            f"the title or cliffhanger of {', '.join(self.chapters_changed)}"
            if self.chapters_changed
            else ""
        )
        if scenes and chapters:
            return f"{scenes}, and {chapters}"
        if chapters:
            return f"The {chapters[4:]} edited since the last validation"
        if scenes:
            return scenes
        return (
            "script.json has changed since the last validation, though no scene's narration "
            "or image did"
        )


def _cast_line(snapshot: Snapshot, scene: Scene) -> list[str]:
    """Who is in a scene, as the card says it: each name, and the look it is
    drawn in when the character has more than one — or that the scene names
    none, which production would guess at."""
    cast = {c.character_id: c for c in snapshot.script.characters}
    out = []
    for cid in scene.characters_in_scene:
        character = cast.get(cid)
        name = character.name if character is not None else cid
        looks = len(character.variants) if character is not None else 0
        vid = scene.character_variants.get(cid)
        if vid and looks > 1:
            name += f" ({vid})"
        elif not vid and looks > 1:
            name += " (no look named)"
        out.append(name)
    return out


def _scene_view(snapshot: Snapshot, chapter_index: int, scene: Scene, redactor) -> SceneView:
    chapter = snapshot.script.chapters[chapter_index]
    return SceneView(
        scene_id=scene.scene_id,
        narration=scene.narration,
        image_prompt=scene.image_prompt,
        cast=_cast_line(snapshot, scene),
        emphasis=scene.emphasis,
        words=scene.word_count,
        change=snapshot.change(scene.scene_id),
        locked={name: locked(getattr(scene, name), redactor) for name in EDITABLE_FIELDS},
        can_cut=(
            len(chapter.scenes) - 1 >= fewest_scenes_per_chapter()
            and len(snapshot.script.scenes) - 1 >= fewest_scenes()
        ),
        can_insert=not insert_refusal(snapshot, chapter_index),
    )


def _chapter_view(snapshot: Snapshot, chapter_index: int, redactor) -> ChapterView:
    chapter: Chapter = snapshot.script.chapters[chapter_index]
    return ChapterView(
        chapter_id=chapter.chapter_id,
        title=chapter.title,
        cliffhanger=chapter.cliffhanger,
        scenes=[_scene_view(snapshot, chapter_index, s, redactor) for s in chapter.scenes],
        owes_cliffhanger=owes_cliffhanger(snapshot, chapter.chapter_id),
        blank_note=blank_cliffhanger_note(snapshot, chapter.chapter_id),
        locked={name: locked(getattr(chapter, name), redactor) for name in CHAPTER_FIELDS},
    )


def _chapters(snapshot: Snapshot, redactor) -> list[ChapterView]:
    return [_chapter_view(snapshot, i, redactor) for i in range(len(snapshot.script.chapters))]


def _one_chapter(snapshot: Snapshot, chapter_id: str, redactor) -> ChapterView | None:
    for i, chapter in enumerate(snapshot.script.chapters):
        if chapter.chapter_id == chapter_id:
            return _chapter_view(snapshot, i, redactor)
    return None


def _one_scene(snapshot: Snapshot, scene_id: str, redactor) -> SceneView | None:
    for ci, chapter in enumerate(snapshot.script.chapters):
        for scene in chapter.scenes:
            if scene.scene_id == scene_id:
                return _scene_view(snapshot, ci, scene, redactor)
    return None


def _names_configured(request: Request) -> bool:
    """Whether this server's children are given a protected-names list: the
    web's own setting, or `MNP_PROTECTED_NAMES` in the environment they
    inherit. Only that it is — never where, or what is in it."""
    settings = request.app.state.settings
    return settings.protected_names is not None or bool(os.environ.get("MNP_PROTECTED_NAMES"))


def _status(
    request: Request,
    located: Located,
    snapshot: Snapshot,
    *,
    oob: bool = False,
    problem: str = "",
) -> Status:
    root = located.root
    edited = snapshot.edited
    stamp = note = ""
    stale = None
    if not edited:
        found = snapshot.stamp_problem
        if found:
            stale = stale_reason(read_bundle(root, snapshot.bundle))
            stamp = stale.sentence if stale is not None else tidy(found, root)
            note = stale.note if stale is not None else ""
    previous = None if edited else previous_copy(root, snapshot.bundle, snapshot)
    kept = undo_copy(root, snapshot.bundle, snapshot.manifest) if edited else None
    story = located.story
    part = story.part(located.part) if located.part is not None else None
    return Status(
        fingerprint=snapshot.fingerprint,
        edited=edited,
        changed=len(snapshot.changed_ids) if edited else 0,
        removed=snapshot.removed_ids if edited else [],
        added=snapshot.added_ids if edited else [],
        chapters_changed=chapters_changed(snapshot, kept),
        undo=kept is not None,
        stamp_problem=stamp or None,
        stamp_note=note,
        command=f"mnp-story validate {views.shell_arg(snapshot.bundle)}",
        verdict=snapshot.manifest.gates.quality,
        validated_at=snapshot.manifest.validated_at,
        producible=(not edited and not stamp and snapshot.manifest.gates.quality in PRODUCIBLE),
        previous=previous.name if previous is not None else "",
        previous_at=copy_taken_at(previous) if previous is not None else None,
        can_validate=request.app.state.story_cli.installed,
        names_configured=_names_configured(request),
        behind=part is not None and story.earlier_parts_changed(part),
        problem=problem,
        oob=oob,
    )


# -- where a request points ------------------------------------------------------------


def _not_found(request: Request) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request, "not_found.html", {}, status_code=404
    )


def _htmx(request: Request) -> bool:
    return (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-History-Restore-Request") != "true"
    )


@dataclass
class Located:
    story: StoryInfo
    target: Target
    root: Path

    @property
    def rel(self) -> str:
        return self.story.rel

    @property
    def part(self) -> int | None:
        return self.target.part_number


def _locate(request: Request, story_path: str, part: int | None) -> Located | None:
    state = request.app.state
    where = roots(state.settings)
    path = resolve_story_path(where, story_path)
    if path is None or not looks_like_story(path):
        return None
    story = state.library.story(path)
    return Located(story=story, target=locate(story, part), root=state.library.root)


def _part_folder(request: Request, path: Path) -> re.Match | None:
    """The `part_NN` match when `path` is a part folder of a story in parts
    under the root — an address the screen reaches through its story."""
    where = roots(request.app.state.settings)
    match = _PART_DIR.match(path.name)
    if (
        match
        and path.parent != where.stories_root.resolve()
        and story_screen._is_multipart(path.parent)
    ):
        return match
    return None


def _active_job(request: Request, story: StoryInfo):
    supervisor = request.app.state.supervisor
    return supervisor.conflict(story.path) if supervisor.started else None


def _busy(job) -> str:
    return (
        f"Run {job.run_id} ({job.command}) is {job.status} on this story, so nothing is "
        "edited or validated here until it ends: an edit under a run that writes the same "
        "files could be lost, or re-stamped by it."
    )


def _validatable(root: Path, bundle: BundleInfo | None) -> bool:
    """Whether Validate is offered for a bundle this screen does not edit
    because its script does not load: `edits.repairable`, and not a bundle
    `validate` would be refused on (`check_validatable`)."""
    if bundle is None or not repairable(bundle):
        return False
    try:
        check_validatable(root, bundle.path)
    except NotEditable:
        return False
    return True


# -- the screen ------------------------------------------------------------------------


@router.get("/story/{story_path:path}/edit", response_class=HTMLResponse)
def edit_screen(
    request: Request,
    story_path: str,
    part: PartQuery = None,
    saved: str | None = Query(default=None),
    cut: str | None = Query(default=None),
    discarded: str | None = Query(default=None),
    restored: str | None = Query(default=None),
    added: str | None = Query(default=None),
    cast: str | None = Query(default=None),
    unchanged: str | None = Query(default=None),
    chapter: str | None = Query(default=None),
) -> Response:
    state = request.app.state
    where = roots(state.settings)
    path = resolve_story_path(where, story_path)
    if path is None or not looks_like_story(path):
        # A story whose own folder is named `edit` is still the Story screen's.
        nested = f"{story_path}/edit"
        found = resolve_story_path(where, nested)
        if found is not None and looks_like_story(found):
            return story_screen.story(request, nested, part=part, section=None)
        return _not_found(request)

    # A part is edited inside its story, where the other parts are one tab away.
    match = _part_folder(request, path)
    if match:
        rel = path.parent.relative_to(where.stories_root.resolve()).as_posix()
        return RedirectResponse(views.edit_url(rel, part=int(match.group(1))), status_code=303)

    located = _locate(request, story_path, part)
    assert located is not None
    notices = []
    if saved and SCENE_ID_RE.fullmatch(saved):
        notices.append(f"Scene {saved} is saved.")
    if cut and SCENE_ID_RE.fullmatch(cut):
        notices.append(f"Scene {cut} is cut. Its id is not reused: the gap stays where it was.")
    if restored:
        notices.append(
            "script.json is back to the version kept before the last edits. The bundle "
            "cannot be produced until it is validated; Discard puts back the version this "
            "replaced."
        )
    marked: dict[str, str] = {}
    if saved and SCENE_ID_RE.fullmatch(saved):
        marked[saved] = "Saved."
    if added and SCENE_ID_RE.fullmatch(added):
        notices.append(
            f"Scene {added} is added. It is new since the last validation: once validated, "
            "its MP3, image and clip are all to make, and nothing else is. Its id — a letter "
            "suffix no scene of this story has held — is its own for good."
        )
        marked[added] = "Added."
    if cast and SCENE_ID_RE.fullmatch(cast):
        if unchanged:
            notices.append(
                f"Nothing to save: who is in scene {cast}, and in which look, is what "
                "script.json holds."
            )
        else:
            notices.append(
                f"Who is in scene {cast} is saved: once validated its image is redrawn and "
                "its MP3 kept."
            )
            marked[cast] = "Cast saved."
    saved_chapter = chapter if chapter and CHAPTER_ID_RE.fullmatch(chapter) else None
    if saved_chapter:
        notices.append(f"The title and cliffhanger of {saved_chapter} are saved.")
    return _page(
        request,
        located,
        notices=notices,
        discarded=bool(discarded),
        marked=marked,
        saved_chapter=saved_chapter,
    )


def _page(
    request: Request,
    located: Located,
    *,
    notices: list[str] | None = None,
    override: SceneView | None = None,
    chapter_override: ChapterView | None = None,
    problem: str = "",
    status_code: int = 200,
    marked: dict[str, str] | None = None,
    saved_chapter: str | None = None,
    discarded: bool = False,
) -> HTMLResponse:
    state = request.app.state
    redactor = state.redactor
    target = located.target
    refusal = target.refusal
    job = _active_job(request, located.story)
    if job is not None:
        refusal = _busy(job)
    snapshot = None
    if not refusal and target.path is not None:
        try:
            snapshot = read_snapshot(located.root, target.path)
        except NotEditable as exc:
            refusal = exc.message
    chapters = _chapters(snapshot, redactor) if snapshot is not None else []
    cited = _cited(request, located) if snapshot is not None else {}
    scene_notes, cast_notes = (
        _last_look_notes(located, snapshot) if snapshot is not None else ({}, [])
    )
    marked = marked or {}
    for c, chapter in enumerate(chapters):
        if chapter_override is not None and chapter.chapter_id == chapter_override.chapter_id:
            chapter_override.scenes = chapter.scenes
            chapters[c] = chapter = chapter_override
        elif chapter.chapter_id == saved_chapter:
            chapter.notice = "Saved."
        for i, scene in enumerate(chapter.scenes):
            if override is not None and scene.scene_id == override.scene_id:
                chapter.scenes[i] = override
            elif scene.scene_id in marked:
                scene.notice = marked[scene.scene_id]
            chapter.scenes[i].answers = cited.get(chapter.scenes[i].scene_id, [])
            chapter.scenes[i].look_notes = scene_notes.get(chapter.scenes[i].scene_id, [])
    status = _status(request, located, snapshot, problem=problem) if snapshot else None
    notices = list(notices or [])
    if discarded and status is not None:
        # Production is claimed only for a stamp production takes.
        notices.append(
            "The edits are discarded: script.json is the validated copy again, so the "
            "bundle can be produced as it was, with no re-validation."
            if status.producible
            else "The edits are discarded: script.json is back to what was last stamped "
            f"({reports.verdict_title(status.verdict)}). That stamp is not one mnp-produce "
            "takes, so fix what the gate report names and validate."
        )
    cli_installed = state.story_cli.installed
    repair = (
        job is None
        and snapshot is None
        and bool(refusal)
        and _validatable(located.root, target.bundle)
    )
    context = {
        "nav_here": "edit",
        "story": located.story,
        "target": target,
        "part_no": target.part_number,
        "refusal": refusal,
        # Validate is offered for a bundle that is not edited here because
        # its script does not load: it is what repairs the plan counts a hand
        # edit left out of step, and it says what else is wrong. Not for a
        # bundle from a newer mnp-story, which the one beside this server
        # refuses (exit 12), and only where mnp-story can run.
        "can_validate": repair and cli_installed,
        "repair_needs_cli": repair and not cli_installed,
        "job": job,
        "snapshot": snapshot,
        "status": status,
        "chapters": chapters,
        "bounds": field_bounds(),
        "chapter_bounds": chapter_bounds(),
        "notices": notices,
        "fewest_per_chapter": fewest_scenes_per_chapter(),
        "fewest_scenes": fewest_scenes(),
        "later_parts": _later_parts(located),
        "cast_notes": cast_notes,
    }
    response = state.templates.TemplateResponse(
        request, "edit.html", context, status_code=status_code
    )
    response.headers["Vary"] = "HX-Request"
    return response


def _last_look_notes(
    located: Located, snapshot: Snapshot
) -> tuple[dict[str, list[str]], list[str]]:
    """What the last validation noted about looks (`variant_notes`, from
    `validation_report.json` when it is the check behind the stamp), in
    words: scene id -> notes for its card, and the notes on a character's
    own looks, which no card holds. Nothing when the report is older than
    the stamp or predates the notes."""
    report, _ = story_screen._json(located.root, snapshot.bundle / "validation_report.json")
    if not report or not reports.same_moment(
        report.get("validated_at"), snapshot.manifest.validated_at
    ):
        return {}, []
    names = {c.character_id: c.name for c in snapshot.script.characters}
    by_scene: dict[str, list[str]] = {}
    general: list[str] = []
    for note in reports.look_notes(report.get("variant_notes"), names):
        if note.scene:
            by_scene.setdefault(note.scene, []).append(note.text)
        else:
            general.append(note.text)
    return by_scene, general


def _cited(request: Request, located: Located) -> dict[str, list[str]]:
    """Scene id -> the promised answers the continuity record says it gives,
    from `show --what closures --json` on this bundle and on every later part
    (whose answers may cite a scene here). Asked of mnp-story, never read
    from `continuity.json` here — the record is the story side's — and cached
    against the file. Empty when mnp-story is not installed, or cannot say:
    the cut dialog then warns in general."""
    story = located.story
    if located.target.path is None:
        return {}
    asked: list[tuple[int | None, Path]] = [(located.part, located.target.path)]
    if story.kind == MULTIPART and located.part is not None:
        asked += [
            (p.number, p.bundle.path)
            for p in story.parts
            if p.number > located.part and p.bundle is not None and not p.linked_out
        ]
    out: dict[str, list[str]] = {}
    seen: dict[str, set[str]] = {}
    for number, scene_id, label in _closure_answers(request, located, asked):
        given = seen.setdefault(scene_id, set())
        if label in given:
            # A later part's record carries the earlier parts' closures
            # too: one answer, said once.
            continue
        given.add(label)
        if number is not None and number != located.part:
            label += f" (in part {number})"
        out.setdefault(scene_id, []).append(label)
    return out


def _closure_answers(
    request: Request, located: Located, asked: list[tuple[int | None, Path]]
) -> list[tuple[int | None, str, str]]:
    """`(part number, scene id, label)` of every promised answer the
    continuity record of each bundle in `asked` cites, from `show --what
    closures --json`, cached against the file. Empty for a bundle with no
    record, and when mnp-story is not installed or cannot say."""
    state = request.app.state
    cli: StoryCLI = state.story_cli
    if not cli.installed:
        return []
    out: list[tuple[int | None, str, str]] = []
    for number, path in asked:
        record = path / "continuity.json"
        if not record.is_file() or not inside(located.root, record):
            continue
        try:
            built = build_free(
                cli.schema(),
                "show",
                {"bundle": str(path), "what": "closures"},
                roots=roots(state.settings),
                managed={"as_json": True},
            )
            payload = cli.cached(built.args, watch=[record])
        except (StoryCLIError, RequestError):
            continue
        for entry in payload.get("closures") or []:
            if not isinstance(entry, dict):
                continue
            for closure in entry.get("closures") or []:
                if not isinstance(closure, dict) or not closure.get("scene_id"):
                    continue
                label = str(closure.get("label") or closure.get("thread_id") or "a thread")
                out.append((number, str(closure["scene_id"]), label))
    return out


def _story_bundles(located: Located) -> list[tuple[int | None, Path]]:
    """Every bundle of the story, with its part number: its parts in order,
    or the one. A part that is a link out of the root is not read."""
    story = located.story
    found: list[tuple[int | None, Path]] = []
    if story.parts:
        found = [
            (p.number, p.bundle.path)
            for p in story.parts
            if p.bundle is not None and not p.linked_out
        ]
    for bundle in story.bundles:
        if bundle.path not in [path for _, path in found]:
            found.append((None, bundle.path))
    return found


def _ids_taken(request: Request, located: Located) -> set[str]:
    """Every scene id the story holds or has held, for a scene added here to
    avoid: each bundle's script, stamp, recorded earlier parts and kept
    copies (`edits.ids_in_story`), and every scene a promised answer cites
    (`show --what closures`) — a citation of a scene cut by hand, then
    validated, is the one trace of its id left."""
    bundles = _story_bundles(located)
    taken = ids_in_story(located.root, [path for _, path in bundles])
    taken |= {sid for _, sid, _ in _closure_answers(request, located, bundles)}
    return taken


def _earlier_scripts(located: Located) -> list[Script]:
    """The scripts of the parts before this one, in story order, as the
    Library read them: where a look for someone this part has not yet shown
    is copied from."""
    story = located.story
    if story.kind != MULTIPART or located.part is None:
        return []
    return [
        p.bundle.script
        for p in story.parts
        if p.number < located.part
        and p.bundle is not None
        and p.bundle.script is not None
        and not p.linked_out
    ]


def _later_parts(located: Located) -> list[int]:
    """The parts after this one that have a bundle: their promised answers may
    cite a scene of this part, so a cut here can fail them."""
    story = located.story
    if story.kind != MULTIPART or located.part is None:
        return []
    return [p.number for p in story.parts if p.number > located.part and p.bundle is not None]


def _card(
    request: Request,
    located: Located,
    scene: SceneView,
    *,
    fingerprint: str,
    status: Status | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """One scene's card, for HTMX to swap — with the status block out of band
    when the file changed, so every form on the page carries the new
    fingerprint and the banner counts the edit."""
    if not scene.bare and not scene.cut:
        scene.answers = _cited(request, located).get(scene.scene_id, [])
    response = request.app.state.templates.TemplateResponse(
        request,
        "_edit_card_response.html",
        {
            "story": located.story,
            "part_no": located.part,
            "scene": scene,
            "status": status,
            "fingerprint": fingerprint,
            "bounds": field_bounds(),
            "fewest_per_chapter": fewest_scenes_per_chapter(),
            "fewest_scenes": fewest_scenes(),
            "later_parts": _later_parts(located),
        },
        status_code=status_code,
    )
    response.headers["Vary"] = "HX-Request"
    return response


def _shown_back(typed: dict[str, str]) -> tuple[dict[str, str], dict[str, int]]:
    """What of the typed text a refusal shows back, and the length of what it
    does not: anything far past its field's contract maximum."""
    bounds = field_bounds()
    kept: dict[str, str] = {}
    dropped: dict[str, int] = {}
    for name, text in typed.items():
        high = bounds[name].high if name in bounds else None
        if high is not None and len(text) > high + ECHO_MARGIN:
            dropped[name] = len(text)
        else:
            kept[name] = text
    return kept, dropped


def _refused_scene(
    request: Request,
    located: Located,
    scene_id: str,
    message: str,
    *,
    status_code: int,
    typed: dict[str, str] | None = None,
    fingerprint: str = "",
) -> HTMLResponse:
    """A scene's save or cut that was not made, as a card or a page."""
    snapshot = None
    if located.target.path is not None and not located.target.refusal:
        try:
            snapshot = read_snapshot(located.root, located.target.path)
        except NotEditable:
            snapshot = None
    view = (
        _one_scene(snapshot, scene_id, request.app.state.redactor)
        if snapshot is not None
        else None
    )
    if view is None:
        view = _bare(scene_id)
    view.problem = message
    view.typed, view.too_long = _shown_back(dict(typed or {}))
    if _htmx(request):
        # The page's fingerprint is left as it was: nothing changed on disk.
        return _card(request, located, view, fingerprint=fingerprint, status_code=status_code)
    return _page(request, located, override=view, status_code=status_code)


def _conflict(
    request: Request,
    located: Located,
    scene_id: str,
    current: Snapshot,
    *,
    typed: dict[str, str],
    fingerprint: str,
    message: str,
) -> HTMLResponse:
    """409: `script.json` is not what the page read. Nothing is saved, the
    scene is shown as it reads now beside what was typed, and the way on is a
    reload — the page's fingerprint is not refreshed, so pressing Save again
    is refused again rather than writing over a change nobody has read."""
    view = _one_scene(current, scene_id, request.app.state.redactor)
    now = {name: getattr(view, name) for name in EDITABLE_FIELDS} if view is not None else {}
    if view is None:
        view = _bare(scene_id)
    view.problem = message
    view.typed, view.too_long = _shown_back(dict(typed))
    view.current = now
    if _htmx(request):
        return _card(request, located, view, fingerprint=fingerprint, status_code=409)
    return request.app.state.templates.TemplateResponse(
        request,
        "edit_conflict.html",
        {
            "nav_here": "edit",
            "story": located.story,
            "part_no": located.part,
            "scene": view,
            "message": message,
        },
        status_code=409,
    )


def _bare(scene_id: str) -> SceneView:
    """A card for a scene the file cannot show: gone, or in a bundle that is
    not editable now. It says why and keeps what was typed; it offers no form."""
    return SceneView(
        scene_id=scene_id,
        narration="",
        image_prompt="",
        cast=[],
        emphasis=None,
        words=0,
        change=None,
        locked={name: True for name in EDITABLE_FIELDS},
        can_cut=False,
        bare=True,
    )


def _post_target(request: Request, story_path: str, part: int | None) -> Located | None:
    """The bundle a POST writes, or None (404).

    A POST names its story and, in a story in parts, `?part=N`. It never
    names a part folder: `/story/<story>/part_02/edit/...` read `part_02` as
    a bundle of its own, so the refusals the screen makes for a part — one
    `story.json` does not list as finished, which a later run may rewrite; a
    folder holding two stories — never ran, and the write went through. The
    screen never builds such an address, and its GET redirects it."""
    where = roots(request.app.state.settings)
    path = resolve_story_path(where, story_path)
    if path is not None and _part_folder(request, path):
        return None
    located = _locate(request, story_path, part)
    if located is None:
        return None
    # A POST names the part it edits; one that is not there is not guessed.
    if part is not None and located.target.part_number not in (None, part):
        return None
    return located


# -- save one scene --------------------------------------------------------------------


@router.post("/story/{story_path:path}/edit/scene/{scene_id}", response_class=HTMLResponse)
def save(
    request: Request,
    story_path: str,
    scene_id: str,
    part: PartQuery = None,
    fingerprint: FormText = None,
    narration: FormText = None,
    image_prompt: FormText = None,
    sent: FormList = [],  # noqa: B006 - FastAPI copies a default
) -> Response:
    located = _post_target(request, story_path, part)
    if located is None or not SCENE_ID_RE.fullmatch(scene_id):
        return _not_found(request)
    state = request.app.state
    # FastAPI reads an emptied box as a field not sent: the card names the
    # boxes it drew (`sent`), so an emptied one is refused as empty rather
    # than skipped as unchanged.
    given_text = {"narration": narration, "image_prompt": image_prompt}
    for name in sent:
        if name in given_text and given_text[name] is None:
            given_text[name] = ""
    typed = {name: value for name, value in given_text.items() if value is not None}
    given = fingerprint or ""
    refusal = located.target.refusal
    job = _active_job(request, located.story)
    if job is not None:
        refusal = _busy(job)
    if refusal or located.target.path is None:
        return _refused_scene(
            request,
            located,
            scene_id,
            refusal or "There is no bundle here to edit.",
            status_code=409,
            typed=typed,
            fingerprint=given,
        )
    bundle = located.target.path

    # What the page read, first: a refusal of the text must not come back on a
    # page drawn from a file that changed under it.
    try:
        current = read_snapshot(located.root, bundle)
    except NotEditable as exc:
        return _refused_scene(
            request,
            located,
            scene_id,
            exc.message,
            status_code=409,
            typed=typed,
            fingerprint=given,
        )
    if given and current.fingerprint != given:
        return _conflict(
            request,
            located,
            scene_id,
            current,
            typed=typed,
            fingerprint=given,
            message=StaleFingerprint(current).message,
        )

    values = {name: normalise(text) for name, text in typed.items()}
    problems = [p for name, v in values.items() if (p := text_problem(name, v, state.redactor))]
    if problems:
        return _refused_scene(
            request,
            located,
            scene_id,
            " ".join(problems),
            status_code=422,
            typed=typed,
            fingerprint=given,
        )
    try:
        saved = save_scene(
            located.root,
            bundle,
            scene_id,
            fingerprint=fingerprint,
            values=values,
            supervisor=state.supervisor,
            redactor=state.redactor,
        )
    except StaleFingerprint as exc:
        return _conflict(
            request,
            located,
            scene_id,
            exc.current,
            typed=typed,
            fingerprint=given,
            message=exc.message,
        )
    except Conflict as exc:
        return _refused_scene(
            request,
            located,
            scene_id,
            _busy(exc.job),
            status_code=409,
            typed=typed,
            fingerprint=given,
        )
    except EditRefused as exc:
        return _refused_scene(
            request,
            located,
            scene_id,
            exc.message,
            status_code=exc.status,
            typed=typed,
            fingerprint=given,
        )

    if not _htmx(request):
        return RedirectResponse(
            views.edit_url(located.rel, part=located.part, saved=scene_id)
            + f"#scene-{scene_id}",
            status_code=303,
        )
    view = _one_scene(saved.snapshot, scene_id, state.redactor)
    assert view is not None
    view.notice = (
        "Saved." if saved.changed else "Nothing to save: this is what script.json holds."
    )
    return _card(
        request,
        located,
        view,
        fingerprint=saved.snapshot.fingerprint,
        status=_status(request, located, saved.snapshot, oob=True),
    )


# -- cut one scene ---------------------------------------------------------------------


@router.post(
    "/story/{story_path:path}/edit/scene/{scene_id}/delete", response_class=HTMLResponse
)
def cut_scene(
    request: Request,
    story_path: str,
    scene_id: str,
    part: PartQuery = None,
    fingerprint: FormText = None,
    confirm: FormText = None,
) -> Response:
    located = _post_target(request, story_path, part)
    if located is None or not SCENE_ID_RE.fullmatch(scene_id):
        return _not_found(request)
    state = request.app.state
    given = fingerprint or ""
    refusal = located.target.refusal
    job = _active_job(request, located.story)
    if job is not None:
        refusal = _busy(job)
    if refusal or located.target.path is None:
        return _refused_scene(
            request,
            located,
            scene_id,
            refusal or "There is no bundle here to edit.",
            status_code=409,
            fingerprint=given,
        )
    if confirm != "yes":
        return _refused_scene(
            request,
            located,
            scene_id,
            "Cutting a scene needs its confirmation: nothing was cut.",
            status_code=422,
            fingerprint=given,
        )
    try:
        snapshot = delete_scene(
            located.root,
            located.target.path,
            scene_id,
            fingerprint=fingerprint,
            supervisor=state.supervisor,
        )
    except StaleFingerprint as exc:
        return _conflict(
            request,
            located,
            scene_id,
            exc.current,
            typed={},
            fingerprint=given,
            message=exc.message.replace("nothing was saved", "nothing was cut"),
        )
    except Conflict as exc:
        return _refused_scene(
            request, located, scene_id, _busy(exc.job), status_code=409, fingerprint=given
        )
    except EditRefused as exc:
        return _refused_scene(
            request,
            located,
            scene_id,
            exc.message,
            status_code=exc.status,
            fingerprint=given,
        )
    if not _htmx(request):
        return RedirectResponse(
            views.edit_url(located.rel, part=located.part, cut=scene_id), status_code=303
        )
    gone = SceneView(
        scene_id=scene_id,
        narration="",
        image_prompt="",
        cast=[],
        emphasis=None,
        words=0,
        change=None,
        locked={},
        cut=True,
    )
    return _card(
        request,
        located,
        gone,
        fingerprint=snapshot.fingerprint,
        status=_status(request, located, snapshot, oob=True),
    )


# -- a scene added, and a scene's cast: a page each --------------------------------------


INSERT, CAST = "insert", "cast"


@dataclass
class SceneForm:
    """The page that adds a scene after another (`insert`), or says who is in
    a scene and in which look (`cast`)."""

    kind: str
    #: The scene it follows, or the scene whose cast it is.
    scene: SceneView
    chapter_id: str
    chapter_title: str
    choices: list[CastChoice]
    fingerprint: str
    #: `insert`: the scene now after it in its chapter, if any, and the id the
    #: new one would get if it were added now.
    following: SceneView | None = None
    new_id: str | None = None
    #: Why nothing can be done here at all (not editable, a chapter full).
    refusal: str = ""
    problem: str = ""
    typed: dict[str, str] = field(default_factory=dict)
    too_long: dict[str, int] = field(default_factory=dict)
    #: The file changed under the page: a reload is the way on, and the
    #: form keeps the fingerprint it was drawn from, so a second submit is
    #: refused too.
    conflict: bool = False

    def value(self, name: str) -> str:
        return self.typed.get(name, "")


def _form_located(
    request: Request, story_path: str, scene_id: str, part: int | None, action: str
) -> Located | Response:
    """The story a form page is for, a redirect for a part folder's address,
    or the 404 page."""
    where = roots(request.app.state.settings)
    path = resolve_story_path(where, story_path)
    if path is None or not looks_like_story(path) or not SCENE_ID_RE.fullmatch(scene_id):
        return _not_found(request)
    match = _part_folder(request, path)
    if match:
        rel = path.parent.relative_to(where.stories_root.resolve()).as_posix()
        return RedirectResponse(
            views.edit_url(rel, part=int(match.group(1)), action=f"scene/{scene_id}/{action}"),
            status_code=303,
        )
    located = _locate(request, story_path, part)
    return located if located is not None else _not_found(request)


def _scene_form(
    request: Request,
    located: Located,
    scene_id: str,
    *,
    kind: str,
    problem: str = "",
    typed: dict[str, str] | None = None,
    typed_cast: list[str] | None = None,
    typed_looks: dict[str, str] | None = None,
    fingerprint: str | None = None,
    conflict: bool = False,
    status_code: int = 200,
) -> Response:
    state = request.app.state
    redactor = state.redactor
    target = located.target
    refusal = target.refusal
    job = _active_job(request, located.story)
    if job is not None:
        refusal = _busy(job)
    snapshot = None
    if not refusal and target.path is not None:
        try:
            snapshot = read_snapshot(located.root, target.path)
        except NotEditable as exc:
            refusal = exc.message
    if snapshot is None:
        view = _bare(scene_id)
        form = SceneForm(
            kind=kind,
            scene=view,
            chapter_id="",
            chapter_title="",
            choices=[],
            fingerprint=fingerprint or "",
            refusal=refusal or "There is no bundle here to edit.",
        )
        return _form_page(request, located, form, job=job, status_code=status_code)
    found = next(
        (
            (ci, si)
            for ci, chapter in enumerate(snapshot.script.chapters)
            for si, scene in enumerate(chapter.scenes)
            if scene.scene_id == scene_id
        ),
        None,
    )
    if found is None:
        return _not_found(request)
    ci, si = found
    chapter = snapshot.script.chapters[ci]
    scene = chapter.scenes[si]
    choices = cast_choices(
        snapshot.script,
        ci,
        scene=scene if kind == CAST else None,
        upto=si if kind == CAST else si + 1,
        earlier=_earlier_scripts(located),
        typed_cast=typed_cast,
        typed_looks=typed_looks,
    )
    kept, dropped = _shown_back(dict(typed or {}))
    form = SceneForm(
        kind=kind,
        scene=_scene_view(snapshot, ci, scene, redactor),
        chapter_id=chapter.chapter_id,
        chapter_title=chapter.title,
        choices=choices,
        fingerprint=fingerprint if fingerprint is not None else snapshot.fingerprint,
        problem=problem,
        typed=kept,
        too_long=dropped,
        conflict=conflict,
    )
    if kind == INSERT:
        form.refusal = insert_refusal(snapshot, ci)
        if si + 1 < len(chapter.scenes):
            form.following = _scene_view(snapshot, ci, chapter.scenes[si + 1], redactor)
        if not form.refusal:
            taken = _ids_taken(request, located) | ids_in_bundle(located.root, snapshot.bundle)
            form.new_id = next_scene_id(scene_id, taken)
            if form.new_id is None:
                form.refusal = (
                    f"Every letter after {scene_id[:4]} is an id a scene of this story holds "
                    "or has held, and an id is never reused, so no scene can be added here. "
                    "Add it after another scene."
                )
    return _form_page(request, located, form, job=job, status_code=status_code)


def _form_page(
    request: Request, located: Located, form: SceneForm, *, job, status_code: int
) -> HTMLResponse:
    response = request.app.state.templates.TemplateResponse(
        request,
        "edit_scene_form.html",
        {
            "nav_here": "edit",
            "story": located.story,
            "target": located.target,
            "part_no": located.part,
            "form": form,
            "job": job,
            "bounds": field_bounds(),
            "most_in_scene": most_in_scene(),
        },
        status_code=status_code,
    )
    return response


@router.get(
    "/story/{story_path:path}/edit/scene/{scene_id}/insert", response_class=HTMLResponse
)
def insert_form(
    request: Request, story_path: str, scene_id: str, part: PartQuery = None
) -> Response:
    found = _form_located(request, story_path, scene_id, part, INSERT)
    if not isinstance(found, Located):
        return found
    return _scene_form(request, found, scene_id, kind=INSERT)


@router.get("/story/{story_path:path}/edit/scene/{scene_id}/cast", response_class=HTMLResponse)
def cast_form(
    request: Request, story_path: str, scene_id: str, part: PartQuery = None
) -> Response:
    found = _form_located(request, story_path, scene_id, part, CAST)
    if not isinstance(found, Located):
        return found
    return _scene_form(request, found, scene_id, kind=CAST)


def _refused_form(
    request: Request,
    located: Located,
    scene_id: str,
    exc: Exception,
    *,
    kind: str,
    typed: dict[str, str],
    typed_cast: list[str],
    typed_looks: dict[str, str],
    given: str,
) -> Response:
    """A refused add or cast save, as its form page: why, with what was
    chosen and typed kept. A file that changed under the page keeps the
    fingerprint the page was drawn from, so pressing it again is refused
    again rather than writing over a change nobody has read."""
    keep = {"typed": typed, "typed_cast": typed_cast, "typed_looks": typed_looks}
    if isinstance(exc, StaleFingerprint):
        verb = "added" if kind == INSERT else "saved"
        return _scene_form(
            request,
            located,
            scene_id,
            kind=kind,
            problem=exc.message.replace("nothing was saved", f"nothing was {verb}"),
            fingerprint=given,
            conflict=True,
            status_code=409,
            **keep,
        )
    if isinstance(exc, Conflict):
        return _scene_form(
            request,
            located,
            scene_id,
            kind=kind,
            problem=_busy(exc.job),
            status_code=409,
            **keep,
        )
    assert isinstance(exc, EditRefused)
    if exc.status == 404:
        return _not_found(request)
    return _scene_form(
        request,
        located,
        scene_id,
        kind=kind,
        problem=exc.message,
        fingerprint=given or None,
        status_code=exc.status,
        **keep,
    )


@router.post(
    "/story/{story_path:path}/edit/scene/{scene_id}/insert", response_class=HTMLResponse
)
def insert(
    request: Request,
    story_path: str,
    scene_id: str,
    part: PartQuery = None,
    fingerprint: FormText = None,
    narration: FormText = None,
    image_prompt: FormText = None,
    cast: FormList = [],  # noqa: B006 - FastAPI copies a default
    looks: FormList = [],  # noqa: B006
) -> Response:
    """Add a scene after `scene_id` (`edits.insert_scene`): its id the next
    free letter suffix, its text and cast as the form gives them."""
    located = _post_target(request, story_path, part)
    if located is None or not SCENE_ID_RE.fullmatch(scene_id):
        return _not_found(request)
    state = request.app.state
    typed = {"narration": narration or "", "image_prompt": image_prompt or ""}
    typed_cast, typed_looks = list(cast), parse_looks(looks)
    given = fingerprint or ""
    keep = {"typed": typed, "typed_cast": typed_cast, "typed_looks": typed_looks}
    refusal = located.target.refusal
    job = _active_job(request, located.story)
    if job is not None:
        refusal = _busy(job)
    if refusal or located.target.path is None:
        # The form page says why: it finds the same refusal.
        return _scene_form(request, located, scene_id, kind=INSERT, status_code=409, **keep)
    try:
        current = read_snapshot(located.root, located.target.path)
    except NotEditable:
        return _scene_form(request, located, scene_id, kind=INSERT, status_code=409, **keep)
    if given and current.fingerprint != given:
        return _refused_form(
            request,
            located,
            scene_id,
            StaleFingerprint(current),
            kind=INSERT,
            given=given,
            **keep,
        )
    values = {name: normalise(text) for name, text in typed.items()}
    problems = [p for name, v in values.items() if (p := text_problem(name, v, state.redactor))]
    if problems:
        return _scene_form(
            request,
            located,
            scene_id,
            kind=INSERT,
            problem=" ".join(problems),
            fingerprint=given or None,
            status_code=422,
            **keep,
        )
    try:
        _, new_id = insert_scene(
            located.root,
            located.target.path,
            scene_id,
            fingerprint=fingerprint,
            values=values,
            cast=typed_cast,
            looks=typed_looks,
            taken=_ids_taken(request, located),
            supervisor=state.supervisor,
        )
    except (StaleFingerprint, Conflict, EditRefused) as exc:
        return _refused_form(request, located, scene_id, exc, kind=INSERT, given=given, **keep)
    return RedirectResponse(
        views.edit_url(located.rel, part=located.part, added=new_id) + f"#scene-{new_id}",
        status_code=303,
    )


@router.post("/story/{story_path:path}/edit/scene/{scene_id}/cast", response_class=HTMLResponse)
def save_scene_cast(
    request: Request,
    story_path: str,
    scene_id: str,
    part: PartQuery = None,
    fingerprint: FormText = None,
    cast: FormList = [],  # noqa: B006 - FastAPI copies a default
    looks: FormList = [],  # noqa: B006
    cast_sent: FormText = None,
) -> Response:
    """Save who is in a scene and in which look (`edits.save_cast`)."""
    located = _post_target(request, story_path, part)
    if located is None or not SCENE_ID_RE.fullmatch(scene_id):
        return _not_found(request)
    state = request.app.state
    typed_cast, typed_looks = list(cast), parse_looks(looks)
    given = fingerprint or ""
    keep = {"typed": {}, "typed_cast": typed_cast, "typed_looks": typed_looks}
    refusal = located.target.refusal
    job = _active_job(request, located.story)
    if job is not None:
        refusal = _busy(job)
    if refusal or located.target.path is None:
        return _scene_form(request, located, scene_id, kind=CAST, status_code=409, **keep)
    if cast_sent != "1":
        # With every box unticked a form sends no `cast` at all: that is an
        # empty cast only when the form says it was sent.
        return _scene_form(
            request,
            located,
            scene_id,
            kind=CAST,
            problem="The form did not say who is in the scene, so nothing was saved. "
            "Reload it and try again.",
            status_code=400,
        )
    try:
        saved = save_cast(
            located.root,
            located.target.path,
            scene_id,
            fingerprint=fingerprint,
            cast=typed_cast,
            looks=typed_looks,
            supervisor=state.supervisor,
        )
    except (StaleFingerprint, Conflict, EditRefused) as exc:
        return _refused_form(request, located, scene_id, exc, kind=CAST, given=given, **keep)
    return RedirectResponse(
        views.edit_url(
            located.rel,
            part=located.part,
            cast=scene_id,
            unchanged=None if saved.changed else 1,
        )
        + f"#scene-{scene_id}",
        status_code=303,
    )


# -- a chapter's title and cliffhanger --------------------------------------------------


def _chapter_card(
    request: Request,
    located: Located,
    chapter: ChapterView,
    *,
    fingerprint: str,
    status: Status | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """One chapter's heading, for HTMX to swap — with the status block out of
    band when the file changed."""
    response = request.app.state.templates.TemplateResponse(
        request,
        "_edit_chapter_response.html",
        {
            "story": located.story,
            "part_no": located.part,
            "ch": chapter,
            "status": status,
            "fingerprint": fingerprint,
            "chapter_bounds": chapter_bounds(),
        },
        status_code=status_code,
    )
    response.headers["Vary"] = "HX-Request"
    return response


def _bare_chapter(chapter_id: str) -> ChapterView:
    return ChapterView(
        chapter_id=chapter_id,
        title="",
        cliffhanger=None,
        scenes=[],
        locked={name: True for name in CHAPTER_FIELDS},
    )


def _refused_chapter(
    request: Request,
    located: Located,
    chapter_id: str,
    message: str,
    *,
    status_code: int,
    typed: dict[str, str],
    fingerprint: str,
    current: Snapshot | None = None,
) -> Response:
    """A chapter's save that was not made, as its heading or as a page. With
    `current`, the file changed under the page: the chapter is shown as it
    reads now beside what was typed, and the way on is a reload."""
    snapshot = current
    if snapshot is None and located.target.path is not None and not located.target.refusal:
        try:
            snapshot = read_snapshot(located.root, located.target.path)
        except NotEditable:
            snapshot = None
    redactor = request.app.state.redactor
    view = _one_chapter(snapshot, chapter_id, redactor) if snapshot is not None else None
    if view is None:
        view = _bare_chapter(chapter_id)
    view.problem = message
    view.typed, view.too_long = _shown_back_chapter(typed)
    if current is not None:
        view.current = {"title": view.title, "cliffhanger": view.cliffhanger or ""}
        view.locked = {name: True for name in CHAPTER_FIELDS}
    if _htmx(request):
        return _chapter_card(
            request, located, view, fingerprint=fingerprint, status_code=status_code
        )
    if current is not None:
        return request.app.state.templates.TemplateResponse(
            request,
            "edit_conflict.html",
            {
                "nav_here": "edit",
                "story": located.story,
                "part_no": located.part,
                "chapter": view,
                "scene": None,
                "message": message,
            },
            status_code=status_code,
        )
    return _page(request, located, chapter_override=view, status_code=status_code)


def _shown_back_chapter(typed: dict[str, str]) -> tuple[dict[str, str], dict[str, int]]:
    bounds = chapter_bounds()
    kept: dict[str, str] = {}
    dropped: dict[str, int] = {}
    for name, text in typed.items():
        high = bounds[name].high if name in bounds else None
        if high is not None and len(text) > high + ECHO_MARGIN:
            dropped[name] = len(text)
        else:
            kept[name] = text
    return kept, dropped


@router.post("/story/{story_path:path}/edit/chapter/{chapter_id}", response_class=HTMLResponse)
def save_chapter_text(
    request: Request,
    story_path: str,
    chapter_id: str,
    part: PartQuery = None,
    fingerprint: FormText = None,
    title: FormText = None,
    cliffhanger: FormText = None,
    blank: FormText = None,
    chapter_form: FormText = None,
) -> Response:
    """Save a chapter's title and cliffhanger (`edits.save_chapter`).

    FastAPI reads an empty form field as one not sent, so the screen's form
    says it sent both (`chapter_form`): an emptied box is then an empty
    value — a cliffhanger blanked, a title refused — never "no change"."""
    located = _post_target(request, story_path, part)
    if located is None or not CHAPTER_ID_RE.fullmatch(chapter_id):
        return _not_found(request)
    if chapter_form == "1":
        title, cliffhanger = title or "", cliffhanger or ""
    state = request.app.state
    typed = {
        name: value
        for name, value in (("title", title), ("cliffhanger", cliffhanger))
        if value is not None
    }
    shown = dict(typed, **({"blank": "yes"} if blank == "yes" else {}))
    given = fingerprint or ""
    refusal = located.target.refusal
    job = _active_job(request, located.story)
    if job is not None:
        refusal = _busy(job)
    if refusal or located.target.path is None:
        return _refused_chapter(
            request,
            located,
            chapter_id,
            refusal or "There is no bundle here to edit.",
            status_code=409,
            typed=shown,
            fingerprint=given,
        )
    try:
        current = read_snapshot(located.root, located.target.path)
    except NotEditable as exc:
        return _refused_chapter(
            request,
            located,
            chapter_id,
            exc.message,
            status_code=409,
            typed=shown,
            fingerprint=given,
        )
    if given and current.fingerprint != given:
        return _refused_chapter(
            request,
            located,
            chapter_id,
            StaleFingerprint(current).message,
            status_code=409,
            typed=shown,
            fingerprint=given,
            current=current,
        )
    values = {name: normalise(text) for name, text in typed.items()}
    problems = [
        p for name, v in values.items() if (p := chapter_text_problem(name, v, state.redactor))
    ]
    if problems:
        return _refused_chapter(
            request,
            located,
            chapter_id,
            " ".join(problems),
            status_code=422,
            typed=shown,
            fingerprint=given,
        )
    try:
        saved = save_chapter(
            located.root,
            located.target.path,
            chapter_id,
            fingerprint=fingerprint,
            values=values,
            blank_confirmed=blank == "yes",
            supervisor=state.supervisor,
            redactor=state.redactor,
        )
    except StaleFingerprint as exc:
        return _refused_chapter(
            request,
            located,
            chapter_id,
            exc.message,
            status_code=409,
            typed=shown,
            fingerprint=given,
            current=exc.current,
        )
    except Conflict as exc:
        return _refused_chapter(
            request,
            located,
            chapter_id,
            _busy(exc.job),
            status_code=409,
            typed=shown,
            fingerprint=given,
        )
    except EditRefused as exc:
        if exc.status == 404:
            return _not_found(request)
        return _refused_chapter(
            request,
            located,
            chapter_id,
            exc.message,
            status_code=exc.status,
            typed=shown,
            fingerprint=given,
        )
    if not _htmx(request):
        return RedirectResponse(
            views.edit_url(located.rel, part=located.part, chapter=chapter_id)
            + f"#{chapter_id}",
            status_code=303,
        )
    view = _one_chapter(saved.snapshot, chapter_id, state.redactor)
    assert view is not None
    view.notice = (
        "Saved." if saved.changed else "Nothing to save: this is what script.json holds."
    )
    return _chapter_card(
        request,
        located,
        view,
        fingerprint=saved.snapshot.fingerprint,
        status=_status(request, located, saved.snapshot, oob=True),
    )


# -- discard the edits, or restore the version before them ------------------------------


@router.post("/story/{story_path:path}/edit/discard", response_class=HTMLResponse)
def discard_edits(
    request: Request,
    story_path: str,
    part: PartQuery = None,
    fingerprint: FormText = None,
    confirm: FormText = None,
) -> Response:
    located = _post_target(request, story_path, part)
    if located is None:
        return _not_found(request)
    job = _active_job(request, located.story)
    if located.target.refusal or job is not None or located.target.path is None:
        return _page(request, located, status_code=409)
    if confirm != "yes":
        return _page(
            request,
            located,
            problem="Discarding the edits needs its confirmation: nothing was discarded.",
            status_code=422,
        )
    try:
        discard(
            located.root,
            located.target.path,
            fingerprint=fingerprint,
            supervisor=request.app.state.supervisor,
        )
    except StaleFingerprint as exc:
        return _page(
            request,
            located,
            problem=exc.message.replace("nothing was saved", "nothing was discarded"),
            status_code=409,
        )
    except Conflict as exc:
        return _page(request, located, problem=_busy(exc.job), status_code=409)
    except EditRefused as exc:
        return _page(request, located, problem=exc.message, status_code=exc.status)
    return RedirectResponse(
        views.edit_url(located.rel, part=located.part, discarded=1), status_code=303
    )


@router.post("/story/{story_path:path}/edit/restore", response_class=HTMLResponse)
def restore_copy(
    request: Request,
    story_path: str,
    part: PartQuery = None,
    fingerprint: FormText = None,
    confirm: FormText = None,
) -> Response:
    """Put back the version kept before the last edits (`edits.restore`).

    What a validation leaves no Discard for — above all a failing one, which
    stamps the edits `fail` — so the way back from a cut a promised answer
    cited is on this screen, not in `.work/edits/` by hand."""
    located = _post_target(request, story_path, part)
    if located is None:
        return _not_found(request)
    job = _active_job(request, located.story)
    if located.target.refusal or job is not None or located.target.path is None:
        return _page(request, located, status_code=409)
    if confirm != "yes":
        return _page(
            request,
            located,
            problem=(
                "Restoring an earlier version needs its confirmation: nothing was restored."
            ),
            status_code=422,
        )
    try:
        restore(
            located.root,
            located.target.path,
            fingerprint=fingerprint,
            supervisor=request.app.state.supervisor,
        )
    except StaleFingerprint as exc:
        return _page(
            request,
            located,
            problem=exc.message.replace("nothing was saved", "nothing was restored"),
            status_code=409,
        )
    except Conflict as exc:
        return _page(request, located, problem=_busy(exc.job), status_code=409)
    except EditRefused as exc:
        return _page(request, located, problem=exc.message, status_code=exc.status)
    return RedirectResponse(
        views.edit_url(located.rel, part=located.part, restored=1), status_code=303
    )


# -- validate --------------------------------------------------------------------------


#: How the plan's re-derived fields are named on the page.
_PLAN_FIELDS = {
    "chapter_count": "Chapters",
    "total_scenes": "Scenes",
    "total_words": "Words",
    "estimated_narration_s": "Narration, estimated",
    "estimated_final_s": "Running time, estimated",
}


def _plan_value(name: str, value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if name.endswith("_s"):
        return reports.fmt_seconds(value)
    return f"{value:,.0f}"


@dataclass
class Validation:
    """One `validate --json` answer, as the page reads it."""

    exit_code: int
    verdict: str | None
    entry: dict
    report: reports.GateReport | None
    problems: list[str]
    #: Its `variant_notes` in words; None when the answer carries none (an
    #: mnp-story from before looks were recorded).
    looks: list[reports.LookNote] | None = None
    #: Its `cast_promotable` in words: gate 10's promotions on this bundle's
    #: own scene counts, noted and never applied (PRD 6.8, 8.2). None when
    #: the answer carries none (an mnp-story from before promotion).
    promotable: list[reports.Promotion] | None = None

    @property
    def content(self) -> dict:
        found = self.entry.get("content")
        return found if isinstance(found, dict) else {}

    @property
    def only_chapter_text(self) -> bool:
        """The script changed and no scene, look or style did: text outside
        the scenes — a chapter's title or cliffhanger, the plan's counts —
        which no scene's audio or image covers."""
        c = self.content
        return (
            bool(c)
            and c.get("unchanged") is False
            and not any(
                self.ids(name)
                for name in (
                    "changed_scenes",
                    "changed_audio",
                    "changed_images",
                    "added_scenes",
                    "removed_scenes",
                    "changed_variants",
                )
            )
            and not c.get("style_changed")
        )

    def ids(self, name: str) -> list[str]:
        found = self.content.get(name)
        return [str(i) for i in found] if isinstance(found, list) else []

    def listed(self, name: str, limit: int = 12) -> str:
        """`0003, 0007 and 4 more`."""
        ids = self.ids(name)
        shown = ", ".join(ids[:limit])
        return shown + (f" and {len(ids) - limit} more" if len(ids) > limit else "")

    @property
    def not_checked(self) -> list[str]:
        found = self.entry.get("not_checked")
        return [str(i) for i in found] if isinstance(found, list) else []

    @property
    def drift(self) -> list[tuple[str, str, str]]:
        out = []
        for item in self.entry.get("plan_drift") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("field") or "")
            out.append(
                (
                    _PLAN_FIELDS.get(name, name.replace("_", " ")),
                    _plan_value(name, item.get("was")),
                    _plan_value(name, item.get("now")),
                )
            )
        return out

    @property
    def structural_failed(self) -> list[str]:
        gates = [g for g in self.entry.get("gates") or [] if isinstance(g, dict)]
        return [
            str(g.get("name"))
            for g in gates
            if g.get("severity") == "structural" and g.get("passed") is False
        ]

    @property
    def policy(self) -> str | None:
        settings = self.entry.get("gate_settings")
        found = settings.get("policy") if isinstance(settings, dict) else None
        return str(found) if found else None


@dataclass
class OtherPart:
    """Another part of the story, as a free `validate --dry-run` of the whole
    story judges it now, against its stamp."""

    number: int
    stamped: str | None
    now: str | None
    failed: list[str] = field(default_factory=list)


def _same_path(a: object, b: Path) -> bool:
    try:
        return Path(str(a)).resolve() == b.resolve()
    except (OSError, ValueError):
        return False


def _entry(payload: dict, bundle: Path) -> dict:
    """The answer's entry for `bundle`: `validate` reports every bundle it
    checked, and here it is asked about one."""
    entries = [e for e in payload.get("bundles") or [] if isinstance(e, dict)]
    for entry in entries:
        if _same_path(entry.get("path"), bundle):
            return entry
    return entries[0] if entries else {}


def _other_parts(
    request: Request, story: StoryInfo, validated: Path
) -> tuple[list[OtherPart], str]:
    """What `validate <story root> --dry-run --json` says of every other part
    whose would-be verdict is not its stamp — and why the check could not be
    made, when it could not.

    Free and writes nothing. A part's promised answers may cite an earlier
    part's scenes, and `validate` checks them against the parts on disk, so a
    cut here can fail a later part without a byte of it changing: its stamp
    still says pass, and production would take it."""
    if story.kind != MULTIPART or len([p for p in story.parts if p.bundle]) < 2:
        return [], ""
    state = request.app.state
    cli: StoryCLI = state.story_cli
    try:
        check_validatable(state.library.root, story.path)
        built = build_free(
            cli.schema(),
            "validate",
            {"bundle": str(story.path)},
            roots=roots(state.settings),
            managed={"as_json": True, "dry_run": True},
        )
        result = cli.run(built.args)
    except NotEditable as exc:
        return [], exc.message
    except RequestError as exc:
        return [], f"this server refused to run it ({exc.error})"
    except StoryCLIError as exc:
        return [], tidy(state.redactor.redact(exc.detail), state.settings.stories_root)
    if result.payload.get("dry_run") is not True:
        # Never read an answer that says it re-stamped as a preview.
        return [], "mnp-story did not answer as a dry run"
    out = []
    for entry in result.payload.get("bundles") or []:
        if not isinstance(entry, dict) or _same_path(entry.get("path"), validated):
            continue
        part = next(
            (
                p
                for p in story.parts
                if p.bundle is not None and _same_path(entry.get("path"), p.bundle.path)
            ),
            None,
        )
        if part is None:
            continue
        now = entry.get("verdict")
        stamped = part.bundle.verdict if part.bundle is not None else None
        if now == stamped:
            continue
        failed = [
            str(g.get("name"))
            for g in entry.get("gates") or []
            if isinstance(g, dict) and g.get("passed") is False
        ]
        out.append(OtherPart(part.number, stamped, str(now) if now else None, failed))
    return out, ""


@router.post("/story/{story_path:path}/edit/validate", response_class=HTMLResponse)
def validate(
    request: Request,
    story_path: str,
    part: PartQuery = None,
    fingerprint: FormText = None,
) -> Response:
    located = _post_target(request, story_path, part)
    if located is None:
        return _not_found(request)
    state = request.app.state
    target = located.target
    job = _active_job(request, located.story)
    if target.bundle is None or job is not None:
        return _page(request, located, status_code=409)
    bundle = target.bundle.path
    context: dict[str, Any] = {
        "nav_here": "edit",
        "story": located.story,
        "part_no": located.part,
        "target": target,
        "validation": None,
        "failure": "",
    }
    cli: StoryCLI = state.story_cli
    before = None
    try:
        check_validatable(located.root, bundle)
        built = build_free(
            cli.schema(),
            "validate",
            {"bundle": str(bundle)},
            roots=roots(state.settings),
            managed={"as_json": True},
        )
        # `validate` takes the story's writer lock in its own process; this
        # names a holder outside this server before it starts.
        with exclusive(
            state.supervisor, bundle, "the bundle is being validated", validating=True
        ):
            # What is about to be stamped, against what the page showed.
            try:
                before = fingerprint_of((bundle / "script.json").read_bytes())
            except OSError:
                before = None
            result = cli.run(built.args)
    except (NotEditable, LockedElsewhere) as exc:
        context["failure"] = exc.message
        return _answer(request, context, 409)
    except Conflict as exc:
        context["failure"] = _busy(exc.job)
        return _answer(request, context, 409)
    except RequestError as exc:
        context["failure"] = f"This server refused to run validate ({exc.error})."
        return _answer(request, context, exc.status)
    except StoryCLIError as exc:
        if exc.error == "ProgramMissing":
            context["failure"] = (
                "mnp-story is not installed beside this server, so it cannot validate "
                "here. Run mnp-story validate on this bundle where it is installed."
            )
        else:
            detail = tidy(state.redactor.redact(exc.detail), state.settings.stories_root)
            context["failure"] = f"mnp-story validate did not re-stamp the bundle: {detail}"
            context["failure_error"] = exc.error
            context["failure_exit"] = exc.exit_code
        return _answer(request, context, exc.status)

    # The report the stamp now rests on, read back as the Story screen reads it.
    fresh = read_bundle(located.root, bundle)
    names = story_screen.character_names(fresh)
    report = None
    problems: list[str] = []
    if fresh.manifest is not None:
        quality, q_problem = story_screen._json(located.root, bundle / "quality_report.json")
        validation, v_problem = story_screen._json(
            located.root, bundle / "validation_report.json"
        )
        problems = [p for p in (q_problem, v_problem) if p]
        report = reports.gate_report(
            verdict=fresh.manifest.gates.quality,
            validated_at=fresh.manifest.validated_at,
            generated_at=fresh.manifest.generated_at,
            quality=quality,
            validation=validation,
            chapters=fresh.chapter_ids,
            stale=bool(fresh.stale),
            stale_why=story_screen._stale_kind(fresh) if fresh.stale else None,
            names=names,
            part=fresh.manifest.part.of > 1,
        )
    problems += fresh.problems
    entry = _entry(result.payload, bundle)
    verdict = entry.get("verdict") or result.payload.get("verdict")
    story = state.library.story(located.story.path)

    # The way back when this stamped edits it should not have: the version
    # kept before them, which Discard no longer offers once they are stamped.
    previous = previous_name = previous_at = None
    after_fingerprint = ""
    try:
        after = read_snapshot(located.root, bundle)
        after_fingerprint = after.fingerprint
        if not after.edited:
            previous = previous_copy(located.root, bundle, after)
    except NotEditable:
        previous = None
    if previous is not None:
        previous_name = previous.name
        previous_at = copy_taken_at(previous)

    others, others_problem = _other_parts(request, story, bundle)
    context.update(
        validation=Validation(
            exit_code=result.exit_code,
            verdict=str(verdict) if verdict else None,
            entry=entry,
            report=report,
            problems=problems,
            looks=(
                reports.look_notes(entry.get("variant_notes"), names)
                if "variant_notes" in entry
                else None
            ),
            promotable=reports.promotions(entry, key="cast_promotable", names=names),
        ),
        bundle=fresh,
        story=story,
        # The page's Validate form carries the fingerprint of the file it
        # showed; a file that changed since was stamped too, and says so.
        unseen_changes=bool(fingerprint) and before is not None and fingerprint != before,
        previous=previous_name,
        previous_at=previous_at,
        fingerprint=after_fingerprint,
        others=others,
        others_problem=others_problem,
        body={
            "report": report,
            "problems": problems,
            "chapter_titles": dict(fresh.chapters),
            "chapter_parts": {c: p.number for p in located.story.parts for c in p.chapters},
            # Said above, from the answer itself, with a way to each scene.
            "looks_shown_above": "variant_notes" in entry,
            "promotable_shown_above": isinstance(entry.get("cast_promotable"), list),
        },
    )
    return _answer(request, context, 200)


def _answer(request: Request, context: dict, status_code: int) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request, "edit_validated.html", context, status_code=status_code
    )


__all__ = ["router"]
