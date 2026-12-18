"""Regenerate a chapter, re-run the consistency audit. PRD 11.2, 12.5, 12.6.

    GET  /story/{path}/regenerate?chapter=ch_NN   the form: the chapter, and the
                                                  notes the prompt is given
    POST /story/{path}/regenerate                 pre-flight it and open its review
    GET  /story/{path}/audit[?part=N]             the form: every chapter, or some
    POST /story/{path}/audit                      pre-flight it and open its review

Both commands spend money, so both are admitted exactly as `generate` and
`outline` are (PRD 12.6): the form pre-flights the run with its own free
`--dry-run --json` (`launch.prepare`, which refuses a run on a bundle another
run holds, or one reached through a link out of the stories root) and opens a
review behind a one-time token; the review states the price, what the run
rewrites — for a regeneration, plainly, the hand edits to the chapter it
replaces — and the ceiling, which is mandatory; only its confirmation starts
the run (`routes.new._start` → `launch.start_run`, which pre-flights it again
and re-checks what it does to the folder against what the review showed), and
that confirmation is the one thing that becomes `--yes` (both commands' pre-
flights say the CLI asks: `launch.cli_asks`). The run is then an
ordinary job on the Run screen. A refusal mnp-story gives — no checkpoint, the
part's other chapters edited by hand, notes too long, a price above the
ceiling — is shown on the form in its words, and nothing is spent.

Nothing here reads the checkpoint or decides what can be regenerated: the
pre-flight says. And nothing runs while the Edit screen holds the bundle, or
edits it while a run does (`Supervisor.hold`, `Conflict`): a run's bundle is
the story's folder for a regeneration, which rewrites its part and its
checkpoint, and the part's for an audit, which reads it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from mnp_core.models.script import CHAPTER_ID_RE
from starlette.concurrency import run_in_threadpool

from mnp_web import forms, views
from mnp_web.backends import of as backend_of
from mnp_web.backends import of_folder as backend_of_folder
from mnp_web.backends import statuses as backend_statuses
from mnp_web.commands import RequestError, command_spec, has_param
from mnp_web.launch import cli_asks, roots, safe_schema
from mnp_web.library import (
    BUNDLE,
    MULTIPART,
    BundleInfo,
    StoryInfo,
    looks_like_story,
    resolve_story_path,
    tidy,
)
from mnp_web.reviews import Review
from mnp_web.storycli import StoryCLIError

router = APIRouter()

_PART_DIR = re.compile(r"^part_(\d+)$")
#: A posted part number: ASCII digits, as the GET's `part` query takes them.
_PART_RE = re.compile(r"[0-9]{1,2}")
#: "at most 2000 characters": how `regen-chapter --notes` states its bound
#: in its own help (`schema --json`), which is where the bound is read from.
_AT_MOST = re.compile(r"at most ([\d,]+) characters")
#: What is shown back of notes past their bound: far past it, nothing.
_SHOWN_BACK = 4


def notes_bound(schema: dict | None) -> int | None:
    """The most of `--notes` that reaches the prompt, as `regen-chapter`
    states it in its own help — never a copy of the number. None when the
    help does not say, and then the pre-flight's refusal is the bound."""
    if not schema:
        return None
    try:
        spec = command_spec(schema, "regen-chapter")
    except RequestError:
        return None
    for param in spec.get("params") or []:
        if param.get("name") == "notes":
            found = _AT_MOST.search(str(param.get("help") or ""))
            if found:
                return int(found.group(1).replace(",", ""))
    return None


# -- what is offered where ------------------------------------------------------------


def _written(story: StoryInfo) -> list[BundleInfo]:
    """The bundles of `story` that read, part by part."""
    if story.linked_out or story.ambiguous or story.part_conflicts:
        return []
    if story.kind == BUNDLE:
        return [b for b in story.bundles if b.loaded]
    if story.kind == MULTIPART:
        return [
            p.bundle
            for p in story.parts
            if p.bundle is not None and p.bundle.loaded and p.status == "written"
        ]
    return []


