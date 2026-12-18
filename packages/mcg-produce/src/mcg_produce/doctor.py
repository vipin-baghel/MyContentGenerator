"""`mcg-produce doctor`: is everything production needs here? PRD 2.1.

Free: no generation and no network beyond asking a local ComfyUI whether it
is up. Every model file the workflows name is reported present or missing
at its path under C:\\AI; nothing is ever downloaded or created there.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib.util import find_spec

from mcg_core import layout
from mcg_core.config import Config, comfyui_dir, kokoro_dir
from mcg_core.infra.errors import McgError
from mcg_produce.comfyui.server import ManagedServer, install_problem
from mcg_produce.comfyui.workflows import load_workflows, missing_models
from mcg_produce.media import find_tools
from mcg_produce.tts import Voice, model_problem


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    required: bool = True


def run_checks(config: Config) -> list[Check]:
    checks: list[Check] = []
    try:
        tools = find_tools()
        checks.append(Check("ffmpeg", True, f"{tools.ffmpeg}; {tools.ffprobe}"))
    except McgError as exc:
        checks.append(Check("ffmpeg", False, str(exc)))

    root = comfyui_dir(config)
    problem = install_problem(root)
    checks.append(Check("comfyui install", problem is None, problem or str(root)))
    server = ManagedServer(config)
    up = server.answers()
    checks.append(
        Check(
            "comfyui server",
            up or config.comfyui.autostart,
            f"answering at {server.base_url}"
            if up
            else (
                f"not running; will be started from {root} when needed"
                if config.comfyui.autostart
                else "not running, and comfyui.autostart is off"
            ),
        )
    )
    workflows = load_workflows()
    for wid, workflow in sorted(workflows.items()):
        missing = missing_models(workflow, root)
        default = wid == config.comfyui.workflow
        checks.append(
            Check(
                f"workflow {wid}" + (" (default)" if default else ""),
                not missing,
                "models present" if not missing else "missing: " + ", ".join(map(str, missing)),
                required=default,
            )
        )
    if (root / "ComfyUI" / "custom_nodes" / "websocket_image_save.py").is_file():
        checks.append(Check("SaveImageWebsocket node", True, "present"))
    else:
        checks.append(
            Check(
                "SaveImageWebsocket node",
                False,
                "custom_nodes/websocket_image_save.py not found",
            )
        )

    runtime = all(find_spec(module) is not None for module in ("kokoro_onnx", "onnxruntime"))
    checks.append(
        Check(
            "Kokoro runtime",
            runtime,
            "installed"
            if runtime
            else "Narration needs kokoro-onnx and ONNX Runtime. "
            "Reinstall mcg-produce in the project's Python 3.13 environment.",
        )
    )
    directory = kokoro_dir(config)
    problem = model_problem(directory)
    checks.append(Check("kokoro model", problem is None, problem or str(directory)))
    if problem is None:
        try:
            voices = Voice(config).voices()
            ok = config.tts.voice in voices
            checks.append(
                Check(
                    "voice",
                    ok,
                    f"{config.tts.voice}" + ("" if ok else f" not among {len(voices)} voices"),
                )
            )
        except McgError as exc:
            checks.append(Check("voice", False, str(exc)))

    for role in ("quote", "body", "accent"):
        try:
            path = layout.font_path(config, role)
            layout.load_font(str(path), 40)
            checks.append(Check(f"font {role}", True, path.name))
        except McgError as exc:
            checks.append(Check(f"font {role}", False, str(exc)))
    return checks
