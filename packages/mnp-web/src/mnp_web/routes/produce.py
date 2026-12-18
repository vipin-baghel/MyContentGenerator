"""The Produce screen, before there is anything to produce with. PRD 12.5 "Produce".

Stages 2-4 — speech, characters and images, assembly — are `mnp-produce`, and it
is not built. So this page says so plainly, says whether `mnp-produce` is
installed, and lists every bundle under the stories root as it would stand
before production today: **ready** — what `mnp-produce run --story <bundle>`
will accept (PRD 4.5, 11.3) — or **not ready**, with why and the way on.

Ready is the check production refuses on, never a copy of it: the bundle's
manifest and script read through `mnp_core`'s own loader (`load_bundle`, by way
of the Library), the stamp trusted only when `mnp_core.models.bundle.
validation_problem` finds nothing — staleness decided by content, so a bundle
copied with every mtime reset is still ready once its `bundle.json` carries
`manifest_hash` (one stamped before that falls back to its mtime), and one
edited since its stamp is not — and a verdict, as `bundle.json` records it, of
`pass` or `pass_with_warnings`. A `fail` is what `bundle.json` carries
precisely so that production can refuse it without an exit code (PRD 4.5,
11.3).

It starts nothing and writes nothing — no process, not `mnp-story` either — so
it is served with `mnp-story` uninstalled (NFR20), and a page view never
creates the workspace: a run in progress is looked for only when the
supervisor is already up, as the Library does.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from mnp_core.models.bundle import BUNDLE_VERSION

from mnp_web.launch import roots
from mnp_web.library import (
    BUNDLE,
    IN_PROGRESS,
    MULTIPART,
    OUTLINE_ONLY,
    BundleInfo,
    Library,
    StoryInfo,
    link_out,
    resolve_story_path,
    stale_reason,
)
from mnp_web.produce_settings import config_args
from mnp_web.producecli import ProduceCLIError
from mnp_web.runs import BundleHeld, Conflict, ProgramMissing

router = APIRouter()

#: The verdicts production takes: `pass_with_warnings` is shown in its
#: confirmation (PRD 11.3), and `fail` is refused.
PRODUCIBLE = ("pass", "pass_with_warnings")


@dataclass
class Candidate:
    """One bundle — or one folder with no bundle yet — as production would
    find it today."""

    story: StoryInfo
    #: The bundle folder relative to the stories root: what `--story` names.
    rel: str
    title: str
    part: int | None = None
    parts: int | None = None
    bundle: BundleInfo | None = None
    ready: bool = False
    #: Why it is not ready, in a sentence; "" when it is.
    why: str = ""
    #: `mnp_core`'s own words behind `why`, when there are any.
    detail: str = ""
    #: What to do about it, when a screen here can help: `edit` (the Edit
    #: screen validates), `story` (read what is there), `run` (wait for the
    #: run in `run_id`), `upgrade` (a newer mnp-story and mnp-web read it;
    #: nothing here can).
    remedy: str = ""
    run_id: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def verdict(self) -> str | None:
        return self.bundle.verdict if self.bundle and self.bundle.manifest else None

    @property
    def plan(self):
        return self.bundle.manifest.plan if self.bundle and self.bundle.manifest else None

    @property
    def validated_at(self):
        return (
            self.bundle.manifest.validated_at if self.bundle and self.bundle.manifest else None
        )


def _judge(candidate: Candidate, bundle: BundleInfo, story: StoryInfo | None = None) -> None:
    """Ready, or why not, by what production's loader decides."""
    candidate.bundle = bundle
    if bundle.manifest is not None and bundle.manifest.bundle_version > BUNDLE_VERSION:
        # Not `edit`: the mnp-story beside this server reads `mnp_core`'s
        # version too, and its validate refuses the bundle (exit 12).
        candidate.why = (
            f"It was written by a newer mnp-story (bundle_version "
            f"{bundle.manifest.bundle_version}; this installation reads {BUNDLE_VERSION}), "
            "so neither this server nor the mnp-story and mnp-produce beside it can read "
            "or validate it. Upgrade them."
        )
        candidate.remedy = "upgrade"
        return
    if not bundle.loaded:
        shown = "; ".join(bundle.problems[:2]) or "it does not read"
        candidate.why = "It does not read as a bundle, so mnp-produce will refuse it."
        candidate.detail = shown
        candidate.remedy = "edit" if bundle.manifest is not None else "story"
        return
    manifest = bundle.manifest
    assert manifest is not None
    why = stale_reason(bundle)
    if why is not None:
        # One account of staleness for every screen (`library.stale_reason`).
        candidate.why = (
            f"{why.sentence}, so nothing vouches for its hashes and mnp-produce will refuse "
            "it. Validate it first."
            if why.kind == "never"
            else f"{why.sentence}, so its stamp no longer vouches for it and mnp-produce "
            "will refuse it. Validate it again."
        )
        if why.note:
            candidate.notes.append(why.note)
        candidate.detail = why.detail
        candidate.remedy = "edit"
        return
    if manifest.gates.quality not in PRODUCIBLE:
        candidate.why = (
            "Its verdict is fail — a structural check did not pass, or under the fail "
            "policy any check — and bundle.json records that so mnp-produce can refuse it. "
            "Fix what the gate report names, then validate."
        )
        candidate.remedy = "edit"
        return
    candidate.ready = True
    if manifest.gates.quality == "pass_with_warnings":
        candidate.notes.append(
            "Passed with warnings: mnp-produce's confirmation states that before anything "
            "is spent (PRD 11.3). The gate report says which checks warned."
        )
    part = story.part(manifest.part.number) if story is not None else None
    if part is not None and story is not None and story.earlier_parts_changed(part):
        # Production would take it — its own files match its stamp — but the
        # stamp was taken against parts that have since lost or gained a
        # scene, which is what its promised answers cite.
        candidate.notes.append(
            "The parts before it have changed since it was validated — a scene was cut or "
            "added — so a promised answer it cites may no longer exist, and its verdict "
            "may no longer hold. mnp-produce would still take it; validate it again first "
            "to know."
        )


