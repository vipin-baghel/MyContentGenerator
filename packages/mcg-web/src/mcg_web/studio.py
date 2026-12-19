"""Compose the local studios without coupling their content engines."""

import os
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from mnp_web.app import create_app as create_manhua
from mnp_web.produce_settings import SettingsRefused, config_args, save_narration
from mnp_web.producecli import ProduceCLIError
from mnp_web.programs import PRODUCE_COMMANDS
from mnp_web.settings import load_settings

from mcg_core.config import load_config, local_ai_dir
from mcg_core.model_root import saved_root
from mcg_web.app import HERE, Narrator, Settings, create_app
from mcg_web.kids import install_kids
from mcg_web.podcast import install_podcast


def create_studio(settings: Settings, *, port: int = 8090) -> FastAPI:
    stories = settings.cwd / "stories"
    stories.mkdir(parents=True, exist_ok=True)
    options = load_settings(
        host="127.0.0.1",
        port=port,
        stories_root=stories,
        workspace=settings.cwd / ".mnp-web",
        local_ai_dir=saved_root(settings.cwd)
        or os.getenv("MNP_LOCAL_AI_DIR")
        or local_ai_dir(load_config(cwd=settings.cwd)),
    )
    # The story server owns the lifespan, job recovery and loopback guards.
    app = create_manhua(options, library_prefix="/manhua")
    app.title = "MyContentGenerator"

    def shared_models() -> set[Path]:
        try:
            payload, _ = app.state.produce_cli.run(
                ["config", "--json", *config_args(options.workspace)]
            )
        except ProduceCLIError:
            return set()
        config = payload["config"]
        root = options.local_ai_dir
        paths = set()
        if config["tts"]["provider"] == "kokoro":
            directory = Path(config["tts"]["kokoro"]["model_dir"] or root / "kokoro")
            paths.update(directory / name for name in ("kokoro-v1.0.onnx", "voices-v1.0.bin"))
        image = config["image"]
        comfy = image["comfyui"]
        if image["provider"] == "comfyui" and urlparse(comfy["base_url"]).hostname in {
            "localhost",
            "127.0.0.1",
            "::1",
        }:
            install = Path(comfy["install_dir"] or root / "comfyui")
            paths.add(
                install
                / "ComfyUI_windows_portable"
                / "ComfyUI"
                / "models"
                / "checkpoints"
                / comfy["checkpoint"]
            )
        return paths

    def root_changed(root: Path) -> None:
        options.local_ai_dir = root
        app.state.produce_cli.env.update(options.child_env)
        app.state.produce_cli.forget()

    def manhua_narrator() -> Narrator | None:
        cli = app.state.produce_cli
        payload, code = cli.run(["config", "--json", *config_args(options.workspace)])
        if code:
            return None
        tts = payload["config"]["tts"]
        local = tts["kokoro"]

        def save(voice: str) -> None:
            try:
                save_narration(options.workspace, cli, provider="kokoro", voice=voice)
            except SettingsRefused as exc:
                raise ValueError(str(exc)) from exc

        return Narrator(
            "Manhua",
            tts["provider"],
            local["voice"],
            local["speed"],
            local["lang"],
            Path(local["model_dir"] or options.local_ai_dir / "kokoro"),
            save,
        )

    def read_manhua() -> Narrator | None:
        try:
            return manhua_narrator()
        except ProduceCLIError:
            return None

    instagram = create_app(
        settings,
        manhua=read_manhua,
        prefix="/instagram",
        shared_models=shared_models,
        root_changed=root_changed,
    )
    app.mount("/instagram", instagram, name="instagram")
    app.state.instagram = instagram
    jobs = instagram.state.jobs
    supervisor = app.state.supervisor
    jobs.production_lock = supervisor.production_lock
    podcast = install_podcast(app, settings, instagram.state.voices)
    kids = install_kids(app, settings, instagram.state.voices)
    kids.production_lock = podcast.production_lock = supervisor.production_lock

    def manhua_busy():
        return supervisor.started and any(
            job.command in PRODUCE_COMMANDS for job in supervisor.index.active()
        )

    def instagram_busy():
        return any(job.program == "mcg-produce" for job in jobs.active())

    def audio_or_story_busy():
        return bool(podcast.active() or kids.active())

    kids.other_production_active = lambda: (
        manhua_busy() or instagram_busy() or bool(podcast.active())
    )
    podcast.other_production_active = lambda: (
        manhua_busy() or instagram_busy() or bool(kids.active())
    )
    jobs.other_production_active = lambda: manhua_busy() or audio_or_story_busy()
    supervisor.other_production_active = lambda: instagram_busy() or audio_or_story_busy()
    home = (HERE / "templates" / "studio.html").read_text(encoding="utf8")

    @app.get("/", response_class=HTMLResponse)
    def choose():
        return home

    return app
