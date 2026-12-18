"""Runs: start, list, follow, stop, resume. PRD 12.4.

JSON and Server-Sent Events only, all under `/api`, so the screens own `/runs`
and `/runs/{id}`; the Run screen follows a run through `/api/runs/{id}/events`.
`POST /api/runs` returns as soon as the job is recorded — the run is a process and a
directory, and no request spans it. Everything returned is redacted, because
everything here was written or chosen by a child process or an operator, and
PRD 12.6 says secrets are never rendered.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import anyio
from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sse_starlette import EventSourceResponse

from mnp_web import jobs
from mnp_web.commands import RequestError
from mnp_web.events import stream_events
from mnp_web.jobs import Job
from mnp_web.launch import (
    HISTORY_LIMIT,
    resume_offer,
    resume_run,
    safe_schema,
    start_run,
    superseded_by,
    views_of,
)
from mnp_web.runs import Supervisor, Unstoppable, shown_invocation

router = APIRouter(prefix="/api")


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: str
    #: Keyed by the parameter names `mnp-story schema --json` publishes.
    options: dict[str, Any] = Field(default_factory=dict)
    #: The web's confirmation step (PRD 12.6). The only thing that becomes
    #: `--yes`.
    confirm: bool = False
    #: The price the confirmation agreed to: the 428's `confirmation_usd`,
    #: echoed. "Confirmation carries the number" (PRD 12.6); a run that now
    #: costs more is asked again.
    confirm_usd: float | None = None
    #: What the run does to its folder, as the confirmation saw it: the
    #: 428's `effects_digest`, echoed. Required when the run deletes files
    #: or replaces a checkpoint; a folder that has changed since is asked
    #: again (`launch.effects`).
    confirm_effects: str | None = None


class ResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Changes for the continuation, e.g. a higher `max_cost`.
    options: dict[str, Any] = Field(default_factory=dict)
    confirm: bool = False
    confirm_usd: float | None = None
    confirm_effects: str | None = None
    #: Start a run that left no checkpoint over from the beginning, at the
    #: full price (`resume_offer` `again`). Without it that is refused, 409
    #: `NothingToResume`: it is a new story, not a resume.
    again: bool = False


def supervisor_of(request: Request) -> Supervisor:
    supervisor: Supervisor = request.app.state.supervisor
    if not supervisor.started:
        raise RequestError("NotReady", "the run supervisor is not running", status=503)
    return supervisor


def job_json(
    request: Request,
    job: Job,
    *,
    schema: dict | None = None,
    detail: bool = False,
    newest_first: Sequence[Job] | None = None,
):
    """A job as the API answers it. `newest_first` is the index's run list
    (`JobIndex.list`), read here when not given: what a run is offered
    depends on the runs after it."""
    redactor = request.app.state.redactor
    if newest_first is None:
        newest_first = request.app.state.supervisor.index.list(limit=HISTORY_LIMIT)
    out = job.as_dict()
    state = request.app.state
    offer = resume_offer(
        job,
        schema,
        newest_first=newest_first,
        view_of=views_of(state.story_cli, state.settings),
    )
    # Given only where it is why nothing is offered.
    later = (
        superseded_by(job, newest_first)
        if offer is None and resume_offer(job, schema) is not None
        else None
    )
    out["resumable"] = offer is not None
    #: `resume` (continues its checkpoint with --resume), `again` (it left
    #: nothing to continue: the same request from the beginning), or null.
    out["resume_offer"] = offer
    #: The later run on the same bundle that has taken the offer over.
    out["superseded_by"] = later.run_id if later is not None else None
    if detail:
        out["invocation"] = shown_invocation(job, redactor)
    return redactor.redact_obj(out)


def _get(supervisor: Supervisor, run_id: str) -> Job:
    job = supervisor.index.get(run_id)
    if job is None:
        raise RequestError("NotFound", f"no run {run_id!r}", status=404)
    return job


@router.post("/runs", status_code=202)
def start(body: RunRequest, request: Request) -> JSONResponse:
    state = request.app.state
    job = start_run(
        settings=state.settings,
        cli=state.story_cli,
        supervisor=supervisor_of(request),
        command=body.command,
        options=body.options,
        confirm=body.confirm,
        confirm_usd=body.confirm_usd,
        confirm_effects=body.confirm_effects,
    )
    return JSONResponse(job_json(request, job, detail=True), status_code=202)


@router.get("/runs")
def list_runs(
    request: Request,
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
) -> list[dict]:
    if status is not None and status not in jobs.STATUSES:
        raise RequestError(
            "InvalidRequest", f"status must be one of {', '.join(jobs.STATUSES)}"
        )
    supervisor = supervisor_of(request)
    schema = safe_schema(request.app.state.story_cli)
    newest_first = supervisor.index.list(limit=HISTORY_LIMIT)
    return [
        job_json(request, job, schema=schema, newest_first=newest_first)
        for job in supervisor.index.list(status=status, limit=limit)
    ]


@router.get("/runs/{run_id}")
def get_run(run_id: str, request: Request) -> dict:
    job = _get(supervisor_of(request), run_id)
    return job_json(request, job, schema=safe_schema(request.app.state.story_cli), detail=True)


@router.post("/runs/{run_id}/stop")
def stop(run_id: str, request: Request) -> dict:
    supervisor = supervisor_of(request)
    _get(supervisor, run_id)
    try:
        job = supervisor.stop(run_id)
    except Unstoppable as exc:
        raise RequestError("NotStoppable", str(exc), status=409, run_id=run_id) from exc
    assert job is not None
    return job_json(request, job, schema=safe_schema(request.app.state.story_cli))


@router.post("/runs/{run_id}/resume", status_code=202)
def resume(run_id: str, body: ResumeRequest, request: Request) -> JSONResponse:
    state = request.app.state
    supervisor = supervisor_of(request)
    job = resume_run(
        settings=state.settings,
        cli=state.story_cli,
        supervisor=supervisor,
        job=_get(supervisor, run_id),
        overrides=body.options,
        confirm=body.confirm,
        confirm_usd=body.confirm_usd,
        again=body.again,
        confirm_effects=body.confirm_effects,
    )
    return JSONResponse(job_json(request, job, detail=True), status_code=202)


@router.get("/runs/{run_id}/events")
async def events(
    run_id: str,
    request: Request,
    after: int = Query(default=0, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> EventSourceResponse:
    """The run's event file as SSE: backfilled, then live, then `end`.

    Event ids are line numbers. A browser reconnecting sends the last one it
    saw as `Last-Event-ID` and gets only what came after; `?after=N` does the
    same for a page that already rendered N lines.
    """
    supervisor = supervisor_of(request)
    job = await anyio.to_thread.run_sync(_get, supervisor, run_id)
    start_after = max(after, _event_id(last_event_id))
    state = request.app.state

    def job_state() -> tuple[bool, dict]:
        current = supervisor.index.get(run_id) or job
        return current.is_terminal, current.as_dict()

    return EventSourceResponse(
        stream_events(
            Path(job.events_path),
            after=start_after,
            job_state=job_state,
            redactor=state.redactor,
            poll_s=state.poll_s,
        ),
        ping=state.sse_ping_s,
    )


def _event_id(value: str | None) -> int:
    try:
        return max(int((value or "0").strip()), 0)
    except ValueError:
        return 0