def regen_offered(story: StoryInfo) -> bool:
    """Whether "Regenerate this chapter…" is offered: a written bundle that
    reads, and the checkpoint the regeneration is written against. What else
    it needs, its pre-flight says."""
    return bool(_written(story)) and story.has_checkpoint


def regen_blocked(story: StoryInfo, chapter_id: str) -> str:
    """Why a regeneration of `chapter_id` would be refused for hand edits
    elsewhere in its part, as `show --what checkpoint` says — its part's
    bundle holds other chapters, or fields outside the chapters, otherwise
    than the checkpoint would write them (`folder.bundles[].edited_chapters`,
    `edited_fields`), validated or not — or "" when it says nothing of the
    kind, or was not asked (the pre-flight then says). Never worked out here:
    read from the view the Story screen already holds."""
    view = story.checkpoint
    if view is None or not view.known:
        return ""
    part = next(
        (
            p.get("number")
            for p in view.parts
            if chapter_id in [str(c) for c in p.get("chapters") or []]
        ),
        None,
    )
    for entry in view.folder.get("bundles") or []:
        if not isinstance(entry, dict) or entry.get("part") != part:
            continue
        elsewhere = [str(c) for c in entry.get("edited_chapters") or [] if c != chapter_id]
        fields = [str(f) for f in entry.get("edited_fields") or []]
        edits = [*elsewhere, *fields]
        if edits:
            where = f"part {part}'s bundle" if len(view.parts) > 1 else "the bundle"
            return (
                f"{where} holds hand edits the checkpoint does not ({'; '.join(edits)}), "
                "and a regeneration writes it again from the checkpoint, which would "
                "revert them"
            )
    return ""


def audit_offered(story: StoryInfo) -> bool:
    """Whether "Re-run the consistency audit…" is offered: a written bundle
    that reads. What else it needs (the record, the blueprint), its
    pre-flight says."""
    return bool(_written(story))


# -- locating --------------------------------------------------------------------------


@dataclass
class Place:
    """The story a form is for, and the part and chapter it is about."""

    story: StoryInfo
    bundle: BundleInfo | None = None
    part: int | None = None

    @property
    def rel(self) -> str:
        return self.story.rel


def _not_found(request: Request) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request, "not_found.html", {}, status_code=404
    )


def _story(request: Request, story_path: str) -> StoryInfo | Response | None:
    """The story at `story_path`; a redirect for a part folder, which is
    reached through its story; None for anything else."""
    state = request.app.state
    where = roots(state.settings)
    path = resolve_story_path(where, story_path)
    if path is None or not looks_like_story(path):
        return None
    match = _PART_DIR.match(path.name)
    if match and path.parent != where.stories_root.resolve():
        parent = path.parent
        if (parent / "story.json").is_file() or any(
            _PART_DIR.match(p.name) for p in parent.iterdir() if p.is_dir()
        ):
            return path
    return state.library.story(path)


def _part_of(story: StoryInfo, number: int | None) -> tuple[BundleInfo | None, int | None]:
    written = _written(story)
    if story.kind == MULTIPART:
        for bundle in written:
            if bundle.manifest is not None and bundle.manifest.part.number == number:
                return bundle, number
        if written and written[0].manifest is not None:
            return written[0], written[0].manifest.part.number
        return None, None
    return (written[0], None) if written else (None, None)


def _chapter_part(story: StoryInfo, chapter: str) -> tuple[BundleInfo | None, int | None]:
    for bundle in _written(story):
        if chapter in bundle.chapter_ids:
            number = bundle.manifest.part.number if story.kind == MULTIPART else None
            return bundle, number
    return None, None


def _to_story_route(request: Request, path: Path, what: str) -> RedirectResponse:
    """A part folder's form, reached through its story: an audit's for that
    part, a regeneration's for the chapter it asked about."""
    where = roots(request.app.state.settings)
    rel = path.parent.relative_to(where.stories_root.resolve()).as_posix()
    number = int(_PART_DIR.match(path.name).group(1))  # type: ignore[union-attr]
    chapter = request.query_params.get("chapter")
    if what == "audit":
        query = f"?part={number}"
    elif chapter and CHAPTER_ID_RE.fullmatch(chapter):
        query = f"?chapter={chapter}"
    else:
        query = ""
    return RedirectResponse(
        "/story/" + quote(rel, safe="/") + f"/{what}{query}", status_code=303
    )


