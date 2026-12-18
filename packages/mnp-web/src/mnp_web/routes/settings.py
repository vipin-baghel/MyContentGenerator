"""The Settings screen. PRD 12.5 "Settings".

The environment the server runs in, on a page of its own rather than under
the Library: the stories root, which of the two programs is installed,
whether each LLM backend can be used and what it bills (never with what it is
configured), how many runs may go at once, and whether every run must carry a
cost ceiling. Read-only, all of it: whether a backend can be used is
mnp-story's answer — the free `providers --json`, asked again every few
seconds at most (`backends.statuses`) — never a key in this server's
environment; with mnp-story not installed the page says so.

Three things here are chosen, not only shown: **narration**, the TTS provider
production uses (ElevenLabs or Kokoro on this machine) and Kokoro's voice;
**images**, the image provider (the free placeholder cards, Replicate,
fal.ai, or a ComfyUI server of the operator's own) with ComfyUI's checkpoint
and address; and **video**, whether captions are burnt into the picture and
whether AI motion clips are made (paid, through fal.ai). They are kept in
`<workspace>/produce.yaml` (`produce_settings`), checked by mnp-produce
before they are saved, and given to every production this server starts.
Which providers are built and ready, what each bills, and Kokoro's voices
are mnp-produce's answers (`providers --json`, `voices --json`). The page is
served with mnp-produce uninstalled (NFR20), and then offers no choice.

A provider mnp-produce can make ready itself — Kokoro's model, a ComfyUI of
its own — carries `install` in that answer (with `install_label` and
`install_note`): its panel shows a button, and `POST /settings/install`
runs that command (`--log-json`, the pinned settings) as a job the Run screen
follows, one of each at a time — a second click opens the one running. The
command is read from the answer and must be one of `programs.INSTALL_COMMANDS`;
the request names only the provider.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from mnp_web.backends import statuses as backend_statuses
from mnp_web.produce_settings import (
    SettingsRefused,
    config_args,
    pinned_settings,
    save_images,
    save_narration,
    save_settings,
)
from mnp_web.producecli import ProduceCLI, ProduceCLIError
from mnp_web.programs import INSTALL_COMMANDS, PROGRAMS, find_program
from mnp_web.runs import BundleHeld, Conflict, ProgramMissing

router = APIRouter()

#: How long a provider or voice answer is reused before asking again.
FRESH_S = 15.0


@dataclass
class Narration:
    """What the Narration panel shows: mnp-produce's own answers."""

    installed: bool
    active: str = ""
    voice: str = ""
    providers: list[dict] = field(default_factory=list)
    voices: list[str] = field(default_factory=list)
    problem: str = ""


def narration(request: Request) -> Narration:
    state = request.app.state
    cli: ProduceCLI = state.produce_cli
    if not cli.installed:
        return Narration(installed=False)
    given = config_args(state.settings.workspace)
    try:
        config = cli.recent(["config", "--json", *given], max_age_s=FRESH_S)["config"]
        found = cli.recent(["providers", "--json", *given], max_age_s=FRESH_S)
    except ProduceCLIError as exc:
        return Narration(installed=True, problem=exc.detail or exc.error)
    tts = config.get("tts", {})
    out = Narration(
        installed=True,
        active=str(tts.get("provider", "")),
        voice=str(tts.get("kokoro", {}).get("voice", "")),
        providers=list(found.get("tts", {}).get("providers", [])),
    )
    kokoro = next((p for p in out.providers if p.get("name") == "kokoro"), None)
    if kokoro and kokoro.get("ready"):
        try:
            payload = cli.recent(
                ["voices", "--tts-provider", "kokoro", "--json", *given], max_age_s=FRESH_S
            )
            out.voices = [str(v) for v in payload.get("voices", [])]
        except ProduceCLIError as exc:
            out.problem = exc.detail or exc.error
    return out


#: The longest ComfyUI checkpoint name or address the form accepts.
MAX_FIELD = 300


@dataclass
class Images:
    """What the Images panel shows: mnp-produce's own answers."""

    installed: bool
    active: str = ""
    checkpoint: str = ""
    base_url: str = ""
    providers: list[dict] = field(default_factory=list)
    problem: str = ""


def images(request: Request) -> Images:
    state = request.app.state
    cli: ProduceCLI = state.produce_cli
    if not cli.installed:
        return Images(installed=False)
    given = config_args(state.settings.workspace)
    try:
        config = cli.recent(["config", "--json", *given], max_age_s=FRESH_S)["config"]
        found = cli.recent(["providers", "--json", *given], max_age_s=FRESH_S)
    except ProduceCLIError as exc:
        return Images(installed=True, problem=exc.detail or exc.error)
    image = config.get("image", {})
    comfy = image.get("comfyui") if isinstance(image.get("comfyui"), dict) else {}
    return Images(
        installed=True,
        active=str(image.get("provider", "")),
        checkpoint=str(comfy.get("checkpoint", "")),
        base_url=str(comfy.get("base_url", "")),
        # Only what mnp-produce has built is offered (`built`; an answer
        # without it listed only built ones).
        providers=[
            p for p in found.get("image", {}).get("providers", []) if p.get("built", True)
        ],
    )


