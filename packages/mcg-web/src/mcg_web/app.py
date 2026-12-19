"""The operator UI. PRD 12.

Server-rendered pages over the two programs. Every action is an
`mcg-content` / `mcg-produce` command, run as a subprocess (`jobs`); this
module imports `mcg_core` and neither half. Pages only read; POSTs act.
The web saves local preferences and edits piece text through mcg_core.
Edits preserve the locked quote and rerun `mcg-content gates`.
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from mcg_core import gates, text
from mcg_core.config import VOICE_FILE, kokoro_dir, load_config, local_ai_dir
from mcg_core.infra.files import write_text
from mcg_core.model_root import save_root
from mcg_core.models.piece import Edit, piece_path, read_piece, write_piece
from mcg_web.jobs import JobManager, JobRefused, run_now
from mcg_web.library import Library, safe_name

HERE = Path(__file__).parent
CACHE_S = 30.0


@dataclass
class Narrator:
    name: str
    provider: str
    voice: str
    speed: float
    lang: str
    directory: Path
    save: Callable[[str], None]


class Settings:
    def __init__(self, batches_root: Path, workspace: Path, cwd: Path | None = None) -> None:
        self.cwd = (cwd or Path.cwd()).resolve()
        self.batches_root = (self.cwd / batches_root).resolve()
        self.workspace = (self.cwd / workspace).resolve()


def create_app(
    settings: Settings,
    *,
    prefix: str = "",
    manhua: Callable[[], Narrator | None] | None = None,
    shared_models: Callable[[], set[Path]] = set,
    root_changed: Callable[[Path], None] | None = None,
) -> FastAPI:
    settings.batches_root.mkdir(parents=True, exist_ok=True)
    app = FastAPI(title="MyContentGenerator", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount(
        "/static",
        StaticFiles(
            directory=HERE / "static", packages=[("mnp_web", "static")] if not prefix else []
        ),
        name="static",
    )
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals["prefix"] = prefix
    library = Library(settings.batches_root)
    jobs = JobManager(settings.workspace, settings.cwd)
    cache: dict[str, tuple[float, object]] = {}
    app.state.jobs = jobs
    app.state.library = library

    # -- guards ------------------------------------------------------------------

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin and urlparse(origin).netloc != request.url.netloc:
                return HTMLResponse("cross-origin request refused", status_code=403)
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def page(request: Request, name: str, **context) -> HTMLResponse:
        context.setdefault("msg", request.query_params.get("msg", ""))
        context.setdefault("err", request.query_params.get("err", ""))
        context["running"] = jobs.active()
        screen = name.removesuffix(".html")
        context["screen"] = {"batch": "library", "piece": "library", "job": "jobs"}.get(
            screen, screen
        )
        return templates.TemplateResponse(request, name, context)

    def back(url: str, *, msg: str = "", err: str = "") -> RedirectResponse:
        sep = "&" if "?" in url else "?"
        if msg:
            url += f"{sep}msg={quote(msg[:600])}"
        elif err:
            url += f"{sep}err={quote(err[:1200])}"
        return RedirectResponse(prefix + url, status_code=303)

    def batch_or_404(name: str):
        try:
            return library.read(name)
        except KeyError:
            raise HTTPException(404, "no such batch") from None

    def cached(key: str, make):
        hit = cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_S:
            return hit[1]
        value = make()
        cache[key] = (time.monotonic(), value)
        return value

    def providers() -> list[dict]:
        def make():
            code, out = run_now("mcg-content", ["providers", "--json"], settings.cwd)
            try:
                return json.loads(out) if code == 0 else []
            except json.JSONDecodeError:
                return []

        return cached("providers", make)

    def narrator(target: str) -> Narrator | None:
        if target == "manhua" and manhua:
            return manhua()
        if target != "instagram":
            raise HTTPException(404, "Unknown workspace")
        config = load_config(cwd=settings.cwd)
        tts = config.tts
        return Narrator(
            "Instagram",
            "kokoro",
            tts.voice,
            tts.speed,
            tts.lang,
            kokoro_dir(config),
            lambda voice: write_text(settings.cwd / VOICE_FILE, voice),
        )

    def voices(directory: Path | None = None) -> list[str]:
        default = kokoro_dir(load_config(cwd=settings.cwd))
        directory = directory or default

        def make():
            args = ["voices"]
            if directory != default:
                args.extend(["--model-dir", str(directory)])
            code, out = run_now("mcg-produce", args, settings.cwd)
            return (
                re.findall(r"(?m)^\s*([a-z][fm]_\w+)(?: +\(default\))? *$", out)
                if code == 0
                else []
            )

        return cached(f"voices:{directory}", make)

    app.state.voices = voices
    preview_lock = Lock()

    @app.post("/settings/voices/{target}/{action}")
    def voice_action(target: str, action: str, voice: str = Form(...)):
        profile = narrator(target)
        if not profile:
            raise HTTPException(503, "Check Manhua narration settings.")
        if voice not in voices(profile.directory):
            raise HTTPException(400, "Voice unavailable. Check the Kokoro files and refresh.")
        if action == "save":
            try:
                profile.save(voice)
            except (OSError, ValueError) as exc:
                raise HTTPException(
                    400, "Could not save. Check the workspace settings."
                ) from exc
            return {"voice": voice}
        if action != "preview":
            raise HTTPException(404, "Unknown action")
        sample = (
            "A small change today can make tomorrow a little easier."
            if target == "instagram"
            else "As the last train left the valley, a light appeared beyond the mountains."
        )
        with preview_lock, TemporaryDirectory() as folder:
            path = Path(folder) / "sample.wav"
            args = [
                "voices",
                "--preview",
                voice,
                "--sample",
                sample,
                "--output",
                str(path),
                "--model-dir",
                str(profile.directory),
                "--speed",
                str(profile.speed),
                "--lang",
                profile.lang,
            ]
            try:
                code, _ = run_now("mcg-produce", args, settings.cwd)
            except subprocess.TimeoutExpired as exc:
                raise HTTPException(504, "Preview timed out. Try again.") from exc
            if code or not path.is_file():
                raise HTTPException(503, "Preview failed. Check Kokoro under Local models.")
            return Response(path.read_bytes(), media_type="audio/wav")

    def start(program: str, args: list[str], *, batch: str, label: str, then: str):
        try:
            job = jobs.start(program, args, batch=batch, label=label, then=then)
        except JobRefused as exc:
            return back(then, err=str(exc))
        return back(f"/jobs/{job.id}")

    def batch_arg(name: str) -> str:
        return str(settings.batches_root / name)

    def new_name(wanted: str, theme: str) -> str:
        base = text.slug(wanted, words=8, max_len=60) if wanted.strip() else ""
        if not base:
            year, week, _ = date.today().isocalendar()
            base = f"{year}-w{week:02d}-{text.slug(theme or 'quotes', words=3)}"
        name, n = base, 2
        while (settings.batches_root / name).exists():
            name, n = f"{base}-{n}", n + 1
        return name

    # -- library -----------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        return page(request, "library.html", batches=library.all())

    @app.get("/media/{name}/{rel:path}")
    def media(name: str, rel: str):
        path = library.media(name, rel)
        if path is None:
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    # -- new batch ---------------------------------------------------------------

    @app.get("/new", response_class=HTMLResponse)
    def new(request: Request):
        return page(request, "new.html", providers=providers())

    def common_flags(formats: list[str], framing: str, reel_length: str) -> list[str]:
        args = []
        chosen = [f for f in formats if f in ("post", "reel")]
        if chosen:
            args += ["--formats", ",".join(chosen)]
        if framing in ("none", "light", "full"):
            args += ["--framing", framing]
        if reel_length.strip():
            args += ["--reel-length", reel_length.strip()]
        return args

    @app.post("/new/provided")
    def new_provided(
        quotes: str = Form(""),
        name: str = Form(""),
        formats: list[str] = Form(default=[]),  # noqa: B008
        framing: str = Form("light"),
        reel_length: str = Form(""),
    ):
        lines = [ln for ln in quotes.splitlines() if ln.strip()]
        if not lines:
            return back("/new", err="type at least one quote, one per line")
        batch = new_name(name, lines[0])
        quote_file = settings.workspace / "uploads" / f"{batch}.txt"
        quote_file.parent.mkdir(parents=True, exist_ok=True)
        quote_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        args = [
            "provide",
            "--file",
            str(quote_file),
            "-o",
            batch_arg(batch),
            *common_flags(formats, framing, reel_length),
        ]
        code, out = run_now("mcg-content", args, settings.cwd)
        if code != 0:
            return back("/new", err=out.strip())
        return back(f"/batch/{batch}", msg=f"{len(lines)} quote(s) locked exactly as typed")

    @app.post("/new/suggested")
    def new_suggested(
        theme: str = Form(""),
        tone: str = Form(""),
        audience: str = Form(""),
        avoid: str = Form(""),
        count: int = Form(12),
        name: str = Form(""),
        provider: str = Form("claude_cli"),
        formats: list[str] = Form(default=[]),  # noqa: B008
        framing: str = Form("light"),
        reel_length: str = Form(""),
    ):
        if not theme.strip():
            return back("/new?tab=suggested", err="a theme is required")
        batch = new_name(name, theme)
        args = [
            "suggest",
            "--theme",
            theme,
            "--count",
            str(max(1, min(count, 50))),
            "--provider",
            provider
            if provider in ("claude_cli", "antigravity_cli", "codex_cli")
            else "claude_cli",
            "-o",
            batch_arg(batch),
            *common_flags(formats, framing, reel_length),
        ]
        for flag, value in (("--tone", tone), ("--audience", audience), ("--avoid", avoid)):
            if value.strip():
                args += [flag, value.strip()]
        return start(
            "mcg-content", args, batch=batch, label=f"suggest: {theme}", then=f"/batch/{batch}"
        )

    # -- a batch -----------------------------------------------------------------

    @app.get("/batch/{name}", response_class=HTMLResponse)
    def batch_page(request: Request, name: str):
        view = batch_or_404(name)
        return page(
            request, "batch.html", view=view, active=jobs.active(name), providers=providers()
        )

    @app.post("/batch/{name}/select")
    async def select(request: Request, name: str):
        view = batch_or_404(name)
        form = await request.form()
        picks = [int(v) for v in form.getlist("pick") if str(v).isdigit()]
        if not picks:
            return back(f"/batch/{name}", err="tick at least one candidate")
        by_n = view.candidates.by_number() if view.candidates else {}
        args = ["select", batch_arg(name), "--pick", ",".join(map(str, picks))]
        for n in picks:
            edited = text.clean(str(form.get(f"text_{n}", "")))
            if n in by_n and edited and edited != by_n[n].text:
                args += ["--edit", f"{n}={edited}"]
        formats = [f for f in form.getlist("formats") if f in ("post", "reel")]
        if formats:
            args += ["--formats", ",".join(formats)]
        code, out = run_now("mcg-content", args, settings.cwd)
        if code != 0:
            return back(f"/batch/{name}", err=out.strip())
        return back(f"/batch/{name}", msg=f"{len(picks)} quote(s) locked")

    @app.post("/batch/{name}/more")
    async def more(request: Request, name: str):
        batch_or_404(name)
        form = await request.form()
        like = [str(v) for v in form.getlist("pick") if str(v).isdigit()]
        args = ["more", batch_arg(name), "--count", str(form.get("count") or 6)]
        if like:
            args += ["--like", ",".join(like)]
        note = str(form.get("note") or "").strip()
        if note:
            args += ["--note", note]
        provider = str(form.get("provider") or "")
        if provider in ("claude_cli", "antigravity_cli", "codex_cli"):
            args += ["--provider", provider]
        return start(
            "mcg-content", args, batch=name, label="more candidates", then=f"/batch/{name}"
        )

    @app.post("/batch/{name}/plan")
    def plan(
        name: str,
        framing: str = Form(""),
        reel_length: str = Form(""),
        provider: str = Form(""),
        style: str = Form(""),
        force: str = Form(""),
    ):
        batch_or_404(name)
        args = ["plan", batch_arg(name)]
        if framing in ("none", "light", "full"):
            args += ["--framing", framing]
        if reel_length.strip():
            args += ["--reel-length", reel_length.strip()]
        if provider in ("claude_cli", "antigravity_cli", "codex_cli"):
            args += ["--provider", provider]
        if style.strip() and safe_name(style.strip()):
            args += ["--style", style.strip()]
        if force:
            args.append("--force")
        return start("mcg-content", args, batch=name, label="plan", then=f"/batch/{name}")

    @app.post("/batch/{name}/produce")
    def produce(name: str):
        batch_or_404(name)
        return start(
            "mcg-produce",
            ["run", "--batch", batch_arg(name)],
            batch=name,
            label="produce",
            then=f"/batch/{name}",
        )

    # -- a piece -----------------------------------------------------------------

    @app.get("/batch/{name}/piece/{piece_id}", response_class=HTMLResponse)
    def piece_page(request: Request, name: str, piece_id: str):
        try:
            view, pv = library.piece(name, piece_id)
        except KeyError:
            raise HTTPException(404) from None
        piece = pv.piece
        captions = {}
        if piece.post:
            captions["post"] = gates.compose_caption(piece.post.caption, piece.post.hashtags)
        if piece.reel:
            captions["reel"] = gates.compose_caption(piece.reel.caption, piece.reel.hashtags)
        return page(
            request,
            "piece.html",
            view=view,
            pv=pv,
            piece=piece,
            captions=captions,
            voices=voices(),
            active=jobs.active(name),
        )

    @app.post("/batch/{name}/piece/{piece_id}/save")
    async def save(request: Request, name: str, piece_id: str):
        try:
            view, _pv = library.piece(name, piece_id)
        except KeyError:
            raise HTTPException(404) from None
        if jobs.active(name):
            return back(f"/batch/{name}/piece/{piece_id}", err="a run is going on this batch")
        form = await request.form()
        path = piece_path(view.path, piece_id)
        piece = read_piece(path)
        changed = apply_edits(piece, form)
        if not changed:
            return back(f"/batch/{name}/piece/{piece_id}", msg="nothing changed")
        piece.provenance.edits.append(
            Edit(by="operator", what="edited in mcg-web: " + ", ".join(changed))
        )
        write_piece(path, piece)
        code, out = run_now("mcg-content", ["gates", batch_arg(name)], settings.cwd)
        status = read_piece(path).provenance.gates
        msg = f"saved {len(changed)} change(s); gates: {status}"
        if code != 0 or status == "fail":
            return back(f"/batch/{name}/piece/{piece_id}", err=msg + "\n" + out.strip())
        return back(f"/batch/{name}/piece/{piece_id}", msg=msg)

    @app.post("/batch/{name}/piece/{piece_id}/regen")
    def regen(
        name: str,
        piece_id: str,
        slot: str = Form(""),
        prompt: str = Form(""),
        voice: str = Form(""),
    ):
        try:
            library.piece(name, piece_id)
        except KeyError:
            raise HTTPException(404) from None
        args = ["regen", "--batch", batch_arg(name), "--piece", piece_id]
        if slot:
            if not re.fullmatch(r"(post\.\d+|reel\.b\d+)", slot):
                return back(f"/batch/{name}/piece/{piece_id}", err="unknown image slot")
            args += ["--slot", slot]
            if prompt.strip():
                args += ["--prompt", prompt.strip()]
        elif voice:
            if not safe_name(voice):
                return back(f"/batch/{name}/piece/{piece_id}", err="unknown voice")
            args += ["--voice", voice]
        else:
            return back(f"/batch/{name}/piece/{piece_id}", err="choose an image or a voice")
        return start(
            "mcg-produce",
            args,
            batch=name,
            label=f"regen {piece_id} {slot or voice}",
            then=f"/batch/{name}/piece/{piece_id}",
        )

    @app.post("/batch/{name}/piece/{piece_id}/produce")
    def produce_piece(name: str, piece_id: str):
        try:
            library.piece(name, piece_id)
        except KeyError:
            raise HTTPException(404) from None
        return start(
            "mcg-produce",
            ["run", "--batch", batch_arg(name), "--piece", piece_id],
            batch=name,
            label=f"produce {piece_id}",
            then=f"/batch/{name}/piece/{piece_id}",
        )

    # -- runs --------------------------------------------------------------------

    @app.get("/jobs", response_class=HTMLResponse)
    def job_list(request: Request):
        jobs.poll()
        return page(request, "jobs.html", jobs=jobs.all()[:100])

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    def job_page(request: Request, job_id: str):
        jobs.poll()
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404)
        return page(request, "job.html", job=job, log=jobs.tail(job_id))

    @app.get("/jobs/{job_id}/events")
    async def job_events(job_id: str):
        if jobs.get(job_id) is None:
            raise HTTPException(404)

        async def stream():
            offset = 0
            path = jobs.log_path(job_id)
            while True:
                jobs.poll()
                job = jobs.get(job_id)
                try:
                    with path.open("rb") as handle:
                        handle.seek(offset)
                        chunk = handle.read()
                except FileNotFoundError:
                    chunk = b""
                if chunk:
                    offset += len(chunk)
                    for line in chunk.decode("utf-8", errors="replace").splitlines():
                        yield f"data: {json.dumps(line)}\n\n"
                if job is None or not job.active:
                    payload = {
                        "status": job.status if job else "lost",
                        "exit_code": job.exit_code if job else None,
                        "then": prefix + (job.then if job else "/"),
                    }
                    yield f"event: done\ndata: {json.dumps(payload)}\n\n"
                    return
                await asyncio.sleep(0.5)

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    @app.post("/jobs/{job_id}/stop")
    def job_stop(job_id: str):
        jobs.stop(job_id)
        return back(f"/jobs/{job_id}", msg="stopped")

    # -- settings ----------------------------------------------------------------

    def model_files():
        code, out = run_now("mcg-produce", ["models"], settings.cwd)
        try:
            catalog = json.loads(out) if code == 0 else None
        except ValueError:
            return None
        if catalog is None:
            return None
        shared = shared_models()
        return [m for m in catalog if m["required"] or Path(m["path"]) in shared]

    @app.post("/settings/model-folder")
    def model_folder(folder: str = Form("")):
        with jobs.production_lock:
            if jobs.other_production_active() or any(
                job.program == "mcg-produce" for job in jobs.active()
            ):
                return back("/settings", err="Wait for production or downloads to finish.")
            try:
                root = save_root(settings.cwd, folder)
            except (ValueError, OSError) as exc:
                return back("/settings", err=str(exc))
            cache.clear()
            if root_changed:
                root_changed(root)
        return back("/settings", msg="Model folder saved. Existing files were left in place.")

    @app.post("/settings/models/{key}")
    def install_model(request: Request, key: str):
        if not any(m["key"] == key and m["state"] == "missing" for m in model_files() or []):
            raise HTTPException(400, "Unknown or already installed model")
        inline = request.headers.get("accept") == "application/json"
        try:
            job = jobs.start(
                "mcg-produce",
                ["models", "--download", key],
                label=f"Download {key}",
                then="/settings",
            )
        except JobRefused as exc:
            if inline:
                raise HTTPException(409, str(exc)) from exc
            return back("/settings", err=str(exc))
        if inline:
            return {"job": job.id}
        return back("/settings", msg="Download started. Check again to refresh its status.")

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        def make():
            _code, out = run_now("mcg-produce", ["doctor", "--json"], settings.cwd, timeout=60)
            try:
                return json.loads(out[out.index("[") :])
            except (ValueError, json.JSONDecodeError):
                return [
                    {
                        "name": "doctor",
                        "ok": False,
                        "detail": out.strip()[:500],
                        "required": True,
                    }
                ]

        checks = make()
        downloads = {
            job.args[2]: job.id
            for job in jobs.active()
            if job.program == "mcg-produce"
            and len(job.args) == 3
            and job.args[:2] == ["models", "--download"]
        }
        models = model_files()
        if models is not None:
            groups = {m["group"] for m in models}
            for check in checks:
                name = check["name"]
                if name.startswith("workflow ") and name.split()[1] in groups:
                    check["detail"] = "See Local models above."
                if name == "kokoro model" and "kokoro" in groups:
                    check["detail"] = "See Local models above."
            checks = [
                c
                for c in checks
                if c["required"]
                and not (
                    c["name"] in {"kokoro model", "Kokoro runtime", "voice"}
                    and "kokoro" not in groups
                )
            ]
        for key in list(cache):
            if key.startswith("voices:"):
                cache.pop(key, None)
        speakers = {}
        for target in ["instagram", "manhua"] if manhua else ["instagram"]:
            profile = narrator(target)
            speakers[target] = (profile, voices(profile.directory) if profile else [])
        code, styles_out = run_now("mcg-produce", ["styles", "--json"], settings.cwd)
        try:
            styles = json.loads(styles_out) if code == 0 else None
        except json.JSONDecodeError:
            styles = None
        return page(
            request,
            "settings.html",
            downloads=downloads,
            model_folder=local_ai_dir(load_config(cwd=settings.cwd)),
            models=models,
            checks=checks,
            providers=providers(),
            speakers=speakers,
            styles=styles,
            root=settings.batches_root,
            cwd=settings.cwd,
        )

    return app


def apply_edits(piece, form) -> list[str]:
    """Copy edited words from the form into the piece. Never the quote:
    quote slides and quote beats offer no text fields, and none is read."""
    changed: list[str] = []

    def take(field: str, current: str, setter) -> None:
        if field not in form:
            return
        value = str(form.get(field)).replace("\r\n", "\n").strip()
        if value != (current or "").strip():
            setter(value)
            changed.append(field)

    def tags(raw: str) -> list[str]:
        out = []
        for item in raw.replace(",", " ").split():
            tag = "#" + item.lstrip("#")
            if len(tag) > 1 and tag.lower() not in {t.lower() for t in out}:
                out.append(tag)
        return out

    if piece.post:
        post = piece.post
        take("post_caption", post.caption, lambda v: setattr(post, "caption", v))
        take(
            "post_hashtags",
            " ".join(post.hashtags),
            lambda v: setattr(post, "hashtags", tags(v)),
        )
        take("post_alt", post.alt_text, lambda v: setattr(post, "alt_text", v))
        for i, slide in enumerate(post.slides, 1):
            if slide.role != "quote":
                take(f"slide_{i}_text", slide.text, lambda v, s=slide: setattr(s, "text", v))
            if slide.image_subject is not None:
                take(
                    f"slide_{i}_subject",
                    slide.image_subject,
                    lambda v, s=slide: setattr(s, "image_subject", v),
                )
    if piece.reel:
        reel = piece.reel
        take("reel_caption", reel.caption, lambda v: setattr(reel, "caption", v))
        take(
            "reel_hashtags",
            " ".join(reel.hashtags),
            lambda v: setattr(reel, "hashtags", tags(v)),
        )
        take("cover_text", reel.cover.text, lambda v: setattr(reel.cover, "text", v))
        for beat in reel.beats:
            if beat.role != "quote":
                take(f"beat_{beat.id}_vo", beat.vo, lambda v, b=beat: setattr(b, "vo", v))
                take(
                    f"beat_{beat.id}_on_screen",
                    beat.on_screen,
                    lambda v, b=beat: setattr(b, "on_screen", v),
                )
            if beat.image_subject is not None:
                take(
                    f"beat_{beat.id}_subject",
                    beat.image_subject,
                    lambda v, b=beat: setattr(b, "image_subject", v),
                )
    return changed
