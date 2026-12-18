"""Config presets: list, create, edit, delete. PRD 3.2, 12.5.

    GET  /presets                  every preset, with its settings
    GET  /presets/new              an empty editor
    POST /presets                  create: checked by the CLI, then saved
    GET  /presets/{name}           the editor, filled in
    POST /presets/{name}           save changes: checked, then saved
    POST /presets/{name}/delete    delete, after its confirmation

What a preset may hold is `schema --json`'s `config.keys` (`presets.editor`),
and whether it is valid is the CLI's answer: `generate --dry-run --json
--config <file>` loads it exactly as a run would (`presets.save_preset`).
"""

from __future__ import annotations

import secrets
from pathlib import Path

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from mnp_web import forms, presets
from mnp_web.commands import RequestError, build_free
from mnp_web.launch import RUN_RESERVED, roots, safe_schema
from mnp_web.routes.new import form_data
from mnp_web.storycli import StoryCLIError

router = APIRouter()


def _dir(request: Request) -> Path:
    return forms.presets_dir(request.app.state.settings.workspace)


def _no_cli(request: Request) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request,
        "message.html",
        {
            "nav_here": "presets",
            "title": "mnp-story is not available",
            "lines": [
                "A preset is a file mnp-story reads, and what it may hold comes from "
                "`mnp-story schema --json` — which this server cannot run.",
            ],
        },
        status_code=503,
    )


@router.get("/presets", response_class=HTMLResponse)
def list_presets(request: Request, saved: str | None = Query(default=None)) -> Response:
    directory = _dir(request)
    rows = []
    for name in forms.list_presets(directory):
        try:
            document, problem = presets.read_preset(
                directory, name, redactor=request.app.state.redactor
            )
        except presets.PresetError as exc:
            document, problem = {}, exc.detail
        rows.append(
            {"name": name, "settings": presets.settings_of(document), "problem": problem}
        )
    return request.app.state.templates.TemplateResponse(
        request,
        "presets.html",
        {
            "nav_here": "presets",
            "rows": rows,
            "saved": saved if saved in {r["name"] for r in rows} else None,
            "directory": directory,
        },
    )


def _editor_page(
    request: Request,
    schema: dict,
    *,
    name: str | None,
    values: dict,
    problems: list[str] = (),
    status: int = 200,
    version: str = "",
) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request,
        "preset_edit.html",
        {
            "nav_here": "presets",
            "editor": presets.editor(schema),
            "name": name,
            "values": values,
            "problems": list(problems),
            "settings": request.app.state.settings,
            # The file as this editor opened it: a save is refused if it has
            # changed since, rather than losing the other change.
            "version": version,
        },
        status_code=status,
    )


@router.get("/presets/new", response_class=HTMLResponse)
def new_preset(request: Request) -> Response:
    schema = safe_schema(request.app.state.story_cli)
    if schema is None:
        return _no_cli(request)
    return _editor_page(request, schema, name=None, values={})


@router.get("/presets/{name}", response_class=HTMLResponse)
def edit_preset(request: Request, name: str) -> Response:
    schema = safe_schema(request.app.state.story_cli)
    if schema is None:
        return _no_cli(request)
    directory = _dir(request)
    path = forms.preset_path(directory, name)
    # The version first: a file changed between the two reads is then refused
    # on save rather than saved over with what was never shown.
    version = presets.version_of(path) if path else ""
    try:
        document, problem = presets.read_preset(
            directory, name, redactor=request.app.state.redactor
        )
    except presets.PresetError:
        return _missing(request, name)
    return _editor_page(
        request,
        schema,
        name=name,
        values=presets.values_of(document),
        problems=[problem] if problem else [],
        version=version,
    )


def _missing(request: Request, name: str) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request,
        "message.html",
        {
            "nav_here": "presets",
            "title": "No such preset",
            "lines": [f"There is no preset named {name!r}."],
            "links": [("/presets", "Every preset")],
        },
        status_code=404,
    )


@router.post("/presets", response_class=HTMLResponse)
async def create_preset(request: Request) -> Response:
    data = await form_data(request)
    return await run_in_threadpool(_save, request, data.get("name", ""), data, False)


@router.post("/presets/{name}", response_class=HTMLResponse)
async def update_preset(request: Request, name: str) -> Response:
    data = await form_data(request)
    return await run_in_threadpool(_save, request, name, data, True)


def _save(request: Request, name: str, data: dict, replace: bool) -> Response:
    state = request.app.state
    schema = safe_schema(state.story_cli)
    if schema is None:
        return _no_cli(request)
    where = roots(state.settings)
    posted = presets.read_preset_form(schema, data, where)
    shown_name = name if replace else data.get("name", "")
    # What the editor opened, for an edit. Absent only from a request no
    # editor page made; a create has nothing to compare.
    version = data.get("version") if replace else None
    if posted.problems:
        return _editor_page(
            request,
            schema,
            name=name if replace else None,
            values={**posted.values, "name": shown_name},
            problems=posted.problems,
            status=422,
            version=version or "",
        )

    #: The pending file the CLI was given, to name it as the preset if refused.
    checked: list[Path] = []

    def check(pending: Path) -> dict:
        """`generate --dry-run --json --config <pending>`: the file loaded as a
        run would load it. Without a protected-names file of its own, the check
        runs `--no-name-gate`, so it is about the file and not about whether
        this machine has a list — a run's own review checks that."""
        checked.append(pending)
        options: dict = {
            "premise": presets.CHECK_PREMISE,
            "output": f".mnp-preset-check-{secrets.token_hex(4)}",
            "config": str(pending),
        }
        if "protected_names_file" not in (posted.document.get("originality") or {}):
            options["no_name_gate"] = True
        built = build_free(
            schema,
            "generate",
            options,
            roots=where,
            reserved=RUN_RESERVED,
            managed={"dry_run": True, "as_json": True},
        )
        return state.story_cli.run(built.args).payload

    try:
        presets.save_preset(
            _dir(request),
            name,
            posted.document,
            check=check,
            replace=replace,
            version=version,
        )
    except presets.PresetError as exc:
        if exc.status == 404:
            return _missing(request, name)
        problems = exc.problems
    except StoryCLIError as exc:
        lines = [exc.detail or exc.error]
        if exc.detail and checked:
            # A preset the check was run on has a checked name.
            lines = presets.refusal_lines(exc.detail, checked[-1], presets.check_name(name))
        problems = [f"mnp-story refused this preset: {line}" for line in lines]
    except RequestError as exc:
        problems = exc.problems or [exc.detail]
    else:
        return RedirectResponse(f"/presets?saved={presets.check_name(name)}", status_code=303)
    return _editor_page(
        request,
        schema,
        name=name if replace else None,
        values={**posted.values, "name": shown_name},
        problems=problems,
        status=422,
        # Still the version this editor opened: a refused save is not a
        # licence to overwrite the change it was refused for.
        version=version or "",
    )


@router.post("/presets/{name}/delete")
def remove_preset(request: Request, name: str) -> Response:
    try:
        presets.delete_preset(_dir(request), name)
    except presets.PresetError:
        return _missing(request, name)
    return RedirectResponse("/presets", status_code=303)


__all__ = ["router"]
