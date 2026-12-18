"""Fixed download catalog for the bundled workflows and voice engine."""

import hashlib
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from mcg_core.config import comfyui_dir, kokoro_dir
from mcg_core.infra.errors import McgError
from mcg_produce.comfyui.workflows import load_workflows

Z = "https://huggingface.co/Comfy-Org/Z-Image-Turbo/resolve/main/split_files/"
SD = "https://huggingface.co/gsdf/Counterfeit-V3.0/resolve/main/"
VOICE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"


@dataclass(frozen=True)
class Model:
    group: str
    relative: str
    size: int
    sha: str = ""

    @property
    def url(self):
        if self.group == "zimage_turbo":
            return Z + self.relative
        return (SD if self.group == "sd15" else VOICE) + Path(self.relative).name

    def path(self, config):
        root = (
            kokoro_dir(config)
            if self.group == "kokoro"
            else comfyui_dir(config) / "ComfyUI" / "models"
        )
        return root / self.relative


CATALOG = {
    "zimage": Model(
        "zimage_turbo",
        "diffusion_models/z_image_turbo_int8_convrot.safetensors",
        6201001296,
        "be517ebd47c912a5626a588e1aeea43e6be4a43c0cdcd2b48a2a780d9f358635",
    ),
    "qwen": Model(
        "zimage_turbo",
        "text_encoders/qwen_3_4b_fp8_mixed.safetensors",
        5631994051,
        "72450b19758172c5a7273cf7de729d1c17e7f434a104a00167624cba94f68f15",
    ),
    "vae": Model(
        "zimage_turbo",
        "vae/ae.safetensors",
        335304388,
        "afc8e28272cd15db3919bacdb6918ce9c1ed22e96cb12c4d5ed0fba823529e38",
    ),
    "counterfeit": Model(
        "sd15",
        "checkpoints/Counterfeit-V3.0_fix_fp16.safetensors",
        2132651162,
        "a54c944e4c04e9d9ca43468ef5b90ea0408bb6264829a4980de79a768df7179f",
    ),
    "kokoro": Model("kokoro", "kokoro-v1.0.onnx", 325532387),
    "voices": Model("kokoro", "voices-v1.0.bin", 28214398),
}


def inventory(config):
    workflow = load_workflows().get(config.comfyui.workflow)
    images = {Path(name) for name in workflow.models} if workflow else set()
    for key, item in CATALOG.items():
        path = item.path(config)
        state = "missing"
        if path.exists():
            state = (
                "present"
                if path.is_file() and path.stat().st_size == item.size
                else "size mismatch"
            )
        yield dict(
            key=key,
            group=item.group,
            path=str(path),
            url=item.url,
            size=item.size,
            state=state,
            required=(
                "reel" in config.content.formats
                if item.group == "kokoro"
                else Path(item.relative) in images
            ),
        )


def download(config, key):
    item = CATALOG[key]
    path = item.path(config)
    temp = None
    try:
        if path.exists():
            raise McgError(f"Refusing to overwrite {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(path.parent).free < item.size:
            raise McgError(f"Insufficient disk space for {path}")
        print(f"Downloading {item.url} to {path}", flush=True)
        digest = hashlib.sha256()
        with httpx.stream("GET", item.url, follow_redirects=True, timeout=90) as response:
            response.raise_for_status()
            with tempfile.NamedTemporaryFile(
                dir=path.parent, suffix=".part", delete=False
            ) as output:
                temp = Path(output.name)
                next_update = 0.0
                for chunk in response.iter_bytes(1024 * 1024):
                    output.write(chunk)
                    digest.update(chunk)
                    if output.tell() > item.size:
                        raise McgError("Download larger than expected")
                    received = output.tell()
                    now = time.monotonic()
                    if now >= next_update or received == item.size:
                        percent = received * 100 // item.size
                        print(f"{percent}% ({received}/{item.size} bytes)", flush=True)
                        next_update = now + 0.5
                if output.tell() != item.size or (item.sha and digest.hexdigest() != item.sha):
                    raise McgError("Download failed size or SHA-256 validation")
        os.link(temp, path)
        print(f"Installed {path}")
    except httpx.HTTPError as exc:
        raise McgError(f"Download failed for {item.relative} ({type(exc).__name__})") from exc
    except OSError as exc:
        raise McgError(f"Cannot install {path}: {exc}") from exc
    finally:
        if temp:
            temp.unlink(missing_ok=True)