@dataclass
class Video:
    """What the Video panel shows: the two switches, as mnp-produce reads
    them, and what a motion clip costs and needs."""

    installed: bool
    burn_subs: bool = False
    motion: bool = False
    endpoint: str = ""
    usd_per_clip: float | None = None
    select: list[str] = field(default_factory=list)
    per_chapter: int | None = None
    key_ready: bool = False
    key_detail: str = ""
    problem: str = ""


def video(request: Request) -> Video:
    state = request.app.state
    cli: ProduceCLI = state.produce_cli
    if not cli.installed:
        return Video(installed=False)
    given = config_args(state.settings.workspace)
    try:
        config = cli.recent(["config", "--json", *given], max_age_s=FRESH_S)["config"]
        found = cli.recent(["providers", "--json", *given], max_age_s=FRESH_S)
    except ProduceCLIError as exc:
        return Video(installed=True, problem=exc.detail or exc.error)
    chapters = config.get("chapters") if isinstance(config.get("chapters"), dict) else {}
    motion = config.get("motion") if isinstance(config.get("motion"), dict) else {}
    if not motion:
        # An mnp-produce without motion clips: nothing to switch.
        return Video(installed=True, problem="this mnp-produce makes no motion clips")
    fal = next(
        (p for p in found.get("image", {}).get("providers", []) if p.get("name") == "fal"),
        {},
    )
    price = motion.get("usd_per_clip")
    return Video(
        installed=True,
        burn_subs=bool(chapters.get("burn_subs")),
        motion=bool(motion.get("enabled")),
        endpoint=str(motion.get("endpoint", "")),
        usd_per_clip=float(price) if isinstance(price, (int, float)) else None,
        select=[str(x) for x in motion.get("select", [])],
        per_chapter=motion.get("per_chapter")
        if isinstance(motion.get("per_chapter"), int)
        else None,
        key_ready=bool(fal.get("ready")),
        key_detail=str(fal.get("detail", "")),
    )


def installing(request: Request) -> dict[str, str]:
    """Install command -> the run id doing it, for each install running.
    Asked only of a supervisor already up, so a page view never creates the
    workspace."""
    supervisor = request.app.state.supervisor
    if not supervisor.started:
        return {}
    return {
        job.command: job.run_id
        for job in supervisor.index.active()
        if job.command in INSTALL_COMMANDS
    }


def _page(
    request: Request, *, saved: str = "", error: str = "", status: int = 200
) -> HTMLResponse:
    state = request.app.state
    return state.templates.TemplateResponse(
        request,
        "settings.html",
        {
            "nav_here": "settings",
            "settings": state.settings,
            "programs": {name: find_program(name) for name in PROGRAMS},
            "providers": backend_statuses(state),
            "narration": narration(request),
            "images": images(request),
            "video": video(request),
            "installing": installing(request),
            "saved": saved,
            "error": error,
        },
        status_code=status,
    )


@router.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request, saved: str | None = Query(default=None, max_length=40)
) -> HTMLResponse:
    return _page(request, saved=saved if saved in ("narration", "images", "video") else "")


@router.post("/settings/narration")
def save(
    request: Request,
    provider: Annotated[str, Form()] = "",
    voice: Annotated[str, Form()] = "",
) -> Response:
    state = request.app.state
    current = narration(request)
    if not current.installed:
        return _page(
            request, error="mnp-produce is not installed, so nothing was saved.", status=409
        )
    if not current.providers:
        return _page(
            request,
            error=(
                "mnp-produce cannot read the production settings as they stand, so nothing "
                f"was saved: {current.problem}. Fix produce.yaml in the workspace by hand."
            ),
            status=422,
        )
    names = [str(p.get("name")) for p in current.providers]
    if provider not in names:
        return _page(
            request,
            error=f"Choose one of {', '.join(names)}; nothing was saved.",
            status=422,
        )
    if voice and current.voices and voice not in current.voices:
        return _page(
            request, error="That is not one of Kokoro's voices; nothing was saved.", status=422
        )
    try:
        save_narration(
            state.settings.workspace,
            state.produce_cli,
            provider=provider,
            voice=voice if provider == "kokoro" else None,
        )
    except SettingsRefused as exc:
        return _page(
            request, error=f"mnp-produce refused it, so nothing was saved: {exc}", status=422
        )
    return RedirectResponse("/settings?saved=narration", status_code=303)