def candidates(stories: list[StoryInfo], active: dict[str, object]) -> list[Candidate]:
    """Every story's bundles, or the story itself when it has none, judged."""
    out: list[Candidate] = []
    for story in stories:
        busy = active.get(story.rel)
        if story.linked_out:
            out.append(
                Candidate(
                    story,
                    story.rel,
                    story.title,
                    why="It is a link to a folder outside the stories root, so it is not read.",
                )
            )
            continue
        if story.kind == MULTIPART:
            total = story.parts_total
            for part in story.parts:
                # The folder its manifest was found in (`find_parts`), which
                # need not be named `part_NN`.
                rel = (
                    part.bundle.rel
                    if part.bundle is not None
                    else f"{story.rel}/part_{part.number:02d}"
                )
                item = Candidate(
                    story,
                    rel,
                    part.title or story.title,
                    part=part.number,
                    parts=total,
                    remedy="story",
                )
                out.append(item)
                if story.ambiguous:
                    item.bundle = part.bundle
                    item.why = _TWO_STORIES
                elif story.part_conflicts:
                    item.bundle = part.bundle
                    item.why = (
                        "Which bundles are this story's parts cannot be told — "
                        + "; ".join(story.part_conflicts[:2])
                        + ". mnp-story validate refuses the story until it can, and a "
                        "copy of a part is not something to produce by mistake."
                    )
                elif part.linked_out:
                    item.why = (
                        f"part_{part.number:02d}/ is a link out of the stories root, so it "
                        "is not read."
                    )
                elif part.bundle is None:
                    item.why = (
                        f"Part {part.number} has no bundle yet ({part.state_words}). Its "
                        "prose has to be written first."
                    )
                elif part.status != "written":
                    item.bundle = part.bundle
                    why = (
                        "story.json does not list it"
                        if part.status == "found"
                        else f"story.json records it as {part.status}"
                    )
                    item.why = (
                        f"It is not a finished part — {why} — so a later run may still "
                        "rewrite it."
                    )
                else:
                    _judge(item, part.bundle, story)
            if story.ambiguous and story.root_bundle is not None:
                out.append(
                    Candidate(
                        story,
                        story.rel,
                        story.root_bundle.title,
                        bundle=story.root_bundle,
                        why=_TWO_STORIES,
                        remedy="story",
                    )
                )
        elif story.kind == BUNDLE or story.bundles:
            item = Candidate(story, story.rel, story.title)
            out.append(item)
            _judge(item, story.bundles[0], story)
        elif story.kind == OUTLINE_ONLY:
            out.append(
                Candidate(
                    story,
                    story.rel,
                    story.title,
                    why=(
                        "It is an outline — the blueprint and the arc outline — with no prose "
                        "yet, so there is nothing to narrate or draw."
                    ),
                    remedy="story",
                )
            )
        elif story.kind == IN_PROGRESS:
            out.append(
                Candidate(
                    story,
                    story.rel,
                    story.title,
                    why="A run has checkpointed here and has not written its bundle yet.",
                    remedy="story",
                )
            )
        else:
            shown = "; ".join(story.all_problems[:2]) or "it does not read as a story"
            out.append(
                Candidate(
                    story,
                    story.rel,
                    story.title,
                    why="It does not read as a story.",
                    detail=shown,
                    remedy="story",
                )
            )
        if busy is not None:
            for item in out:
                if item.story is story:
                    item.ready = False
                    item.why = (
                        f"Run {busy.run_id} is {busy.status} on this story, so its bundle "
                        "may still change."
                    )
                    item.detail = ""
                    item.notes = []
                    item.remedy = "run"
                    item.run_id = busy.run_id
    return out


