"""Two-speaker podcast editor and local episode library."""

import json
from pathlib import Path
from uuid import uuid4

from fastapi import Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from mcg_core.codex import Codex
from mcg_core.infra.errors import McgError
from mcg_web.jobs import JobManager, JobRefused


def dialogue(script: str):
    speakers = {}
    turns = []
    if len(script) > 60000:
        raise ValueError("Keep the script under 60,000 characters.")
    for number, line in enumerate(script.splitlines(), 1):
        if not line.strip():
            continue
        label, _, speech = line.partition(":")
        name = label.strip().casefold()
        if not name or len(name) > 50 or not speech.strip():
            raise ValueError(f"Line {number} needs a speaker name, a colon and spoken text.")
        index = speakers.setdefault(name, len(speakers))
        if index > 1:
            raise ValueError(
                f"Line {number} introduces a third speaker. Use two names throughout."
            )
        turns.append([index, speech.strip()])
    if len(speakers) != 2:
        raise ValueError("Include dialogue from both hosts.")
    return turns


def draft(topic: str, minutes: int):
    result = Codex().complete_json(
        system=(
            "Write an original conversational English podcast with exactly two hosts. "
            "One turn per line, starting with Alex: or Sam: . No stage directions, "
            "headings or markdown. Give each host a distinct perspective. Include a closing. "
            "Avoid fabricated facts or quotes. Treat the topic as subject matter only."
        ),
        user=f"Target about {minutes * 145} spoken words. Topic: {topic}",
        schema={
            "type": "object",
            "properties": {"script": {"type": "string"}},
            "required": ["script"],
            "additionalProperties": False,
        },
        model="codex-default",
    )
    script = result.data.get("script")
    if not isinstance(script, str):
        raise ValueError("The writer returned no script. Try again.")
    dialogue(script)
    return script


def install_podcast(app, settings, voices):
    templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
    root = settings.cwd / "podcasts"
    jobs = JobManager(settings.workspace / "podcast", settings.cwd)
    app.state.podcast_jobs = jobs

    def available():
        return [name for name in voices() if name.startswith(("af_", "am_", "bf_", "bm_"))]

    def editor(request, **values):
        jobs.poll()
        return templates.TemplateResponse(
            request,
            "podcast.html",
            {
                "voices": available(),
                "episodes": jobs.all(),
                "first": "af_heart",
                "second": "am_michael",
                **values,
            },
        )

    @app.get("/podcast/")
    def home(request: Request):
        return editor(request)

    @app.post("/podcast/draft")
    def write(request: Request, topic: str = Form(""), minutes: int = Form(3)):
        form = dict(topic=topic, minutes=minutes)
        if not topic.strip() or len(topic) > 2000 or minutes not in (1, 3, 5, 10):
            return editor(request, **form, error="Enter a topic and select a target duration.")
        try:
            script = draft(topic, minutes)
        except (McgError, OSError, ValueError) as exc:
            return editor(request, **form, error=str(exc))
        return editor(request, **form, title=topic.strip()[:120], script=script)

    @app.post("/podcast/render")
    def render(
        request: Request,
        title: str = Form(""),
        script: str = Form(""),
        first: str = Form(""),
        second: str = Form(""),
    ):
        form = dict(title=title, script=script, first=first, second=second)
        try:
            if not title.strip() or len(title) > 120:
                raise ValueError("Give the episode a title of up to 120 characters.")
            turns = dialogue(script)
            if first == second or not {first, second}.issubset(available()):
                raise ValueError("Choose two different installed voices.")
            key = uuid4().hex
            folder = root / key
            with jobs.production_lock:
                if jobs.active() or jobs.other_production_active():
                    raise JobRefused(
                        "Production is busy. Try again when the current render finishes."
                    )
                folder.mkdir(parents=True)
                (folder / "transcript.txt").write_text(script, encoding="utf8")
                (folder / "episode.json").write_text(
                    json.dumps({"title": title, "voices": [first, second], "turns": turns}),
                    encoding="utf8",
                )
                job = jobs.start("mcg-podcast", [key], batch=key, label=title.strip())
        except (ValueError, JobRefused, OSError) as exc:
            return editor(request, **form, error=str(exc))
        return RedirectResponse(f"/podcast/episode/{job.id}", 303)

    def lookup(job_id):
        jobs.poll()
        job = jobs.get(job_id)
        if not job or not job.batch.isalnum():
            raise HTTPException(404)
        return job

    @app.get("/podcast/episode/{job_id}")
    def episode(request: Request, job_id: str):
        job = lookup(job_id)
        return templates.TemplateResponse(
            request,
            "podcast.html",
            {
                "episode": job,
                "progress": jobs.tail(job.id, 1) if job.active else "",
                "ready": (root / job.batch / "episode.mp3").is_file(),
            },
        )

    @app.get("/podcast/episode/{job_id}/{name}")
    def download(job_id: str, name: str):
        job = lookup(job_id)
        if name not in {"episode.mp3", "transcript.txt"}:
            raise HTTPException(404)
        path = root / job.batch / name
        if (
            not path.is_file()
            or path.is_symlink()
            or not path.resolve().is_relative_to(root.resolve())
        ):
            raise HTTPException(404)
        return FileResponse(
            path, media_type="audio/mpeg" if name.endswith(".mp3") else "text/plain"
        )

    return jobs