def _active(request: Request, story: StoryInfo):
    supervisor = request.app.state.supervisor
    return supervisor.conflict(story.path) if supervisor.started else None


def _story_link(place: Place, *, section: str | None = None, chapter: str | None = None):
    url = views.story_url(place.rel, part=place.part, section=section)
    return url + (f"#{chapter}" if chapter else "")


# -- the backend ------------------------------------------------------------------------


def backend_param(schema: dict | None, command: str) -> forms.Field | None:
    """The backend choice for `command` — the same radio buttons the New
    story form shows (`forms.backend_field`) — or None when the command
    takes no `--provider` (an older mnp-story)."""
    if not schema:
        return None
    param = next(
        (p for p in forms.command_params(schema, command) if p.get("name") == forms.BACKEND),
        None,
    )
    return forms.backend_field(schema, param) if param is not None else None


def story_backend(
    request: Request, schema: dict | None, story: StoryInfo, command: str
) -> tuple[str, str]:
    """The backend `command` (a regeneration or an audit) of `story` defaults
    to, and why: the one the run that wrote it used, where this server
    started that run (`backends.of_folder`: its `--provider`, or its
    preset's), else the CLI's default — said so, since the story may have
    been written on another."""
    field = backend_param(schema, command)
    default = field.placeholder if field is not None else ""
    found = backend_of_folder(request.app.state, schema, story.path)
    if found is not None:
        how = " (from its preset)" if found.via_preset else ""
        return found.name, (
            f"Pre-selected: {found.name}, the backend run {found.run_id} "
            f"({found.command}), which wrote this story, used{how}."
        )
    return default, (
        "This server did not start the run that wrote this story, so it cannot say which "
        "backend that run used: the default is pre-selected. Choose the account you mean "
        "to bill."
    )


def _backend_page(
    request: Request, schema: dict | None, command: str, story: StoryInfo, posted: str
) -> dict:
    """What `_backend_field.html` needs on a regenerate or re-audit form: the
    operator's choice when one was posted, else the story's backend."""
    field = backend_param(schema, command)
    if field is None:
        return {"backend_field": None}
    offered = [value for value, _ in field.choices]
    if posted in offered:
        chosen, source = posted, ""
    else:
        chosen, source = story_backend(request, schema, story, command)
    return {
        "backend_field": field,
        "backend_chosen": chosen,
        "backend_source": source,
        "backends": {s.name: s for s in backend_statuses(request.app.state)},
    }


def _chosen_backend(
    request: Request, command: str, story: StoryInfo, form: dict[str, list[str]]
) -> tuple[str | None, str | None]:
    """The backend to send, and a problem: the one posted, else the story's
    (a form that posted none is not a browser's — its radio always posts).
    `(None, None)` when the command takes no `--provider`."""
    schema = safe_schema(request.app.state.story_cli)
    field = backend_param(schema, command)
    if field is None:
        return None, None
    posted = _one(form, field.name).strip()
    offered = [value for value, _ in field.choices]
    if posted and posted not in offered:
        refused = dict(field.disabled)
        why = f": {refused[posted]}" if posted in refused else ""
        return None, f"The backend {posted[:40]!r} is not one mnp-story offers{why}."
    if posted:
        return posted, None
    chosen, _ = story_backend(request, schema, story, command)
    return chosen or None, None


# -- regenerate a chapter --------------------------------------------------------------


@router.get("/story/{story_path:path}/regenerate", response_class=HTMLResponse)
def regenerate_form(
    request: Request,
    story_path: str,
    chapter: str | None = Query(default=None, max_length=8),
) -> Response:
    found = _story(request, story_path)
    if found is None:
        return _not_found(request)
    if isinstance(found, Path):
        return _to_story_route(request, found, "regenerate")
    return _regen_page(request, found, chapter=chapter)