def _active(workspace, block: str) -> str:
    """`<block>.provider` as produce.yaml says, "" when it does not."""
    from mnp_web.produce_settings import read_settings

    found = read_settings(workspace).get(block)
    provider = found.get("provider") if isinstance(found, dict) else None
    return str(provider) if provider else ""


def _active_tts(workspace) -> str:
    return _active(workspace, "tts")


_TWO_STORIES = (
    "Its folder holds two stories — a single bundle at its root beside a story in "
    "parts — so which one production should read is not something this page decides. "
    "Move whichever is not wanted out of the folder."
)


@router.get("/produce", response_class=HTMLResponse)
def produce(request: Request) -> HTMLResponse:
    state = request.app.state
    catalogue: Library = state.library
    stories = catalogue.stories()

    # Runs this server is supervising, by story — only when the supervisor is
    # up, so a page view never creates the workspace (as on the Library).
    active: dict[str, object] = {}
    supervisor = state.supervisor
    if supervisor.started and supervisor.index.active():
        for story in stories:
            job = supervisor.conflict(story.path)
            if job is not None:
                active[story.rel] = job

    found = candidates(stories, active)
    return state.templates.TemplateResponse(
        request,
        "produce.html",
        {
            "nav_here": "produce",
            "settings": state.settings,
            "ready": [c for c in found if c.ready],
            "not_ready": [c for c in found if not c.ready],
            # The program this server would run, as it would find it.
            "produce_program": state.produce_cli.installed,
            # Which TTS provider a production uses: what produce.yaml says, the
            # file the Settings screen writes; mnp-produce's default otherwise.
            # Read, not asked: this page starts no process.
            "narration_active": _active_tts(state.settings.workspace),
            "images_active": _active(state.settings.workspace, "image"),
            # The program this server would run, as it would find it — an
            # explicit one included — never a second lookup of its own.
            "story_program": state.story_cli.installed,
        },
    )


# -- reviewing and starting a production ---------------------------------------------------

#: How much of a typed value a page shows back.
MAX_ECHO = 200


