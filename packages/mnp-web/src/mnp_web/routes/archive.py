"""Archive, restore and delete stories. PRD 12.5 "Library", "Archive".

    POST /story/{path}/archive      move the story into the archive
    GET  /story/{path}/delete       what deleting it removes, and the confirmation
    POST /story/{path}/delete       delete it, once its folder name is typed
    GET  /archive                   every archived story
    POST /archive/restore           put one back where it was (`entry`)
    GET  /archive/delete?entry=     what deleting it removes, and the confirmation
    POST /archive/delete            delete it, once its name is typed (`entry`)

The work is `mnp_web.archive`'s. Its routes under `/story/` are included
before the Story screen's, whose `/story/{path}` takes any path. Archiving is
undone by Restore, so it asks nothing; a deletion cannot be undone, so it is
a page of its own that says what goes and asks for the folder's name typed.
"""

from __future__ import annotations

from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from mnp_web import archive
from mnp_web.launch import roots
from mnp_web.library import Library, looks_like_story

router = APIRouter()

FormText = Annotated[str, Form()]
#: How much of a name typed into a form is ever shown back.
MAX_ECHO = 200


def _not_found(request: Request) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request, "not_found.html", {}, status_code=404
    )


def _refused(request: Request, title: str, exc: archive.Refused, links) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request,
        "message.html",
        {"nav_here": "library", "title": title, "lines": [exc.message], "links": links},
        status_code=exc.status,
    )


def _back(path: str, **query: str) -> RedirectResponse:
    return RedirectResponse(f"{path}?{urlencode(query)}", status_code=303)


def _archive_catalogue(request: Request) -> Library:
    """A Library rooted at the archive, kept for its cache."""
    state = request.app.state
    root = archive.archive_root(state.library.root)
    found = getattr(state, "archive_library", None)
    if found is None or found.root != root.resolve():
        found = Library(root, redactor=state.redactor)
        state.archive_library = found
    return found


def _active(request: Request, folder) -> object | None:
    supervisor = request.app.state.supervisor
    return supervisor.conflict(folder) if supervisor.started else None


# -- from the Library ------------------------------------------------------------------


@router.post("/story/{story_path:path}/archive")
def archive_story(request: Request, story_path: str) -> Response:
    state = request.app.state
    try:
        archive.archive_story(roots(state.settings), state.supervisor, story_path)
    except archive.NotFound:
        return _not_found(request)
    except archive.Refused as exc:
        return _refused(
            request,
            "Not archived",
            exc,
            [(request.app.state.library_url, "Back to the library")],
        )
    return _back(request.app.state.library_url, archived=story_path)


def _confirm_page(
    request: Request,
    *,
    folder,
    story,
    name: str,
    action: str,
    archived_entry: str = "",
    error: str = "",
    status: int = 200,
) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request,
        "delete_story.html",
        {
            "nav_here": "archive" if archived_entry else "library",
            "story": story,
            "name": name,
            "action": action,
            "archived_entry": archived_entry,
            "contents": archive.contents(folder),
            "active": None if archived_entry else _active(request, folder),
            "linked": archive.links_inside(folder),
            "error": error,
            "settings": request.app.state.settings,
            "archive_dir": archive.ARCHIVE_DIR,
        },
        status_code=status,
    )


def _story_target(request: Request, story_path: str):
    """`(folder, story)`, or a response for the page to return."""
    state = request.app.state
    try:
        folder = archive.story_folder(roots(state.settings), story_path)
    except archive.NotFound:
        return _not_found(request)
    except archive.Refused as exc:
        return _refused(
            request,
            "Not deleted",
            exc,
            [(request.app.state.library_url, "Back to the library")],
        )
    return folder, state.library.story(folder)


@router.get("/story/{story_path:path}/delete", response_class=HTMLResponse)
def confirm_delete(request: Request, story_path: str) -> Response:
    found = _story_target(request, story_path)
    if isinstance(found, Response):
        return found
    folder, story = found
    return _confirm_page(
        request, folder=folder, story=story, name=folder.name, action=request.url.path
    )


