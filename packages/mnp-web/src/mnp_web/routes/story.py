"""The Story screen. PRD 12.5 "Story", and the decision point of PRD 4.2.

One story — and, for a story told in parts, one part of it at a time — as
something written for a person: the gate report in sentences, the transcript
in a readable column, the blueprint, the cast, the arc outline, the
originality report and the audit's continuity notes.

Read-only. Everything comes from the bundle files, except the blueprint,
cast, outline and threads, which the story side describes through its own
versioned view (`mnp-story show --json`) — the web module cannot import the
story side's models, and reading their files as if it could would be a copy
of them that drifts. Those answers are cached against the files' mtimes, so a
page does not start a process per section per visit. Nothing here writes, and
in particular nothing runs `validate`, which re-stamps.

HTMX swaps the part and section tabs in place; every tab is also an ordinary
link, so the screen works without JavaScript.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from mnp_web import checkpoints, outcomes, reports, views
from mnp_web.commands import RequestError, build_free
from mnp_web.launch import HISTORY_LIMIT, roots
from mnp_web.library import (
    BIBLE,
    MULTIPART,
    OUTLINE,
    BundleInfo,
    Library,
    StoryInfo,
    inside,
    looks_like_story,
    resolve_story_path,
    stale_reason,
    tidy,
)
from mnp_web.routes.library import running_on
from mnp_web.storycli import StoryCLI, StoryCLIError

router = APIRouter()

#: The sections, in reading order. The gate report first: it is the verdict's
#: reasons, and the reason to read anything else.
SECTIONS: dict[str, str] = {
    "report": "Gate report",
    "transcript": "Transcript",
    "blueprint": "Blueprint",
    "cast": "Cast",
    "outline": "Outline",
    "originality": "Originality",
    "continuity": "Continuity",
}


#: Larger than any bundle's text (PRD 13.1: under 2 MB); a file this big is
#: not a transcript this page should set in a column.
MAX_TEXT_BYTES = 8 * 1024 * 1024

_PART_DIR = re.compile(r"^part_(\d+)$")


@dataclass
class Section:
    key: str
    label: str
    available: bool
    why_not: str = ""


def _not_found(request: Request) -> HTMLResponse:
    """The same answer for every path that is not a story under the root, so
    a probe learns nothing about what exists where."""
    return request.app.state.templates.TemplateResponse(
        request, "not_found.html", {}, status_code=404
    )


@router.get("/story/{story_path:path}", response_class=HTMLResponse)
def story(
    request: Request,
    story_path: str,
    part: int | None = Query(default=None, ge=1, le=99),
    section: str | None = Query(default=None),
) -> Response:
    state = request.app.state
    where = roots(state.settings)
    path = resolve_story_path(where, story_path)
    if path is None or not looks_like_story(path):
        return _not_found(request)

    # A part is shown inside its story, where the other parts are one tab away.
    match = _PART_DIR.match(path.name)
    if match and path.parent != where.stories_root.resolve() and _is_multipart(path.parent):
        rel = path.parent.relative_to(where.stories_root.resolve()).as_posix()
        return RedirectResponse(
            views.story_url(rel, part=int(match.group(1)), section=section), status_code=303
        )

    library: Library = state.library
    # What its checkpoint holds, and what continuing it buys, is mnp-story's
    # reading of it (`checkpoints.label`), never the files' times.
    info = checkpoints.label(state, library.story(path))
    context = _context(request, info, part=part, section=section)
    partial = (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-Target") == "story-body"
        and request.headers.get("HX-History-Restore-Request") != "true"
    )
    response = state.templates.TemplateResponse(
        request, "_story_body.html" if partial else "story.html", context
    )
    # One URL, two renderings: tell every cache between here and the browser.
    response.headers["Vary"] = "HX-Request, HX-Target"
    return response


def _is_multipart(path: Path) -> bool:
    return (path / "story.json").is_file() or any(
        _PART_DIR.match(p.name) for p in path.iterdir() if p.is_dir()
    )


# -- context -----------------------------------------------------------------------


def _context(request: Request, info: StoryInfo, *, part: int | None, section: str | None):
    selected_part = None
    bundle: BundleInfo | None = None
    if info.kind == MULTIPART:
        numbers = [p.number for p in info.parts]
        written = [p.number for p in info.parts if p.bundle is not None]
        chosen = part if part in numbers else (written[0] if written else None)
        selected_part = info.part(chosen)
        bundle = selected_part.bundle if selected_part else None
    elif info.bundles:
        bundle = info.bundles[0]

    state = request.app.state
    root = state.library.root
    sections = _sections(root, info, bundle)
    available = [s.key for s in sections if s.available]
    key = section if section in SECTIONS else None
    if key is None or key not in available:
        key = available[0] if available else None

    supervisor = state.supervisor
    active = supervisor.conflict(info.path) if supervisor.started else None
    # What the run going here has reported, and whether it is writing the
    # prose of the outline in this folder: what the page is titled by.
    running = running_on(request, info, active) if active is not None else None

    return {
        "nav_here": "story",
        "story": info,
        "part": selected_part,
        "bundle": bundle,
        "sections": sections,
        "section": key,
        "requested_section": section,
        "body": _section_body(request, info, bundle, key) if key else {},
        "active_job": active,
        "running": running,
        "shown_title": running.prose_of if running and running.prose_of else info.title,
        "reports": reports,
        # For the header's originality fact, which the Originality tab and
        # the header must state alike.
        "originality": (
            _read_originality(root, info, bundle)
            if bundle is not None and bundle.manifest is not None
            else None
        ),
    }


def _sections(root: Path, info: StoryInfo, bundle: BundleInfo | None) -> list[Section]:
    sidecars = info.sidecar_dir
    has_bundle = bundle is not None and bundle.manifest is not None
    no_prose = (
        "This part is planned but not written yet."
        if info.kind == MULTIPART
        else "No prose has been written for this story yet."
    )
    here = bundle.path if bundle is not None else sidecars

    def section(key: str, where: Path | None, name: str, absent: str) -> Section:
        """Offered when the file is there and inside the root. A link out of
        it is never read — here, or by `mnp-story show` on this page's behalf."""
        target = where / name if where is not None else None
        if target is None or not target.is_file():
            return Section(key, SECTIONS[key], False, absent)
        if not inside(root, target):
            return Section(
                key, SECTIONS[key], False, f"{name} is a link out of the stories root."
            )
        return Section(key, SECTIONS[key], True)

    originality = "originality_report.json"
    return [
        Section("report", SECTIONS["report"], has_bundle, "" if has_bundle else no_prose),
        section(
            "transcript",
            bundle.path if bundle is not None else None,
            "transcript.txt",
            no_prose if bundle is None else "This bundle has no transcript.txt.",
        ),
        section("blueprint", sidecars, BIBLE, "No story_bible.json has been written."),
        section("cast", sidecars, BIBLE, "No story_bible.json yet."),
        section("outline", sidecars, OUTLINE, "No outline.json yet."),
        section(
            "originality",
            here if (here / originality).is_file() else sidecars,
            originality,
            "No originality_report.json has been written.",
        ),
        Section(
            "continuity",
            SECTIONS["continuity"],
            has_bundle,
            "" if has_bundle else no_prose,
        ),
    ]