def _bundle_folder(request: Request, rel: str):
    """The bundle folder `rel` names, or None: a story folder or a part, under
    the root, holding a `bundle.json`, with no link out of the root."""
    state = request.app.state
    path = resolve_story_path(roots(state.settings), rel or "")
    if path is None or not (path / "bundle.json").is_file():
        return None
    return path


def _dry_run(request: Request, path, chapters: str, project: str) -> dict:
    state = request.app.state
    args = ["run", "--story", str(path), "--dry-run", "--json"]
    args += config_args(state.settings.workspace)
    if chapters:
        args += ["--chapters", chapters]
    if project:
        args += ["-o", project]
    try:
        payload, _ = state.produce_cli.run(args)
    except ProduceCLIError as exc:
        if exc.payload.get("checks") is not None:
            return exc.payload
        raise
    return payload


def _digest(payload: dict, chapters: str, settings_file) -> str:
    """What the confirmation vouches for: the price, providers, project and
    scope, and the settings it was priced under. A change gets a fresh review."""
    estimate = payload.get("estimate") or {}
    try:
        settings_bytes = settings_file.read_bytes() if settings_file.is_file() else b""
    except OSError:
        settings_bytes = b""
    basis = {
        "total_usd": estimate.get("total_usd"),
        "tts": estimate.get("tts_provider"),
        "image": estimate.get("image_provider"),
        "project": payload.get("project"),
        "chapters": chapters,
        "fatal": sorted(c["name"] for c in payload.get("checks", []) if c.get("fatal")),
        "settings": hashlib.sha256(settings_bytes).hexdigest(),
    }
    return hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()[:24]


def _review_page(
    request: Request,
    rel: str,
    path,
    payload: dict,
    *,
    chapters: str,
    problems: list[str] | None = None,
    max_cost: str = "",
    status: int = 200,
) -> HTMLResponse:
    state = request.app.state
    from mnp_web.produce_settings import settings_path

    estimate = payload.get("estimate") or {}
    checks = payload.get("checks") or []
    paid = float(estimate.get("total_usd") or 0) > 0
    return state.templates.TemplateResponse(
        request,
        "produce_review.html",
        {
            "nav_here": "produce",
            "settings": state.settings,
            "rel": rel,
            "title": _title(path),
            "payload": payload,
            "estimate": estimate,
            "checks": checks,
            "fatal": [c for c in checks if c.get("fatal")],
            "paid": paid,
            "ceiling_required": paid and state.settings.require_max_cost,
            "chapters": chapters,
            "digest": _digest(payload, chapters, settings_path(state.settings.workspace)),
            "problems": problems or [],
            "max_cost": max_cost[:MAX_ECHO],
            "continues": _continues(str(payload.get("project") or "")),
        },
        status_code=status,
    )


def _continues(project: str) -> bool:
    """Whether the review's project is an existing production to resume."""
    from pathlib import Path

    return bool(project) and (Path(project) / "run.json").is_file()


def _title(path) -> str:
    try:
        return str(json.loads((path / "script.json").read_text(encoding="utf-8")).get("title"))
    except (OSError, ValueError):
        return path.name


def _message(request: Request, title: str, lines: list[str], status: int) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request,
        "message.html",
        {
            "nav_here": "produce",
            "title": title,
            "lines": lines,
            "links": [("/produce", "Back to Produce")],
        },
        status_code=status,
    )


@router.get("/produce/review", response_class=HTMLResponse)
def review(
    request: Request,
    story: str = Query(default="", max_length=1000),
    chapters: str = Query(default="", max_length=200),
    project: str = Query(default="", max_length=1000),
) -> Response:
    """The production's free pre-flight and price. Starts nothing. With
    `project`, the review of continuing that project (`--resume`)."""
    if not story:
        return RedirectResponse("/produce", status_code=303)
    path = _bundle_folder(request, story)
    if path is None:
        return request.app.state.templates.TemplateResponse(
            request, "not_found.html", {}, status_code=404
        )
    state = request.app.state
    if not state.produce_cli.installed:
        return _message(
            request, "mnp-produce is not installed", ["Nothing can be produced here."], 503
        )
    shown = link_out(state.library.root, path)
    if shown is not None:
        return _message(
            request,
            "Not reviewed",
            [f"{shown} is a link out of the stories root, so the bundle is not produced."],
            409,
        )
    try:
        payload = _dry_run(request, path, chapters.strip(), project.strip())
    except ProduceCLIError as exc:
        return _message(request, "Not reviewed", [exc.detail or exc.error], exc.status)
    return _review_page(request, story, path, payload, chapters=chapters.strip())