def _regen_page(
    request: Request,
    story: StoryInfo,
    *,
    chapter: str | None,
    notes: str = "",
    provider: str = "",
    problems: list[str] | tuple[str, ...] = (),
    status: int = 200,
) -> HTMLResponse:
    state = request.app.state
    wanted = chapter if chapter and CHAPTER_ID_RE.fullmatch(chapter) else None
    bundle, part = _chapter_part(story, wanted) if wanted else (None, None)
    place = Place(story=story, bundle=bundle, part=part)
    schema = safe_schema(state.story_cli)
    bound = notes_bound(schema)
    too_long = bound is not None and len(notes) > bound * _SHOWN_BACK
    chapters = [
        (
            b.manifest.part.number if story.kind == MULTIPART and b.manifest else None,
            chapter_id,
            title,
        )
        for b in _written(story)
        for chapter_id, title in b.chapters
    ]
    title = next((t for _, c, t in chapters if c == wanted), "") if wanted else ""
    return state.templates.TemplateResponse(
        request,
        "regen_form.html",
        {
            **_backend_page(request, schema, "regen-chapter", story, provider),
            "nav_here": "library",
            "story": story,
            "place": place,
            "chapter": wanted if bundle is not None else None,
            "asked": chapter,
            "chapter_title": title,
            "chapters": chapters,
            "offered": regen_offered(story),
            "job": _active(request, story),
            "cli": schema is not None and has_command(schema, "regen-chapter"),
            "notes": "" if too_long else notes,
            "notes_length": len(notes),
            "notes_too_long": too_long,
            "bound": bound,
            "problems": list(problems),
            "stale": bundle is not None and bool(bundle.stale),
            "back": _story_link(place, section="transcript", chapter=wanted),
        },
        status_code=status,
    )


def has_command(schema: dict, command: str) -> bool:
    try:
        spec = command_spec(schema, command)
    except RequestError:
        return False
    return has_param(spec, "dry_run")


async def _form(request: Request) -> dict[str, list[str]]:
    form = await request.form()
    out: dict[str, list[str]] = {}
    for key, value in form.multi_items():
        if isinstance(value, str):
            out.setdefault(key, []).append(value)
    return out


def _one(form: dict[str, list[str]], name: str) -> str:
    values = form.get(name) or [""]
    return values[-1]


@router.post("/story/{story_path:path}/regenerate", response_class=HTMLResponse)
async def regenerate_review(request: Request, story_path: str) -> Response:
    form = await _form(request)
    return await run_in_threadpool(_regen_review, request, story_path, form)


def _regen_review(request: Request, story_path: str, form: dict[str, list[str]]) -> Response:
    found = _story(request, story_path)
    if found is None or isinstance(found, Path):
        return _not_found(request)
    story = found
    chapter = _one(form, "chapter").strip()
    notes = _one(form, "notes").strip()
    posted_backend = _one(form, forms.BACKEND).strip()

    def again(*problems: str, status: int = 422) -> HTMLResponse:
        return _regen_page(
            request,
            story,
            chapter=chapter,
            notes=notes,
            provider=posted_backend,
            problems=problems,
            status=status,
        )

    if not CHAPTER_ID_RE.fullmatch(chapter):
        return again("Choose a chapter to regenerate.")
    bundle, part = _chapter_part(story, chapter)
    if bundle is None or not regen_offered(story):
        return again(
            f"{chapter} is not a written chapter of this story that can be regenerated."
        )
    job = _active(request, story)
    if job is not None:
        return again(
            f"Run {job.run_id} ({job.command}) is {job.status} on this story: nothing is "
            "started here until it ends.",
            status=409,
        )
    state = request.app.state
    bound = notes_bound(safe_schema(state.story_cli))
    if bound is not None and len(notes) > bound:
        return again(
            f"The notes are {len(notes):,} characters, and mnp-story gives the prompt at most "
            f"{bound:,}: say what to change in fewer words. Nothing was priced or spent."
        )
    options = {"bundle": str(story.path), "chapter": chapter}
    if notes:
        options["notes"] = notes
    provider, problem = _chosen_backend(request, "regen-chapter", story, form)
    if problem:
        return again(problem)
    if provider:
        # Always sent: the account a regeneration bills is chosen, never the
        # CLI's default by omission.
        options[forms.BACKEND] = provider
    place = Place(story=story, bundle=bundle, part=part)
    from mnp_web.routes.new import open_review

    try:
        review = open_review(
            request,
            "regen-chapter",
            options,
            back=(
                _story_link(place, section="transcript", chapter=chapter),
                "Back to the story",
            ),
        )
    except (RequestError, StoryCLIError) as exc:
        return again(*_refusal(request, exc), status=409 if _status(exc) == 409 else 422)
    return RedirectResponse(f"/review/{review.token}", status_code=303)