@router.post("/story/{story_path:path}/delete")
def delete_story(request: Request, story_path: str, confirm_name: FormText = "") -> Response:
    found = _story_target(request, story_path)
    if isinstance(found, Response):
        return found
    folder, story = found
    if confirm_name.strip() != folder.name:
        return _confirm_page(
            request,
            folder=folder,
            story=story,
            name=folder.name,
            action=request.url.path,
            error=_mistyped(confirm_name, folder.name),
            status=400,
        )
    try:
        archive.delete_story(
            roots(request.app.state.settings), request.app.state.supervisor, story_path
        )
    except archive.NotFound:
        return _not_found(request)
    except archive.Refused as exc:
        return _refused(
            request,
            "Not deleted",
            exc,
            [(request.app.state.library_url, "Back to the library")],
        )
    return _back(request.app.state.library_url, deleted=story_path)


def _mistyped(typed: str, wanted: str) -> str:
    if not typed.strip():
        return f"Type the folder name, {wanted}, to delete it. Nothing was deleted."
    return (
        f"“{typed.strip()[:MAX_ECHO]}” is not the folder name, {wanted}. Nothing was deleted."
    )


# -- the archive -----------------------------------------------------------------------


@router.get("/archive", response_class=HTMLResponse)
def archive_screen(
    request: Request,
    deleted: str | None = Query(default=None, max_length=1000),
) -> HTMLResponse:
    state = request.app.state
    root = state.library.root
    return state.templates.TemplateResponse(
        request,
        "archive.html",
        {
            "nav_here": "archive",
            "settings": state.settings,
            "entries": archive.archived(root, _archive_catalogue(request)),
            "trash": archive.leftover_trash(root),
            "archive_dir": archive.ARCHIVE_DIR,
            "deleted": (deleted or "")[:MAX_ECHO],
        },
    )


@router.post("/archive/restore")
def restore(request: Request, entry: FormText = "") -> Response:
    state = request.app.state
    try:
        origin = archive.restore(roots(state.settings), state.supervisor, entry)
    except archive.NotFound:
        return _not_found(request)
    except archive.Refused as exc:
        return _refused(request, "Not restored", exc, [("/archive", "Back to the archive")])
    return _back(request.app.state.library_url, restored=origin)


def _entry_target(request: Request, entry: str):
    root = request.app.state.library.root
    try:
        folder = archive.entry_folder(root, entry)
    except archive.NotFound:
        return _not_found(request)
    story = _archive_catalogue(request).story(folder) if looks_like_story(folder) else None
    return folder, story


@router.get("/archive/delete", response_class=HTMLResponse)
def confirm_delete_archived(
    request: Request, entry: str = Query(default="", max_length=1000)
) -> Response:
    found = _entry_target(request, entry)
    if isinstance(found, Response):
        return found
    folder, story = found
    return _confirm_page(
        request,
        folder=folder,
        story=story,
        name=folder.name,
        action="/archive/delete",
        archived_entry=folder.name,
    )


@router.post("/archive/delete")
def delete_archived(
    request: Request, entry: FormText = "", confirm_name: FormText = ""
) -> Response:
    found = _entry_target(request, entry)
    if isinstance(found, Response):
        return found
    folder, story = found
    if confirm_name.strip() != folder.name:
        return _confirm_page(
            request,
            folder=folder,
            story=story,
            name=folder.name,
            action="/archive/delete",
            archived_entry=folder.name,
            error=_mistyped(confirm_name, folder.name),
            status=400,
        )
    try:
        archive.delete_archived(request.app.state.library.root, folder.name)
    except archive.NotFound:
        return _not_found(request)
    except archive.Refused as exc:
        return _refused(request, "Not deleted", exc, [("/archive", "Back to the archive")])
    return _back("/archive", deleted=folder.name)


__all__ = ["router"]
