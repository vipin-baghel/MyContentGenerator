"""The landing screen. PRD 12.5 "Library".

Every story under the stories root — a single video, a story in parts, an
outline awaiting review, a run still going or interrupted — with its current
verdict, running time, spend and part structure, and a row for anything that
will not read, saying why. The environment the server runs in is the
Settings screen's (`routes/settings.py`), not this one's.

Read-only, and served with either half uninstalled (NFR20): it reads bundles
from disk. What each checkpoint holds — whose it is, whether a run stopped,
what continuing it buys — is `mnp-story show --what checkpoint`, asked for
every story with one, in parallel and cached against the files it reads
(`checkpoints.label_all`); with mnp-story not installed no process starts,
and each such row says its checkpoint could not be read.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse

from mnp_web import checkpoints
from mnp_web.jobs import Job
from mnp_web.library import (
    Library,
    StoryInfo,
    looks_like_story,
    run_only_story,
)
from mnp_web.progress import ReportedSpend, reported_spend

router = APIRouter()


@dataclass(frozen=True)
class Running:
    """A run this server supervises on a story, as the Library and Story
    screens show it: what the job index and the run's own events say, which
    the bundle cannot until the run writes it."""

    job: Job
    #: What it has reported spending so far (`progress.reported_spend`); a
    #: resume counts what its checkpoint had spent, as the CLI does.
    spend: ReportedSpend | None = None
    #: The outline's title, when the run is writing the prose of the outline
    #: in its folder — its checkpoint a prose run's whose blueprint is the
    #: one beside it (`StoryInfo.writes_outline_prose`); "" otherwise.
    prose_of: str = ""


def running_on(request: Request, story: StoryInfo, job: Job) -> Running:
    """What to say of `job`, active on `story` (labelled with its checkpoint)."""
    state = request.app.state
    spend = reported_spend(Path(job.events_path), job.command, state.redactor)
    prose_of = story.title if story.writes_outline_prose else ""
    return Running(job=job, spend=spend, prose_of=prose_of)


def _key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(path))


#: How much of a path in a banner's query is ever shown back.
MAX_ECHO = 300


@dataclass(frozen=True)
class Done:
    """What the action that led here did, from its redirect's query: said in
    a banner, never acted on."""

    what: str
    rel: str


def _done(archived: str | None, deleted: str | None, restored: str | None) -> Done | None:
    for what, rel in (("archived", archived), ("deleted", deleted), ("restored", restored)):
        if rel:
            return Done(what, rel[:MAX_ECHO])
    return None


@router.get("/", response_class=HTMLResponse)
def library(
    request: Request,
    archived: str | None = Query(default=None, max_length=1000),
    deleted: str | None = Query(default=None, max_length=1000),
    restored: str | None = Query(default=None, max_length=1000),
) -> HTMLResponse:
    state = request.app.state
    settings = state.settings
    catalogue: Library = state.library
    stories = checkpoints.label_all(state, catalogue.stories())

    # Runs this server is supervising, by story. Only when the supervisor is
    # up: the job index lives in the workspace, and a page view must not be
    # what creates it.
    active: dict[str, Job] = {}
    running: dict[str, Running] = {}
    supervisor = state.supervisor
    going = supervisor.index.active() if supervisor.started else []
    if going:
        for story in stories:
            job = supervisor.conflict(story.path)
            if job is not None:
                active[story.rel] = job
        # A run whose folder holds nothing to read yet — an outline's first
        # minute — is a row too: the Runs screen lists it, and a Library
        # without it said nothing was being written.
        listed = {_key(s.path) for s in stories}
        root = catalogue.root
        extra: list[StoryInfo] = []
        for job in going:
            if not job.bundle or _key(job.bundle) in listed:
                continue
            folder = Path(job.bundle)
            try:
                if not folder.resolve().is_relative_to(root):
                    continue
            except (OSError, ValueError):
                continue
            story = (
                checkpoints.label(state, catalogue.story(folder))
                if folder.is_dir() and looks_like_story(folder)
                else run_only_story(root, folder)
            )
            listed.add(_key(folder))
            extra.append(story)
            active[story.rel] = job
        stories = extra + stories
        running = {
            story.rel: running_on(request, story, active[story.rel])
            for story in stories
            if story.rel in active
        }

    return state.templates.TemplateResponse(
        request,
        "library.html",
        {
            "nav_here": "library",
            "settings": settings,
            "stories": stories,
            "active": active,
            "running": running,
            "done": _done(archived, deleted, restored),
        },
    )
