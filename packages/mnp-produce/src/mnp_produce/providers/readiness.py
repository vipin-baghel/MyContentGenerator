"""Which TTS and image providers can be used on this machine, and what each
bills — free, with no network call (PRD 11.3 `validate`, 12.7 item 18).

A provider is *ready* when what it needs locally is present: a key and a
voice for ElevenLabs, the `[kokoro]` extra for Kokoro, Pillow for the
placeholder images, a token for Replicate and fal, a checkpoint named for
ComfyUI. Whether a key is accepted or a plan has characters left is known only
once asked: the run asks. The one exception is a ComfyUI at this machine's
own address with no managed install: whether a server answers there is asked
(`/system_stats`, half a second), since a server already running is ready.

A provider that one of mnp-produce's own commands can make ready says which
(`install`, with `install_note`: what it downloads) — Kokoro's model
(`kokoro-download`) and a managed ComfyUI (`comfyui-install`) — so a screen
offers that command, never a copy of it.
"""

from __future__ import annotations

import importlib.util
import os
from dataclasses import asdict, dataclass

#: Every TTS provider production knows, in the order a screen offers them.
TTS_PROVIDERS = ("elevenlabs", "kokoro")
#: Every image provider built, in the order a screen offers them.
#: `placeholder` draws a titled card, free, so a whole video can be produced
#: and tested before a paid or local one is set up.
IMAGE_PROVIDERS = ("placeholder", "replicate", "fal", "comfyui", "manual")
#: Image providers the PRD names that are not built yet.
PLANNED_IMAGE_PROVIDERS = ("novita",)

#: How many reference sheets each image provider can condition one scene on:
#: Replicate's IP-Adapter model takes one image, fal's Kontext max/multi and
#: ComfyUI's chained IPAdapter nodes several, the placeholder composites four.
MAX_REFERENCES = {"placeholder": 4, "replicate": 1, "fal": 4, "comfyui": 4, "manual": 4}

#: The environment variable each paid image provider reads its key from.
IMAGE_KEYS = {"replicate": "REPLICATE_API_TOKEN", "fal": "FAL_KEY"}

LABELS = {
    "elevenlabs": "ElevenLabs",
    "kokoro": "Kokoro (local)",
    "placeholder": "Placeholder cards",
    "replicate": "Replicate (SDXL + IP-Adapter)",
    "fal": "fal.ai (FLUX Kontext)",
    "comfyui": "ComfyUI (local)",
    "manual": "Manual (Google Flow or any image tool)",
}
BILLS = {
    "elevenlabs": "per character, to your ElevenLabs plan (ELEVENLABS_API_KEY)",
    "kokoro": "nothing: it runs on this machine",
    "placeholder": "nothing: it draws a titled card on this machine",
    "replicate": "per second of GPU time, to your Replicate account (REPLICATE_API_TOKEN)",
    "fal": "per image, to your fal.ai account (FAL_KEY)",
    "comfyui": "nothing: it draws on your own ComfyUI server",
    "manual": "nothing here: you make each image in your own tool and drop it in the inbox",
}