@router.post("/produce/start")
def start(
    request: Request,
    story: Annotated[str, Form()] = "",
    chapters: Annotated[str, Form()] = "",
    project: Annotated[str, Form()] = "",
    digest: Annotated[str, Form()] = "",
    max_cost: Annotated[str, Form()] = "",
    confirm: Annotated[str, Form()] = "",
) -> Response:
    """Start the production the review showed, once confirmed."""
    state = request.app.state
    path = _bundle_folder(request, story)
    if path is None:
        return state.templates.TemplateResponse(request, "not_found.html", {}, status_code=404)
    if not state.produce_cli.installed:
        return _message(request, "mnp-produce is not installed", ["Nothing was started."], 503)
    shown = link_out(state.library.root, path)
    if shown is not None:
        return _message(
            request,
            "Not started",
            [f"{shown} is a link out of the stories root, so the bundle is not produced."],
            409,
        )
    chapters = chapters.strip()
    try:
        payload = _dry_run(request, path, chapters, project.strip())
    except ProduceCLIError as exc:
        return _message(request, "Not started", [exc.detail or exc.error], exc.status)
    from mnp_web.produce_settings import pinned_settings, settings_path

    now = _digest(payload, chapters, settings_path(state.settings.workspace))
    estimate = payload.get("estimate") or {}
    paid = float(estimate.get("total_usd") or 0) > 0

    def again(problems: list[str], status: int) -> HTMLResponse:
        return _review_page(
            request,
            story,
            path,
            payload,
            chapters=chapters,
            problems=problems,
            max_cost=max_cost,
            status=status,
        )

    if now != digest:
        return again(
            [
                "What this production would do changed since the review (its price, "
                "providers, project or settings), so nothing was started. This is the "
                "review as it stands now."
            ],
            409,
        )
    if any(c.get("fatal") for c in payload.get("checks", [])):
        return again(["A check fails, so nothing was started."], 409)
    if confirm != "on":
        return again(["Tick the confirmation to start it; nothing was started."], 422)
    ceiling = None
    if max_cost.strip():
        try:
            ceiling = float(max_cost)
        except ValueError:
            ceiling = -1.0
        if not ceiling >= 0:
            return again(["The ceiling must be a number of dollars, 0 or more."], 422)
    if paid and state.settings.require_max_cost and ceiling is None:
        return again(
            ["A production that costs money needs a ceiling; nothing was started."], 422
        )
    target = str(payload.get("project"))
    args = ["run", "--story", str(path), "-o", target, "--log-json"]
    if _continues(target):
        args.append("--resume")
    pin = pinned_settings(state.settings.workspace)
    if pin is not None:
        args += ["--config", str(pin)]
    if chapters:
        args += ["--chapters", chapters]
    if ceiling is not None:
        args += ["--max-cost", f"{ceiling:g}"]
    if paid:
        # The CLI asks before spending and, with no terminal, refuses without
        # --yes: the confirmation just given is that answer (PRD 12.6).
        args.append("--yes")
    try:
        job = state.supervisor.submit(
            "produce",
            args,
            bundle=path,
            request={"story": story, "chapters": chapters, "max_cost": ceiling},
            program=state.produce_cli.program,
        )
    except (Conflict, BundleHeld, ProgramMissing) as exc:
        return again([f"Nothing was started: {exc}"], 409)
    return RedirectResponse(f"/runs/{job.run_id}", status_code=303)


__all__ = ["PRODUCIBLE", "Candidate", "candidates", "router"]