def _section_body(
    request: Request, info: StoryInfo, bundle: BundleInfo | None, key: str
) -> dict[str, Any]:
    root = request.app.state.library.root
    if key == "report":
        return _report(root, info, bundle)
    if key == "transcript":
        return _transcript(root, bundle)
    if key == "continuity":
        quality, problem = (
            _json(root, bundle.path / "quality_report.json") if bundle else (None, None)
        )
        chapters = bundle.chapter_ids if bundle else []
        audited, not_audited = reports.audit_coverage(quality, chapters)
        return {
            "notes": reports.continuity(quality, chapters),
            # None when the report predates the list: left out, never "none".
            "minor": reports.minor_contradictions(quality, chapters),
            # Where a minor finding on another part's chapter can be read.
            "chapter_parts": {c: p.number for p in info.parts for c in p.chapters},
            "problem": problem,
            "has_report": quality is not None,
            "audited": audited,
            "not_audited": not_audited,
            "latest_audit": _latest_audit(request, bundle),
        }
    if key == "originality":
        return _originality(root, info, bundle)
    if key == "cast":
        return _cast(request, info)
    views_wanted = {"blueprint": ["bible"], "outline": ["outline", "threads"]}
    wanted = views_wanted.get(key, [])
    answers = _show_many(request, info.sidecar_dir, wanted)
    body: dict[str, Any] = {name: value for name, (value, _) in answers.items()}
    body["problems"] = [problem for _, problem in answers.values() if problem]
    if key == "outline":
        body["arc_parts"] = (
            {arc: p.number for p in info.parts for arc in p.arcs}
            if info.kind == MULTIPART
            else {}
        )
        outline = body.get("outline") if isinstance(body.get("outline"), dict) else {}
        arcs = [a for a in outline.get("arcs") or [] if isinstance(a, dict)]
        body["arcs"] = arcs
        body["total_chapters"] = sum(
            a["chapter_count"] for a in arcs if isinstance(a.get("chapter_count"), int)
        )
        body["arc_chapters"] = _arc_chapters(info)
    return body