def _status(exc: Exception) -> int:
    return int(getattr(exc, "status", 422) or 422)


def _refusal(request: Request, exc: Exception) -> list[str]:
    """A refusal, in the words of whoever refused, with paths under the
    stories root shown relative to it."""
    settings = request.app.state.settings
    if isinstance(exc, StoryCLIError):
        if exc.payload is None:
            return [tidy(exc.detail, settings.stories_root)]
        return [
            "mnp-story refused, and nothing was spent: "
            + tidy(exc.detail or exc.error, settings.stories_root)
        ]
    if isinstance(exc, RequestError):
        return [tidy(p, settings.stories_root) for p in (exc.problems or [exc.detail])]
    return [str(exc)]


# -- re-run the audit --------------------------------------------------------------------


@router.get("/story/{story_path:path}/audit", response_class=HTMLResponse)
def audit_form(
    request: Request,
    story_path: str,
    part: int | None = Query(default=None, ge=1, le=99),
) -> Response:
    found = _story(request, story_path)
    if found is None:
        return _not_found(request)
    if isinstance(found, Path):
        return _to_story_route(request, found, "audit")
    return _audit_page(request, found, part=part)


def _audit_page(
    request: Request,
    story: StoryInfo,
    *,
    part: int | None,
    chosen: list[str] | None = None,
    scope: str = "all",
    provider: str = "",
    problems: list[str] | tuple[str, ...] = (),
    status: int = 200,
) -> HTMLResponse:
    state = request.app.state
    bundle, number = _part_of(story, part)
    place = Place(story=story, bundle=bundle, part=number)
    schema = safe_schema(state.story_cli)
    return state.templates.TemplateResponse(
        request,
        "audit_form.html",
        {
            **_backend_page(request, schema, "audit", story, provider),
            "nav_here": "library",
            "story": story,
            "place": place,
            "bundle": bundle,
            "offered": audit_offered(story),
            "job": _active(request, story),
            "cli": schema is not None and has_command(schema, "audit"),
            "chosen": set(chosen or []),
            "scope": scope,
            "problems": list(problems),
            "back": _story_link(place, section="continuity"),
        },
        status_code=status,
    )


@router.post("/story/{story_path:path}/audit", response_class=HTMLResponse)
async def audit_review(request: Request, story_path: str) -> Response:
    form = await _form(request)
    return await run_in_threadpool(_audit_review, request, story_path, form)