@router.post("/settings/images")
def save_image_settings(
    request: Request,
    provider: Annotated[str, Form()] = "",
    checkpoint: Annotated[str | None, Form()] = None,
    base_url: Annotated[str | None, Form()] = None,
) -> Response:
    state = request.app.state
    current = images(request)
    if not current.installed:
        return _page(
            request, error="mnp-produce is not installed, so nothing was saved.", status=409
        )
    if not current.providers:
        return _page(
            request,
            error=(
                "mnp-produce cannot read the production settings as they stand, so nothing "
                f"was saved: {current.problem}. Fix produce.yaml in the workspace by hand."
            ),
            status=422,
        )
    names = [str(p.get("name")) for p in current.providers]
    if provider not in names:
        return _page(
            request,
            error=f"Choose one of {', '.join(names)}; nothing was saved.",
            status=422,
        )
    checkpoint = checkpoint.strip() if checkpoint is not None else None
    base_url = (base_url or "").strip() or None
    if any(value and len(value) > MAX_FIELD for value in (checkpoint, base_url)):
        return _page(request, error="That is too long; nothing was saved.", status=422)
    if any(value and any(c in value for c in "\r\n\0") for value in (checkpoint, base_url)):
        return _page(request, error="That is not one line; nothing was saved.", status=422)
    try:
        save_images(
            state.settings.workspace,
            state.produce_cli,
            provider=provider,
            checkpoint=checkpoint,
            base_url=base_url,
        )
    except SettingsRefused as exc:
        return _page(
            request, error=f"mnp-produce refused it, so nothing was saved: {exc}", status=422
        )
    return RedirectResponse("/settings?saved=images", status_code=303)


@router.post("/settings/video")
def save_video_settings(
    request: Request,
    sent: Annotated[str, Form()] = "",
    burn_subs: Annotated[str, Form()] = "",
    motion: Annotated[str, Form()] = "",
) -> Response:
    """The two switches. A browser sends an unticked box as nothing at all,
    so the form says it was sent (`sent`), and a box not sent is off."""
    state = request.app.state
    current = video(request)
    if not current.installed:
        return _page(
            request, error="mnp-produce is not installed, so nothing was saved.", status=409
        )
    if current.problem:
        return _page(
            request,
            error=f"mnp-produce cannot say how it makes video, so nothing was saved: "
            f"{current.problem}.",
            status=422,
        )
    if sent != "video":
        return _page(
            request, error="That form was not the Video panel's; nothing was saved.", status=422
        )
    try:
        save_settings(
            state.settings.workspace,
            state.produce_cli,
            {"chapters.burn_subs": burn_subs == "on", "motion.enabled": motion == "on"},
        )
    except SettingsRefused as exc:
        return _page(
            request, error=f"mnp-produce refused it, so nothing was saved: {exc}", status=422
        )
    return RedirectResponse("/settings?saved=video", status_code=303)


@router.post("/settings/install")
def start_install(
    request: Request,
    provider: Annotated[str, Form(max_length=40)] = "",
) -> Response:
    """Run the install mnp-produce names for `provider` as a job."""
    state = request.app.state
    cli: ProduceCLI = state.produce_cli
    if not cli.installed:
        return _page(
            request, error="mnp-produce is not installed, so nothing was started.", status=409
        )
    given = config_args(state.settings.workspace)
    try:
        found, _ = cli.run(["providers", "--json", *given])
    except ProduceCLIError as exc:
        return _page(
            request,
            error=f"mnp-produce could not say what it can install: {exc.detail or exc.error}",
            status=422,
        )
    entry = next(
        (
            p
            for kind in ("tts", "image")
            for p in found.get(kind, {}).get("providers", [])
            if p.get("name") == provider
        ),
        None,
    )
    command = entry.get("install") if entry else None
    if not entry or entry.get("ready") or command not in INSTALL_COMMANDS:
        return _page(
            request,
            error=f"There is nothing to install for {provider or 'that'}; nothing was started.",
            status=422,
        )
    running = installing(request).get(command)
    if running:
        return RedirectResponse(f"/runs/{running}", status_code=303)
    pinned = pinned_settings(state.settings.workspace)
    args = [command, "--log-json", *(["--config", str(pinned)] if pinned else [])]
    try:
        job = state.supervisor.submit(
            command,
            args,
            bundle=None,
            request={"provider": provider},
            program=cli.program,
        )
    except (Conflict, BundleHeld, ProgramMissing) as exc:
        return _page(request, error=f"Nothing was started: {exc}", status=409)
    return RedirectResponse(f"/runs/{job.run_id}", status_code=303)