def _arc_chapters(info: StoryInfo) -> dict[str, list[tuple[str, str, int | None]]]:
    """arc id -> `(chapter id, title, part number)` of every chapter written,
    as the bundles' scripts carry them: what the Outline tab links to, and
    offers to regenerate."""
    out: dict[str, list[tuple[str, str, int | None]]] = {}
    for bundle in info.bundles:
        if bundle.script is None:
            continue
        number = (
            bundle.manifest.part.number
            if info.kind == MULTIPART and bundle.manifest is not None
            else None
        )
        for chapter in bundle.script.chapters:
            out.setdefault(chapter.arc_id or "", []).append(
                (chapter.chapter_id, chapter.title, number)
            )
    return out


def _latest_audit(request: Request, bundle: BundleInfo | None):
    """The newest audit of `bundle` this server ran that reported an outcome
    (`outcomes.latest_audit`): its verdict and report, as the audit wrote
    them. None without a bundle, or before the supervisor is up — a page view
    must not be what creates the job index."""
    state = request.app.state
    supervisor = state.supervisor
    if bundle is None or not supervisor.started:
        return None
    return outcomes.latest_audit(
        supervisor.index.list(limit=HISTORY_LIMIT), bundle.path, state.redactor
    )


def _cast_source(info: StoryInfo) -> Path:
    """Where the Cast tab's `show --what cast` is asked: the bundle whose
    record (`continuity.json`) holds every look so far. For a story in
    parts, the last part written with a blueprint beside it — each part
    holds the whole story's blueprint, and a part's record every look begun
    up to its last chapter (PRD 8.3), so the first part's would stop at its
    own. A part's `script.json` carries at most four looks per character, so
    the view reads the record for the looks and every part's script for
    which part draws each."""
    if info.kind == MULTIPART:
        for part in reversed(info.parts):
            found = part.bundle
            if (
                found is not None
                and found.manifest is not None
                and not part.linked_out
                and (found.path / BIBLE).is_file()
            ):
                return found.path
    return info.sidecar_dir


