"""The Run screen and the runs list. PRD 12.4, 12.5 "Run".

    GET  /runs              every job: status, command, story, started,
                            duration, verdict
    GET  /runs/{id}         one run: header, progress by pass, spend against
                            the ceiling, warnings and errors, the event log,
                            and at the end the verdict and the story
    GET  /runs/{id}/live    the changing part of that page, for the script
    POST /runs/{id}/stop    stop it (the whole process tree), then back
    POST /runs/{id}/resume  pre-flight the continuation and open its review

The page is rendered from the run's event file, so it is complete without
JavaScript (with a refresh link). With it, `static/run.js` follows
`/api/runs/{id}/events` from the last line the page rendered, appends each
event to the log and redraws the live panel; a dropped connection resumes
from `Last-Event-ID`, which the browser sends by itself.

A resume goes through the same review and confirmation as a new run: it is
a new paid run, and nothing here starts one without the price on the page.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from mnp_web import checkpoints, jobs, outcomes
from mnp_web.commands import RequestError
from mnp_web.jobs import Job
from mnp_web.launch import (
    HISTORY_LIMIT,
    resume_offer,
    resume_options,
    safe_schema,
    superseded_by,
    views_of,
)
from mnp_web.library import NEXT_PART, PROSE, looks_like_story
from mnp_web.programs import INSTALL_COMMANDS, PRODUCE_COMMANDS
from mnp_web.progress import mark_ended, read_run, stall
from mnp_web.routes.new import open_review
from mnp_web.runs import Unstoppable, shown_invocation
from mnp_web.storycli import StoryCLIError

router = APIRouter()


def _supervisor(request: Request):
    supervisor = request.app.state.supervisor
    return supervisor if supervisor.started else None


def _stamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def elapsed_s(job: Job, now: datetime | None = None) -> float | None:
    """How long the run has gone, or went: started to ended, or to now."""
    started = _stamp(job.started_at)
    if started is None:
        return None
    ended = _stamp(job.ended_at) or (now or datetime.now(UTC))
    return max(0.0, (ended - started).total_seconds())


def story_of(request: Request, job: Job) -> dict | None:
    """Where the run's bundle is, relative to the stories root, and whether
    the Story screen can show it yet."""
    if not job.bundle:
        return None
    root = request.app.state.settings.stories_root.resolve()
    try:
        path = Path(job.bundle).resolve()
        rel = path.relative_to(root).as_posix()
    except (ValueError, OSError):
        return {"rel": None, "path": job.bundle, "readable": False}
    return {"rel": rel, "path": job.bundle, "readable": looks_like_story(path)}


def _job_or_404(request: Request, run_id: str) -> Job | None:
    supervisor = _supervisor(request)
    if supervisor is None:
        return None
    return supervisor.index.get(run_id)


def _not_found(request: Request, what: str = "run") -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request,
        "message.html",
        {
            "nav_here": "runs",
            "title": f"No such {what}",
            "lines": ["This server has no record of it."],
            "links": [("/runs", "See every run")],
        },
        status_code=404,
    )


def run_context(request: Request, job: Job) -> dict:
    state = request.app.state
    invocation = shown_invocation(job, state.redactor) or {}
    requested = (invocation.get("request") or {}).get("options") or {}
    ceiling = requested.get("max_cost")
    view = read_run(
        Path(job.events_path),
        job.command,
        state.redactor,
        final=job.is_terminal,
        max_cost=float(ceiling) if isinstance(ceiling, (int, float)) and ceiling else None,
    )
    if job.is_terminal:
        mark_ended(view, succeeded=job.status == jobs.SUCCEEDED)
    schema = safe_schema(state.story_cli)
    newest_first = state.supervisor.index.list(limit=HISTORY_LIMIT)
    offer = resume_offer(
        job,
        schema,
        newest_first=newest_first,
        view_of=views_of(state.story_cli, state.settings),
    )
    story = story_of(request, job)
    produce_side = job.command in PRODUCE_COMMANDS
    return {
        "nav_here": "runs",
        # Whose command it is, as the heading and the Stop text say it.
        "program_name": "mnp-produce" if produce_side else "mnp-story",
        "heading": "mnp-produce run"
        if job.command == "produce"
        else f"{'mnp-produce' if produce_side else 'mnp-story'} {job.command}",
        # A one-time install from the Settings screen: it leads back there.
        "install": job.command in INSTALL_COMMANDS,
        # Printed through the templates' redactor, like everything else.
        "job": job,
        "view": view,
        "story": story,
        "elapsed": elapsed_s(job),
        # NFR18: a running run that has gone quiet for longer than a
        # heartbeat may take. Only while it runs.
        "stall": (
            stall(view, started=_stamp(job.started_at)) if job.status == jobs.RUNNING else ""
        ),
        # What its folder leaves to buy: the prose of the outline it wrote,
        # the next part of the story it bought a part at a time.
        "continuations": continuations(request, job, story, newest_first),
        "resumable": offer is not None,
        #: `resume` or `again` (`launch.resume_offer`).
        "offer": offer,
        # Said only where it is why nothing is offered.
        "superseded": (
            superseded_by(job, newest_first)
            if offer is None and resume_offer(job, schema) is not None
            else None
        ),
        # What a regeneration or an audit reported when it ended, as it said
        # it (`outcomes`): kept or discarded, and why; the audit's verdict,
        # counts and — from its report — every chapter's findings.
        "regen": outcomes.regen_result(job, state.redactor) if job.is_terminal else None,
        "audit": outcomes.audit_result(job, state.redactor) if job.is_terminal else None,
        # Where `--gate-failure fail` stopped a generate's prose, as its
        # run.finish says it (PRD 6.8); None when it stopped nothing.
        "gate_stop": outcomes.gate_stop(job.command, view.finish) if job.is_terminal else None,
        "command_line": invocation.get("command_line") or "",
        "premise": str(requested.get("premise") or ""),
        "requested": requested,
        "resumed_by": [j.run_id for j in newest_first if j.resumes_run_id == job.run_id],
        "produce_resume": produce_resume(request, job),
    }


def produce_resume(request: Request, job: Job) -> str | None:
    """The Produce screen's review of continuing a production that ended
    without finishing: its bundle and its own project, which it resumes."""
    if job.command != "produce" or not job.is_terminal or job.status == jobs.SUCCEEDED:
        return None
    argv = list(job.argv or [])
    project = argv[argv.index("-o") + 1] if "-o" in argv[:-1] else None
    if not job.bundle or not project:
        return None
    try:
        rel = Path(job.bundle).resolve().relative_to(request.app.state.library.root).as_posix()
    except ValueError:
        return None
    return "/produce/review?" + urlencode({"story": rel, "project": project})


def continuations(
    request: Request, job: Job, story: dict | None, newest_first: Sequence[Job]
) -> list[tuple[str, str]]:
    """`(href, label)` for what a finished run's folder can be continued with.

    A succeeded outline's prose, or the next part — and the rest — of a
    story a run finished with parts still planned. Each is the New story
    form for that folder (`routes.new`), filled in from this run's request,
    and reviewed and confirmed like any run. Nothing for a run another run
    has since run over: what is left is offered from that one's page.
    """
    if not job.is_terminal or not story or not story.get("rel") or not story.get("readable"):
        return []
    if job.command == "generate" and job.verdict is None:
        return []
    if job.command not in ("outline", "generate"):
        return []
    if superseded_by(job, newest_first) is not None:
        return []
    state = request.app.state
    info = checkpoints.label(state, state.library.story(state.library.root / story["rel"]))
    where = f"/new?from={quote(info.rel, safe='/')}"
    if job.command == "outline" and job.status != jobs.SUCCEEDED:
        # Stopped after its blueprint, which it wrote: continuing that
        # checkpoint buys the arc outline and the prose, keeping the
        # blueprint — the designed continuation, beside running it again.
        return [(where, "Buy the prose")] if info.continuation == PROSE else []
    if info.continuation == PROSE:
        links = [(where, "Buy the prose")]
        if info.parts_total > 1:
            links.append((f"{where}&part=1", "Buy only part 1"))
        return links
    if info.continuation == NEXT_PART and info.next_part:
        links = [(f"{where}&part={info.next_part}", f"Buy part {info.next_part}")]
        if info.next_part < info.parts_total:
            links.append((f"{where}&part=all", "Buy the rest"))
        return links
    return []


#: How many runs, newest first, the Runs screen lists. Past it the page says
#: the list is cut, rather than passing off the newest as all of them.
RUNS_LISTED = 500


@router.get("/runs", response_class=HTMLResponse)
def runs_list(request: Request, status: str | None = Query(default=None)) -> Response:
    state = request.app.state
    supervisor = _supervisor(request)
    rows = []
    cut = False
    if supervisor is not None:
        wanted = status if status in jobs.STATUSES else None
        # One more than is shown, to know whether the list was cut.
        found = supervisor.index.list(status=wanted, limit=RUNS_LISTED + 1)
        cut = len(found) > RUNS_LISTED
        for job in found[:RUNS_LISTED]:
            rows.append(
                {
                    "job": job,
                    "story": story_of(request, job),
                    "elapsed": elapsed_s(job),
                }
            )
    return state.templates.TemplateResponse(
        request,
        "runs.html",
        {
            "nav_here": "runs",
            "rows": rows,
            "listed": RUNS_LISTED,
            "cut": cut,
            "ready": supervisor is not None,
            "statuses": jobs.STATUSES,
            "status": status,
        },
    )


@router.get("/runs/{run_id}", response_class=HTMLResponse)
def run_page(request: Request, run_id: str) -> Response:
    job = _job_or_404(request, run_id)
    if job is None:
        return _not_found(request)
    return request.app.state.templates.TemplateResponse(
        request, "run.html", run_context(request, job)
    )


@router.get("/runs/{run_id}/live", response_class=HTMLResponse)
def run_live(request: Request, run_id: str) -> Response:
    job = _job_or_404(request, run_id)
    if job is None:
        return _not_found(request)
    response = request.app.state.templates.TemplateResponse(
        request, "_run_live.html", run_context(request, job)
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/runs/{run_id}/stop")
def stop_run(request: Request, run_id: str) -> Response:
    """The Stop button, after its confirmation. The checkpoint is what makes
    this safe (PRD 12.5): a resume continues after the last finished chapter."""
    job = _job_or_404(request, run_id)
    if job is None:
        return _not_found(request)
    try:
        request.app.state.supervisor.stop(run_id)
    except Unstoppable as exc:
        context = run_context(request, job)
        context["problems"] = ["Nothing was stopped.", str(exc)]
        return request.app.state.templates.TemplateResponse(
            request, "run.html", context, status_code=409
        )
    return RedirectResponse(f"/runs/{run_id}", status_code=303)


@router.post("/runs/{run_id}/resume")
def resume(request: Request, run_id: str) -> Response:
    """Pre-flight the continuation (`--resume`) and open its review. Starts nothing."""
    state = request.app.state
    job = _job_or_404(request, run_id)
    if job is None:
        return _not_found(request)
    if job.command in PRODUCE_COMMANDS:
        # A production is reviewed and started from the Produce screen, an
        # install from Settings; this route continues mnp-story's runs and
        # must never read one of mnp-produce's as such.
        context = run_context(request, job)
        context["problems"] = [
            "A production is reviewed and started again from the Produce screen, where "
            "it continues its project and redoes nothing finished."
            if job.command == "produce"
            else "An install is started again from the Settings screen, and picks up "
            "where it stopped."
        ]
        return state.templates.TemplateResponse(request, "run.html", context, status_code=409)
    try:
        options = resume_options(state.story_cli, job, {}, supervisor=state.supervisor)
        if options.get("resume") and job.started:
            notice = (
                f"This continues run {job.run_id} ({job.status}) from its checkpoint, "
                "with --resume. It is a new paid run, and needs its own confirmation."
            )
        elif job.started and job.command == "outline":
            notice = (
                f"This runs outline {job.run_id} ({job.status}) again from the beginning: "
                "an outline cannot be resumed. It buys the blueprint again and replaces "
                "the checkpoint in its folder. Where that checkpoint already holds the "
                "blueprint, buying the prose continues it instead, keeping it. It is a new "
                "paid run, and needs its own confirmation."
            )
        elif job.started:
            notice = (
                f"This starts run {job.run_id}'s request again from the beginning: it "
                f"{job.status} before it wrote its first checkpoint, so there is nothing "
                "to resume. It is a new paid run, and needs its own confirmation."
            )
        else:
            notice = (
                f"This starts run {job.run_id}, which never started, as it was asked. "
                "It is a new paid run, and needs its own confirmation."
            )
        review = open_review(
            request,
            job.command,
            options,
            resumes_run_id=job.run_id,
            notice=notice,
        )
    except (RequestError, StoryCLIError) as exc:
        context = run_context(request, job)
        detail = (
            exc.problems if isinstance(exc, RequestError) and exc.problems else [exc.detail]
        )
        context["problems"] = ["The resume was not started, and nothing was spent.", *detail]
        status = 409 if getattr(exc, "status", 422) == 409 else 422
        return state.templates.TemplateResponse(
            request, "run.html", context, status_code=status
        )
    return RedirectResponse(f"/review/{review.token}", status_code=303)


__all__ = ["continuations", "elapsed_s", "router", "run_context", "story_of"]