def _audit_review(request: Request, story_path: str, form: dict[str, list[str]]) -> Response:
    found = _story(request, story_path)
    if found is None or isinstance(found, Path):
        return _not_found(request)
    story = found
    raw_part = _one(form, "part").strip()
    # ASCII digits only, bounded as the GET's `part` query is: `str.isdigit`
    # is true for '²', which `int` refuses (an unhandled 500), and for '१',
    # which `int` reads as 1.
    part = int(raw_part) if _PART_RE.fullmatch(raw_part) else None
    if part is not None and not 1 <= part <= 99:
        part = None
    scope = "chosen" if _one(form, "scope") == "chosen" else "all"
    chosen = [c.strip() for c in form.get("chapters") or [] if c.strip()]
    posted_backend = _one(form, forms.BACKEND).strip()

    def again(*problems: str, status: int = 422) -> HTMLResponse:
        return _audit_page(
            request,
            story,
            part=part,
            chosen=chosen,
            scope=scope,
            provider=posted_backend,
            problems=problems,
            status=status,
        )

    if raw_part and part is None:
        return again(f"The part must be a number from 1 to 99, not {raw_part[:20]!r}.")
    bundle, number = _part_of(story, part)
    if bundle is None:
        return again(
            "This story has no written bundle that reads, so there is nothing to audit."
        )
    if story.kind == MULTIPART and number != part:
        return again(f"Part {raw_part or '?'} is not a written part of this story.")
    job = _active(request, story)
    if job is not None:
        return again(
            f"Run {job.run_id} ({job.command}) is {job.status} on this story: nothing is "
            "started here until it ends.",
            status=409,
        )
    options: dict = {"bundle": str(bundle.path)}
    if scope == "chosen":
        unknown = [c for c in chosen if c not in bundle.chapter_ids]
        if not chosen:
            return again("Tick the chapters to audit, or choose every chapter.")
        if unknown:
            return again(f"Not chapters of this bundle: {', '.join(unknown)}.")
        options["chapters"] = ",".join(c for c in bundle.chapter_ids if c in chosen)
    provider, problem = _chosen_backend(request, "audit", story, form)
    if problem:
        return again(problem)
    if provider:
        options[forms.BACKEND] = provider
    place = Place(story=story, bundle=bundle, part=number)
    from mnp_web.routes.new import open_review

    try:
        review = open_review(
            request,
            "audit",
            options,
            back=(_story_link(place, section="continuity"), "Back to the story"),
        )
    except (RequestError, StoryCLIError) as exc:
        return again(*_refusal(request, exc), status=409 if _status(exc) == 409 else 422)
    return RedirectResponse(f"/review/{review.token}", status_code=303)


# -- the review --------------------------------------------------------------------------


def _rel(root: Path, value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return Path(value).resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return None


def _shown(root: Path, value: object) -> object:
    rel = _rel(root, value)
    if rel is None:
        return value
    return rel + "/" if isinstance(value, str) and value.endswith(("/", "\\")) else rel


def review_context(request: Request, review: Review, *, problems: list[str]) -> dict:
    """What the review of a regeneration or an audit shows: its pre-flight,
    with every path under the stories root shown relative to it."""
    from mnp_web.routes.new import _sent

    settings = request.app.state.settings
    root = settings.stories_root
    pre = review.preflight or {}
    gates = pre.get("gates") if isinstance(pre.get("gates"), dict) else None
    return {
        "nav_here": "library",
        "review": review,
        "pre": pre,
        "estimate": pre.get("estimate") or {},
        "settings": settings,
        "problems": problems,
        "bundle_rel": _rel(root, pre.get("bundle")),
        "story_rel": _rel(root, pre.get("story")),
        "chapter": pre.get("chapter") if isinstance(pre.get("chapter"), dict) else {},
        "writes": [_shown(root, w) for w in pre.get("writes") or []],
        "keeps": [_shown(root, w) for w in pre.get("keeps") or []],
        "replaces": [_shown(root, w) for w in pre.get("replaces") or []],
        "replaces_edits": [str(c) for c in pre.get("replaces_edits") or []],
        "later_parts": [p for p in pre.get("later_parts") or [] if isinstance(p, int)],
        "gates": gates,
        "failing": [g for g in (gates or {}).get("gates") or [] if not g.get("passed")],
        "confirmation": pre.get("confirmation")
        if isinstance(pre.get("confirmation"), dict)
        else None,
        "gives_yes": cli_asks(review.preflight),
        # The one account the run bills, as its pre-flight names it.
        "backend": backend_of(request.app.state, (pre.get("estimate") or {}).get("backend")),
        "sent": _sent(request, review),
        "back": review.back or (request.app.state.library_url, "Back to the Library"),
    }


__all__ = [
    "audit_offered",
    "backend_param",
    "notes_bound",
    "regen_blocked",
    "regen_offered",
    "review_context",
    "router",
    "story_backend",
]