def _cast(request: Request, info: StoryInfo) -> dict[str, Any]:
    """The Cast tab: every character with every recorded look and the parts
    that draw each, as `show --what cast --json` reports them — cached until
    the blueprint, the record those looks are read from, or any part's
    script changes — and the demotions and promotions gate 10 made, from the
    run's own report beside them."""
    root = request.app.state.library.root
    folder = _cast_source(info)
    scripts = [folder / "script.json"]
    if info.kind == MULTIPART:
        scripts += [
            part.bundle.path / "script.json"
            for part in info.parts
            if part.bundle is not None and not part.linked_out
        ]
    value, problem = _show(
        request,
        folder,
        "cast",
        watch=[
            folder / BIBLE,
            folder / OUTLINE,
            folder / "continuity.json",
            *dict.fromkeys(scripts),
        ],
    )
    quality, q_problem = _json(root, folder / "quality_report.json")
    return {
        "cast": value,
        "problems": [p for p in (problem, q_problem) if p],
        "demotions": {d.character_id: d for d in reports.demotions(quality) or []},
        "promotions": {p.character_id: p for p in reports.promotions(quality) or []},
        "chapter_parts": (
            {c: p.number for p in info.parts for c in p.chapters}
            if info.kind == MULTIPART
            else {}
        ),
    }


@dataclass
class Originality:
    report: dict | None
    problem: str | None
    audit: dict | None
    #: What `bundle.json.gates.originality` says.
    recorded: str | None
    #: The report is here and says no audit ran.
    unaudited: bool
    #: The overlap to show: the audit's, else the manifest's — never the
    #: manifest's when the report says no audit ran.
    shown: str | None


def _read_originality(root: Path, info: StoryInfo, bundle: BundleInfo | None) -> Originality:
    name = "originality_report.json"
    where = bundle.path if bundle and (bundle.path / name).is_file() else info.sidecar_dir
    report, problem = _json(root, where / name)
    audit = (report or {}).get("audit")
    audit = audit if isinstance(audit, dict) else None
    recorded = (
        bundle.manifest.gates.originality
        if bundle is not None and bundle.manifest is not None
        else None
    )
    # With no audit, the manifest still carries a value — the writer's
    # default, `tropes_only` — which is not a finding. Shown as one, a check
    # that never ran reads as a clean result.
    unaudited = report is not None and audit is None
    shown = None if unaudited else (audit or {}).get("overlap_type") or recorded
    return Originality(report, problem, audit, recorded, unaudited, shown)


def _originality(root: Path, info: StoryInfo, bundle: BundleInfo | None) -> dict[str, Any]:
    found = _read_originality(root, info, bundle)
    # The premise and name checks record "pass" with nothing to match when no
    # protected names were loaded; the run's own name gate says how many were.
    quality, _ = _json(root, bundle.path / "quality_report.json") if bundle else (None, None)
    return {
        "report": found.report or {},
        "audit": found.audit,
        "unaudited": found.unaudited,
        "overlap": reports.overlap(found.shown),
        "recorded": found.recorded,
        "names_checked": reports.names_checked(quality),
        "problem": found.problem,
    }


def _report(root: Path, info: StoryInfo, bundle: BundleInfo | None) -> dict[str, Any]:
    if bundle is None or bundle.manifest is None:
        return {"report": None, "problems": []}
    quality, q_problem = _json(root, bundle.path / "quality_report.json")
    validation, v_problem = _json(root, bundle.path / "validation_report.json")
    manifest = bundle.manifest
    report = reports.gate_report(
        verdict=manifest.gates.quality,
        validated_at=manifest.validated_at,
        generated_at=manifest.generated_at,
        quality=quality,
        validation=validation,
        chapters=bundle.chapter_ids,
        # A script edited since its stamp: the verdict is on the script as it
        # was, and the report must not say it can be produced (Produce lists
        # it as not ready, by the same rule) — and says why as every screen
        # does (`stale_reason`).
        stale=bool(bundle.stale),
        stale_why=_stale_kind(bundle),
        names=character_names(bundle),
        # Repetition is judged per part: a part's report says "this part".
        part=manifest.part.of > 1,
    )
    return {
        "report": report,
        "problems": [p for p in (q_problem, v_problem) if p],
        "chapter_titles": dict(bundle.chapters),
        # Where a contradiction on another part's chapter can be read.
        "chapter_parts": {c: p.number for p in info.parts for c in p.chapters},
    }


