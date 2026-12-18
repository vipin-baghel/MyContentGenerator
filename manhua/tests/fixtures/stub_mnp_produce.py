"""A stand-in for `mnp-produce`, for the web tests. Never renders anything.

Answers the free commands in the real CLI's shapes (`schema_version` 1, an
error as `{"error", "detail", "exit_code"}`): `providers --json`, `config
--json`, `voices --json`, `run --dry-run --json`. A real `run --log-json`
writes the event stream a production writes, on stderr, makes the project's
`run.json`, and exits 0 — refusing, as the real one does, a paid run with no
terminal and no `--yes`.

    MNP_PRODUCE_STUB_LOG    a JSON-lines file each invocation is appended to
    MNP_PRODUCE_STUB_PAID   1: ElevenLabs is ready and a production costs $1.50
    MNP_PRODUCE_STUB_DELAY  seconds a real run waits before finishing
    MNP_PRODUCE_STUB_FAIL   1: a real run fails (exit 7) after starting
    MNP_PRODUCE_STUB_NO_KOKORO_MODEL  1: Kokoro's model is not downloaded yet
    MNP_PRODUCE_STUB_WAITING  1: a real run stops waiting for images (`manual`)

`kokoro-download` and `comfyui-install` under `--log-json` write an install's
events (`run.start`, `progress` in MB, `run.finish`) and exit 0, after
MNP_PRODUCE_STUB_DELAY like a run.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

VOICES = ["af_heart", "am_adam", "bf_emma"]
IMAGE_PROVIDERS = ("placeholder", "replicate", "fal", "comfyui", "manual")


def out(payload: dict, code: int = 0) -> None:
    print(json.dumps({"schema_version": 1, **payload}))
    sys.exit(code)


def error(name: str, detail: str, code: int) -> None:
    out({"error": name, "detail": detail, "exit_code": code}, code)


def option(args: list[str], *names: str) -> str | None:
    for name in names:
        if name in args[:-1]:
            return args[args.index(name) + 1]
    return None


def config(args: list[str]) -> dict:
    path = option(args, "--config")
    data = {}
    if path:
        try:
            data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            error("ConfigError", f"config file {path} could not be read: {exc}", 2)
    if "story" in data:
        error("ConfigError", f"{path}: story is mnp-story's, not production's", 2)
    tts = data.get("tts") or {}
    provider = tts.get("provider", "elevenlabs")
    if provider not in ("elevenlabs", "kokoro"):
        error(
            "ConfigError", f"{path}: tts.provider: Input should be 'elevenlabs' or 'kokoro'", 2
        )
    voice = (tts.get("kokoro") or {}).get("voice", "af_heart")
    image = data.get("image") or {}
    drawer = image.get("provider", "placeholder")
    if drawer not in IMAGE_PROVIDERS:
        error(
            "ConfigError",
            f"{path}: image.provider {drawer!r} is not one of {', '.join(IMAGE_PROVIDERS)}",
            2,
        )
    comfy = image.get("comfyui") or {}
    base_url = comfy.get("base_url", "http://127.0.0.1:8188")
    if not str(base_url).startswith(("http://", "https://")):
        error("ConfigError", f"{path}: image.comfyui.base_url: should match '^https?://'", 2)
    chapters = data.get("chapters") or {}
    motion = data.get("motion") or {}
    for block, key, value in (
        ("chapters", "burn_subs", chapters.get("burn_subs", False)),
        ("motion", "enabled", motion.get("enabled", False)),
    ):
        if not isinstance(value, bool):
            error("ConfigError", f"{path}: {block}.{key}: Input should be a valid boolean", 2)
    return {
        "tts": {"provider": provider, "kokoro": {"voice": voice}},
        "image": {
            "provider": drawer,
            "comfyui": {"checkpoint": comfy.get("checkpoint", ""), "base_url": base_url},
        },
        "chapters": {"burn_subs": chapters.get("burn_subs", False)},
        "motion": {
            "enabled": motion.get("enabled", False),
            "endpoint": "fal-ai/ltxv-13b-098-distilled/image-to-video",
            "usd_per_clip": 0.1,
            "select": ["climax"],
            "per_chapter": 1,
        },
    }


def paid_ready() -> bool:
    return os.environ.get("MNP_PRODUCE_STUB_PAID") == "1"


def kokoro_entry() -> dict:
    if os.environ.get("MNP_PRODUCE_STUB_NO_KOKORO_MODEL") == "1":
        return {
            "name": "kokoro",
            "label": "Kokoro (local)",
            "bills": "nothing: it runs on this machine",
            "ready": False,
            "detail": "its model files are not downloaded",
            "install": "kokoro-download",
            "install_label": "Download Kokoro's model",
            "install_note": "downloads Kokoro's model, about 340 MB, once",
        }
    return {
        "name": "kokoro",
        "label": "Kokoro (local)",
        "bills": "nothing: it runs on this machine",
        "ready": True,
        "detail": "installed; model in the user cache",
    }


def install(command: str, args: list[str]) -> None:
    config(args)
    if "--log-json" not in args:
        out({"installed": True})
    event("run.start", command=command, version="stub")
    stages = ["download"] if command == "kokoro-download" else ["download", "unpack", "models"]
    for stage in stages:
        event("stage", stage=stage, status="running")
        event("progress", stage=stage, detail=f"{stage} file", done=0, in_scope=100)
        time.sleep(float(os.environ.get("MNP_PRODUCE_STUB_DELAY", "0")) / len(stages))
        event("progress", stage=stage, detail=f"{stage} file", done=100, in_scope=100)
    event("run.finish", command=command, installed=True)
    sys.exit(0)


def providers(args: list[str]) -> None:
    cfg = config(args)
    out(
        {
            "tts": {
                "active": cfg["tts"]["provider"],
                "providers": [
                    {
                        "name": "elevenlabs",
                        "label": "ElevenLabs",
                        "bills": "per character, to your ElevenLabs plan (ELEVENLABS_API_KEY)",
                        "ready": paid_ready(),
                        "detail": "a key and a voice are set"
                        if paid_ready()
                        else "ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID not set",
                    },
                    kokoro_entry(),
                ],
            },
            "image": {
                "active": cfg["image"]["provider"],
                "providers": [
                    {
                        "name": "placeholder",
                        "label": "Placeholder cards",
                        "bills": "nothing",
                        "ready": True,
                        "detail": "Pillow is installed",
                        "built": True,
                    },
                    {
                        "name": "replicate",
                        "label": "Replicate (SDXL + IP-Adapter)",
                        "bills": "per second of GPU time (REPLICATE_API_TOKEN)",
                        "ready": False,
                        "detail": "REPLICATE_API_TOKEN not set",
                        "built": True,
                    },
                    {
                        "name": "fal",
                        "label": "fal.ai (FLUX Kontext)",
                        "bills": "per image (FAL_KEY)",
                        "ready": False,
                        "detail": "FAL_KEY not set",
                        "built": True,
                    },
                    {
                        "name": "comfyui",
                        "label": "ComfyUI (local)",
                        "bills": "nothing",
                        "ready": False,
                        "detail": "not installed, and nothing answers at http://127.0.0.1:8188",
                        "built": True,
                        "install": "comfyui-install",
                        "install_label": "Install ComfyUI",
                        "install_note": "downloads ComfyUI, about 6.8 GB",
                    },
                    {
                        "name": "manual",
                        "label": "Manual (Google Flow or any image tool)",
                        "bills": "nothing here: you make each image in your own tool",
                        "ready": True,
                        "detail": "a run lists the images it needs in inbox/REQUESTS.md",
                        "built": True,
                    },
                    {
                        "name": "novita",
                        "label": "novita",
                        "bills": "",
                        "ready": False,
                        "detail": "novita is not built yet",
                        "built": False,
                    },
                ],
            },
        }
    )


def dry_run(args: list[str]) -> None:
    cfg = config(args)
    story = Path(option(args, "--story") or "")
    checks = []
    bundle = story / "bundle.json"
    if not bundle.is_file():
        checks.append(
            {
                "name": "bundle",
                "ok": False,
                "fatal": True,
                "detail": f"{story}: no bundle",
                "error": "BundleError",
            }
        )
        out(
            {
                "dry_run": True,
                "project": None,
                "stages": [],
                "checks": checks,
                "estimate": None,
            },
            12,
        )
    bundle_id = json.loads(bundle.read_text(encoding="utf-8")).get("bundle_id", story.name)
    checks.append(
        {
            "name": "bundle",
            "ok": True,
            "fatal": False,
            "detail": f"{bundle_id}: ok",
            "error": None,
        }
    )
    provider = cfg["tts"]["provider"]
    tts_ok = provider == "kokoro" or paid_ready()
    checks.append(
        {
            "name": "tts",
            "ok": tts_ok,
            "fatal": not tts_ok,
            "detail": f"{provider}: {'ready' if tts_ok else 'ELEVENLABS_API_KEY not set'}",
            "error": None if tts_ok else "ConfigError",
        }
    )
    usd = 1.5 if provider == "elevenlabs" else 0.0
    project = (
        option(args, "-o", "--output", "--project")
        or f"projects/{bundle_id}_run1_20261022_0000"
    )
    estimate = {
        "tts_provider": provider,
        "image_provider": "placeholder",
        "chars": 7500,
        "scenes": 24,
        "scene_images": 24,
        "sheets": 4,
        "lines": [
            {
                "stage": "tts",
                "count": 7500,
                "unit": "characters",
                "usd": usd,
                "basis": "config" if usd else "free",
                "note": "",
            },
        ],
        "total_usd": usd,
        "seconds": {"tts": 144, "characters": 1, "images": 2, "assembly": 300},
        "total_s": 447,
        "disk_bytes": {"deliverables": 1000, "peak": 2000},
        "disk_needed_bytes": 2400,
        "measured": False,
        "duration": {
            "narration_s": 600,
            "overhead_s": 12,
            "final_s": 612,
            "target_s": 600,
            "delta": 0.02,
            "tolerance": 0.07,
            "within": True,
            "advice": "",
        },
    }
    code = 2 if not tts_ok else 0
    out(
        {
            "dry_run": True,
            "project": project,
            "stages": ["tts", "characters", "images", "assembly"],
            "checks": checks,
            "estimate": estimate,
        },
        code,
    )


def event(name: str, **fields: object) -> None:
    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "level": "INFO",
        "logger": "mnp.events",
        "message": name,
        "event": name,
        **fields,
    }
    sys.stderr.write(json.dumps(record) + "\n")
    sys.stderr.flush()


def real_run(args: list[str]) -> None:
    cfg = config(args)
    paid = cfg["tts"]["provider"] == "elevenlabs"
    if paid and "--yes" not in args:
        event("run.error", error="ConfigError", detail="pass --yes", exit_code=2)
        sys.exit(2)
    project = Path(option(args, "-o", "--output", "--project") or "projects/stub")
    if project.is_dir() and any(project.iterdir()) and "--resume" not in args:
        event(
            "run.error", error="ConfigError", detail="already holds a production", exit_code=2
        )
        sys.exit(2)
    project.mkdir(parents=True, exist_ok=True)
    (project / "run.json").write_text(json.dumps({"stub": True}), encoding="utf-8")
    event("run.start", project=str(project), stages=["tts", "characters", "images", "assembly"])
    if os.environ.get("MNP_PRODUCE_STUB_WAITING") == "1":
        requests = project / "03_images" / "inbox" / "REQUESTS.md"
        event("stage", stage="images", status="pending")
        event("run.finish", waiting_for_images=28, requests=str(requests), spent_usd=0.0)
        sys.exit(0)
    for stage in ("tts", "characters", "images", "assembly"):
        event("stage", stage=stage, status="running")
        event("progress", stage=stage, detail="started", done=0, in_scope=24, spent_usd=0.0)
        time.sleep(float(os.environ.get("MNP_PRODUCE_STUB_DELAY", "0")) / 4)
        if stage == "assembly" and os.environ.get("MNP_PRODUCE_STUB_FAIL") == "1":
            event("run.error", error="RenderError", detail="ffmpeg exited 1", exit_code=7)
            sys.exit(7)
        event("stage", stage=stage, status="done")
    event(
        "run.finish",
        final=str(project / "04_output" / "final_video.mp4"),
        published=4,
        failed_chapters=[],
        spent_usd=1.5 if paid else 0.0,
    )
    sys.exit(0)


def main() -> None:
    args = sys.argv[1:]
    log = os.environ.get("MNP_PRODUCE_STUB_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": args}) + "\n")
    command = args[0] if args else ""
    if command == "providers":
        providers(args)
    elif command == "config":
        out({"config": config(args)})
    elif command == "voices":
        out({"provider": "kokoro", "voices": VOICES})
    elif command in ("kokoro-download", "comfyui-install"):
        install(command, args)
    elif command == "run" and "--dry-run" in args:
        dry_run(args)
    elif command == "run":
        real_run(args)
    error("UsageError", f"the stub does not know {command!r}", 2)


if __name__ == "__main__":
    main()