@dataclass(frozen=True)
class Readiness:
    name: str
    label: str
    bills: str
    ready: bool
    detail: str
    #: The mnp-produce command that makes it ready, when one does.
    install: str | None = None
    install_note: str = ""
    #: What a button running `install` says.
    install_label: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _installed(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _answers(base_url: str) -> bool:
    """Whether a ComfyUI answers at `base_url` (this machine's), within half a
    second."""
    import httpx

    try:
        response = httpx.get(base_url.rstrip("/") + "/system_stats", timeout=0.5)
    except httpx.HTTPError:
        return False
    return response.status_code == 200


def voice_id(given: str | None = None) -> str:
    """The ElevenLabs voice: `--voice-id`, else `ELEVENLABS_VOICE_ID`."""
    return (given or os.environ.get("ELEVENLABS_VOICE_ID", "")).strip()


def tts_readiness(name: str, *, voice: str | None = None, config=None) -> Readiness:
    if name == "elevenlabs":
        missing = []
        if not os.environ.get("ELEVENLABS_API_KEY", "").strip():
            missing.append("ELEVENLABS_API_KEY")
        if not voice_id(voice):
            missing.append("ELEVENLABS_VOICE_ID (or --voice-id)")
        detail = (
            f"{' and '.join(missing)} not set: add them to .env or the environment"
            if missing
            else "a key and a voice are set; the key is checked at the first call"
        )
        return Readiness(name, LABELS[name], BILLS[name], not missing, detail)
    if name == "kokoro":
        if not (_installed("kokoro_onnx") and _installed("soundfile")):
            return Readiness(
                name,
                LABELS[name],
                BILLS[name],
                False,
                "not installed: pip install 'mnp-produce[kokoro]'",
            )
        from mnp_produce.config import load_config
        from mnp_produce.providers.tts.kokoro import missing_files, model_dir

        directory = model_dir(config or load_config())
        missing = missing_files(directory)
        if missing:
            return Readiness(
                name,
                LABELS[name],
                BILLS[name],
                False,
                f"its model files are not downloaded ({', '.join(missing)}): run "
                "`mnp-produce kokoro-download`",
                install="kokoro-download",
                install_note="downloads Kokoro's model, about 340 MB, once",
                install_label="Download Kokoro's model",
            )
        return Readiness(
            name, LABELS[name], BILLS[name], True, f"installed; model in {directory}"
        )
    return Readiness(name, name, "", False, f"no TTS provider named {name!r}")


def image_readiness(name: str, *, config=None) -> Readiness:
    if name == "placeholder":
        ok = _installed("PIL")
        detail = "Pillow is installed" if ok else "Pillow is not installed: pip install pillow"
        return Readiness(name, LABELS[name], BILLS[name], ok, detail)
    if name == "manual":
        return Readiness(
            name,
            LABELS[name],
            BILLS[name],
            True,
            "a run lists every image it needs in 03_images/inbox/REQUESTS.md and waits; "
            "the next run imports what you saved there",
        )
    if name in IMAGE_KEYS:
        key = IMAGE_KEYS[name]
        if not os.environ.get(key, "").strip():
            return Readiness(
                name,
                LABELS[name],
                BILLS[name],
                False,
                f"{key} not set: add it to .env or the environment",
            )
        return Readiness(
            name,
            LABELS[name],
            BILLS[name],
            True,
            f"{key} is set; it is checked at the first image",
        )
    if name == "comfyui":
        from mnp_produce.config import load_config
        from mnp_produce.providers.image import comfyui_setup as setup

        block = (config or load_config()).image.comfyui
        cfg = config or load_config()
        install = {
            "install": "comfyui-install",
            "install_label": "Install ComfyUI",
            "install_note": (
                f"downloads ComfyUI, its IPAdapter nodes and an SD1.5 anime checkpoint: "
                f"about {setup.DOWNLOAD_GB:g} GB, some {setup.DISK_GB - 2:.0f} GB on disk; "
                "Windows with an NVIDIA GPU"
            ),
        }
        if not block.checkpoint.strip():
            return Readiness(
                name,
                LABELS[name],
                BILLS[name],
                False,
                "no checkpoint chosen: set image.comfyui.checkpoint to a file in "
                "ComfyUI's models/checkpoints",
            )
        local = setup.is_local(block.base_url)
        found = setup.status(cfg)
        if local and found.comfyui:
            if block.checkpoint not in found.checkpoints:
                return Readiness(
                    name,
                    LABELS[name],
                    BILLS[name],
                    False,
                    f"checkpoint {block.checkpoint} is not in {found.root}'s "
                    f"models/checkpoints ({', '.join(found.checkpoints) or 'none'})",
                    **(install if block.checkpoint in {m.name for m in setup.MODELS} else {}),
                )
            missing = found.missing()
            started = (
                "started when a production needs it, stopped after"
                if block.autostart
                else "start it yourself (autostart is off)"
            )
            return Readiness(
                name,
                LABELS[name],
                BILLS[name],
                not missing,
                f"installed at {found.root}; {started}"
                if not missing
                else f"installed at {found.root}, but missing {', '.join(missing)}",
                **(install if missing else {}),
            )
        if local:
            if _answers(block.base_url):
                return Readiness(
                    name,
                    LABELS[name],
                    BILLS[name],
                    True,
                    f"a ComfyUI answers at {block.base_url}; checkpoint {block.checkpoint}",
                )
            return Readiness(
                name,
                LABELS[name],
                BILLS[name],
                False,
                f"not installed, and nothing answers at {block.base_url}",
                **install,
            )
        return Readiness(
            name,
            LABELS[name],
            BILLS[name],
            True,
            f"checkpoint {block.checkpoint} at {block.base_url}; the server is asked at "
            "the first image",
        )
    if name in PLANNED_IMAGE_PROVIDERS:
        return Readiness(
            name,
            name,
            "",
            False,
            f"{name} is not built yet; choose one of {', '.join(IMAGE_PROVIDERS)}",
        )
    return Readiness(name, name, "", False, f"no image provider named {name!r}")


__all__ = [
    "IMAGE_KEYS",
    "IMAGE_PROVIDERS",
    "MAX_REFERENCES",
    "PLANNED_IMAGE_PROVIDERS",
    "TTS_PROVIDERS",
    "Readiness",
    "image_readiness",
    "tts_readiness",
    "voice_id",
]