def _stale_kind(bundle: BundleInfo) -> str | None:
    why = stale_reason(bundle)
    return why.kind if why is not None else None


def character_names(bundle: BundleInfo | None) -> dict[str, str]:
    """Character id -> name, as the bundle's script lists them."""
    if bundle is None or bundle.script is None:
        return {}
    return {c.character_id: c.name for c in bundle.script.characters}


def _transcript(root: Path, bundle: BundleInfo | None) -> dict[str, Any]:
    if bundle is None:
        return {"transcript": None, "problem": None}
    target = bundle.path / "transcript.txt"
    if not inside(root, target):
        return {
            "transcript": None,
            "problem": "transcript.txt is a link out of the stories root, so it is not shown.",
        }
    try:
        if target.stat().st_size > MAX_TEXT_BYTES:
            return {"transcript": None, "problem": "transcript.txt is too large to show here."}
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {
            "transcript": None,
            "problem": f"transcript.txt could not be read: {exc.strerror}",
        }
    return {"transcript": views.parse_transcript(text), "problem": None}


# -- reading -------------------------------------------------------------------------


def _json(root: Path, path: Path) -> tuple[dict | None, str | None]:
    """A report file as a dict; `(None, None)` when absent, a problem when broken
    or when it is a link out of the stories root, which is never opened."""
    if not path.is_file():
        return None, None
    if not inside(root, path):
        return None, f"{path.name} is a link out of the stories root, so it is not read."
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        # Cut to length unredacted, which is safe only because json's own
        # messages give a position and never quote the text (web-3).
        return None, f"{path.name} could not be read: {' '.join(str(exc).split())[:200]}"
    if not isinstance(data, dict):
        return None, f"{path.name} is not a JSON object"
    return data, None


def _show_many(
    request: Request, bundle_dir: Path, wanted: list[str]
) -> dict[str, tuple[Any, str | None]]:
    """Several `show` views at once: each is its own short process."""
    if not wanted:
        return {}
    if len(wanted) == 1:
        return {wanted[0]: _show(request, bundle_dir, wanted[0])}
    with ThreadPoolExecutor(max_workers=len(wanted)) as pool:
        futures = {w: pool.submit(_show, request, bundle_dir, w) for w in wanted}
        return {w: f.result() for w, f in futures.items()}


def _show(
    request: Request, bundle_dir: Path, what: str, *, watch: list[Path] | None = None
) -> tuple[Any, str | None]:
    """`mnp-story show <bundle> --what <what> --json`, the versioned view.

    Built through the same schema check as every other command this module
    runs, and cached until `story_bible.json` or `outline.json` changes — or
    whatever `watch` names instead: the cast's looks are read from
    `script.json`, which an edit changes.
    """
    state = request.app.state
    cli: StoryCLI = state.story_cli
    try:
        built = build_free(
            cli.schema(),
            "show",
            {"bundle": str(bundle_dir), "what": what},
            roots=roots(state.settings),
            managed={"as_json": True},
        )
        payload = cli.cached(
            built.args, watch=watch or [bundle_dir / BIBLE, bundle_dir / OUTLINE]
        )
    except StoryCLIError as exc:
        if exc.error == "ProgramMissing":
            return None, (
                "This view is read through mnp-story, which is not installed beside "
                "this server. The gate report and the transcript do not need it."
            )
        detail = tidy(state.redactor.redact(exc.detail), state.settings.stories_root)
        return None, f"mnp-story could not show the {what}: {detail}"
    except RequestError as exc:
        # Not `exc.detail`: a path refusal names where the path resolves,
        # which is the one thing a refused path should not tell the page.
        return None, f"mnp-story could not show the {what}: this server refused ({exc.error})."
    if what not in payload:
        return None, f"mnp-story's answer has no {what!r} view; it may be newer than mnp-web."
    return payload[what], None
