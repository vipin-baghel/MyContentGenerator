"""A ComfyUI of production's own: installed once, started when a production
needs it, stopped when its images are drawn.

**Install** (`mnp-produce comfyui-install`, the web's Settings button), into
`image.comfyui.install_dir` — empty: `default_install_dir`, the `comfyui/`
folder of the machine's shared local AI folder (`MNP_LOCAL_AI_DIR`, so other
projects use the same install and models), else the user cache,
`%LOCALAPPDATA%/mnp-produce/comfyui` (`localdirs`).
Windows with an NVIDIA GPU only — it is the portable build, which carries its
own Python and PyTorch, so nothing on this machine's Python changes:

1. the latest `ComfyUI_windows_portable_nvidia.7z` from Comfy-Org/ComfyUI's
   releases (about 2 GB, its SHA-256 from the release's own metadata),
   unpacked with 7-Zip when installed, else Windows' `tar` (libarchive reads
   the archive's BCJ2 filter);
2. the ComfyUI_IPAdapter_plus nodes (`custom_nodes/`), from their repository;
3. the models the `comfyui` provider's defaults draw with, from Hugging Face,
   each checked against its published SHA-256: the SD1.5 anime checkpoint
   `image.comfyui.checkpoint` names by default (Counterfeit-V3.0, CreativeML
   OpenRAIL-M), IP-Adapter Plus Face for SD1.5, and the ViT-H image encoder
   it needs, under the name the Unified Loader looks for.

SDXL (Animagine XL 4.0 Opt) was tried as the default and put back: its
portraits were better, but, trained on tags, it lost the scenes' action
that the story's sentence prompts describe — worse than SD1.5 — at about a
minute an image on a 4 GB GPU. `SDXL_MODELS` lists its files for an operator
who sets `image.comfyui.checkpoint` to it.

About 6.8 GB is downloaded and some 9 GB ends up on disk; the archive is
deleted once unpacked. Every step is skipped when already done, and a broken
download resumes, so running it again finishes an install that stopped.

**Start and stop** (`ManagedServer`): when the provider's address is this
machine's and nothing answers there, a managed install is started —
`python_embeded/python.exe -s ComfyUI/main.py --windows-standalone-build
--disable-auto-launch --listen <host> --port <port>`, output to
`<install>/comfyui.log` — and asked `/system_stats` a counted number of times
until it answers; it is stopped (its whole process tree) when the images
stage ends.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx
from mnp_core.infra.errors import ConfigError, DependencyError
from mnp_core.infra.files import write_text

from mnp_produce.config import ProduceConfig
from mnp_produce.downloads import Remote, fetch, is_whole
from mnp_produce.localdirs import tool_dir

RELEASES = "https://api.github.com/repos/Comfy-Org/ComfyUI/releases/latest"
ASSET = "ComfyUI_windows_portable_nvidia.7z"
PORTABLE = "ComfyUI_windows_portable"
NODES = "ComfyUI_IPAdapter_plus"
NODES_ZIP = "https://github.com/cubiq/ComfyUI_IPAdapter_plus/archive/refs/heads/main.zip"
HF = "https://huggingface.co"


@dataclass(frozen=True)
class Model:
    folder: str
    name: str
    remote: Remote


#: The models the provider's defaults draw with (`defaults.yaml`'s
#: `image.comfyui`): the checkpoint, and what `PLUS FACE (portraits)` loads.
MODELS = (
    Model(
        "checkpoints",
        "Counterfeit-V3.0_fix_fp16.safetensors",
        Remote(
            f"{HF}/gsdf/Counterfeit-V3.0/resolve/main/Counterfeit-V3.0_fix_fp16.safetensors",
            2_132_651_162,
            "a54c944e4c04e9d9ca43468ef5b90ea0408bb6264829a4980de79a768df7179f",
        ),
    ),
    Model(
        "ipadapter",
        "ip-adapter-plus-face_sd15.safetensors",
        Remote(
            f"{HF}/h94/IP-Adapter/resolve/main/models/ip-adapter-plus-face_sd15.safetensors",
            98_183_288,
            "1c9edc21af6f737dc1d6e0e734190e976cfacf802d6b024b77aa3be922f7569b",
        ),
    ),
    Model(
        "clip_vision",
        # The Unified Loader finds the ViT-H encoder by this name only.
        "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors",
        Remote(
            f"{HF}/h94/IP-Adapter/resolve/main/models/image_encoder/model.safetensors",
            2_528_373_448,
            "6ca9667da1ca9e0b0f75e46bb030f7e011f44f86cbfb8d5a36590fcd7507b030",
        ),
    ),
)

#: The SDXL alternative, tried and not the default (above): Animagine XL 4.0
#: Opt (Open RAIL++-M, commercial use of outputs permitted) and the SDXL face
#: adapter; it shares the ViT-H encoder. Not installed by default.
SDXL_MODELS = (
    Model(
        "checkpoints",
        "animagine-xl-4.0-opt.safetensors",
        Remote(
            f"{HF}/cagliostrolab/animagine-xl-4.0/resolve/main/animagine-xl-4.0-opt.safetensors",
            6_938_350_040,
            "6327eca98bfb6538dd7a4edce22484a1bbc57a8cff6b11d075d40da1afb847ac",
        ),
    ),
    Model(
        "ipadapter",
        "ip-adapter-plus-face_sdxl_vit-h.safetensors",
        Remote(
            f"{HF}/h94/IP-Adapter/resolve/main/sdxl_models/"
            "ip-adapter-plus-face_sdxl_vit-h.safetensors",
            847_517_512,
            "677ad8860204f7d0bfba12d29e6c31ded9beefdf3e4bbd102518357d31a292c1",
        ),
    ),
    Model(
        "clip_vision",
        # The Unified Loader finds the ViT-H encoder by this name only.
        "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors",
        Remote(
            f"{HF}/h94/IP-Adapter/resolve/main/models/image_encoder/model.safetensors",
            2_528_373_448,
            "6ca9667da1ca9e0b0f75e46bb030f7e011f44f86cbfb8d5a36590fcd7507b030",
        ),
    ),
)
#: What an install downloads and leaves on disk, for the button and the check.
DOWNLOAD_GB = 6.8
DISK_GB = 16.0
#: How long a started server is waited for, in one-second asks.
START_POLLS = 300

Report = Callable[[str, dict], None]


def _quiet(event: str, fields: dict) -> None:
    del event, fields


def default_install_dir() -> Path:
    """`<MNP_LOCAL_AI_DIR>/comfyui`, shared by every project; else the user
    cache (`localdirs`)."""
    return tool_dir("comfyui")


def install_dir(config: ProduceConfig) -> Path:
    given = config.image.comfyui.install_dir.strip()
    return Path(given).expanduser() if given else default_install_dir()


def portable(root: Path) -> Path:
    return root / PORTABLE


def python_of(root: Path) -> Path:
    return portable(root) / "python_embeded" / "python.exe"


def models_dir(root: Path) -> Path:
    return portable(root) / "ComfyUI" / "models"


@dataclass(frozen=True)
class Status:
    root: Path
    comfyui: bool
    nodes: bool
    models: dict[str, bool]
    checkpoints: list[str]

    @property
    def installed(self) -> bool:
        return self.comfyui and self.nodes and all(self.models.values())

    def missing(self) -> list[str]:
        out = [] if self.comfyui else ["ComfyUI"]
        out += [] if self.nodes else [NODES]
        out += [name for name, ok in self.models.items() if not ok]
        return out

    def as_dict(self) -> dict:
        return {
            "root": str(self.root),
            "installed": self.installed,
            "comfyui": self.comfyui,
            "nodes": self.nodes,
            "models": self.models,
            "checkpoints": self.checkpoints,
            "missing": self.missing(),
        }


def status(config: ProduceConfig) -> Status:
    """What of a managed install is in place. Reads files only."""
    root = install_dir(config)
    models = models_dir(root)
    found = {m.name: is_whole(models / m.folder / m.name, m.remote) for m in MODELS}
    checkpoints = (
        sorted(
            p.name
            for p in (models / "checkpoints").glob("*")
            if p.suffix in (".safetensors", ".ckpt")
        )
        if (models / "checkpoints").is_dir()
        else []
    )
    return Status(
        root=root,
        comfyui=python_of(root).is_file()
        and (portable(root) / "ComfyUI" / "main.py").is_file(),
        nodes=(portable(root) / "ComfyUI" / "custom_nodes" / NODES / "__init__.py").is_file(),
        models=found,
        checkpoints=checkpoints,
    )


def is_local(base_url: str) -> bool:
    return (urlparse(base_url).hostname or "") in ("127.0.0.1", "localhost", "::1")


# -- installing --------------------------------------------------------------------------


def _has_nvidia() -> bool:
    candidates = [shutil.which("nvidia-smi"), r"C:\Windows\System32\nvidia-smi.exe"]
    return any(c and Path(c).is_file() for c in candidates)


def _free_gb(where: Path) -> float:
    probe = where
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe).free / 1024**3


def preflight(config: ProduceConfig) -> None:
    """Refuse, before anything is downloaded, what cannot be installed here."""
    if sys.platform != "win32":
        raise ConfigError(
            "the managed ComfyUI install is Windows's portable build; on this system "
            "install ComfyUI yourself and set image.comfyui.base_url"
        )
    if not _has_nvidia():
        raise ConfigError(
            "no NVIDIA GPU driver found (nvidia-smi): the managed ComfyUI install is the "
            "NVIDIA build"
        )
    root = install_dir(config)
    if not status(config).comfyui:
        free = _free_gb(root)
        if free < DISK_GB:
            raise ConfigError(
                f"about {DISK_GB:.0f} GB is needed at {root}; {free:.1f} GB is free"
            )


def latest_release(client: httpx.Client) -> tuple[str, Remote]:
    """The latest release's tag and its NVIDIA portable archive."""
    response = client.get(RELEASES, headers={"Accept": "application/vnd.github+json"})
    if response.status_code != 200:
        raise ConfigError(f"GitHub answered {response.status_code} for ComfyUI's releases")
    release = response.json()
    for asset in release.get("assets", []):
        if asset.get("name") == ASSET:
            digest = str(asset.get("digest") or "")
            return str(release.get("tag_name", "")), Remote(
                str(asset["browser_download_url"]),
                int(asset["size"]) if asset.get("size") else None,
                digest.split(":", 1)[1] if digest.startswith("sha256:") else None,
            )
    raise ConfigError(f"ComfyUI's latest release has no {ASSET}")


def _seven_zip() -> str | None:
    for candidate in (
        shutil.which("7z"),
        r"C:\Program Files\7-Zip\7z.exe",
        r"C:\Program Files (x86)\7-Zip\7z.exe",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def unpack_7z(archive: Path, into: Path) -> None:
    into.mkdir(parents=True, exist_ok=True)
    seven = _seven_zip()
    if seven is not None:
        argv = [seven, "x", str(archive), f"-o{into}", "-y", "-bso0", "-bsp0"]
    else:
        tar = shutil.which("tar") if sys.platform != "win32" else r"C:\Windows\System32\tar.exe"
        if not tar or not Path(tar).is_file():
            raise DependencyError("neither 7-Zip nor Windows' tar is here to unpack ComfyUI")
        argv = [tar, "-xf", str(archive), "-C", str(into)]
    proc = subprocess.run(argv, capture_output=True, text=True, errors="replace", check=False)
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or proc.stdout or "").strip().splitlines()[-5:])
        raise ConfigError(f"unpacking {archive.name} failed (exit {proc.returncode}): {tail}")


def install(
    config: ProduceConfig,
    *,
    report: Report = _quiet,
    client: httpx.Client | None = None,
) -> Status:
    """Install what is missing; the status after."""
    preflight(config)
    root = install_dir(config)
    root.mkdir(parents=True, exist_ok=True)
    downloads = root / ".downloads"
    own = client is None
    client = client or httpx.Client(timeout=60.0, follow_redirects=True)

    def progress_of(stage: str):
        def progress(label: str, done_mb: int, total_mb: int) -> None:
            report(
                "progress",
                {"stage": stage, "detail": label, "done": done_mb, "in_scope": total_mb},
            )

        return progress

    progress = progress_of("download")

    try:
        found = status(config)
        if not found.comfyui:
            report("stage", {"stage": "download", "status": "running"})
            tag, remote = latest_release(client)
            archive = fetch(
                remote,
                downloads / ASSET,
                label=f"ComfyUI {tag}",
                progress=progress,
                client=client,
            )
            report("stage", {"stage": "unpack", "status": "running"})
            report("progress", {"stage": "unpack", "detail": f"unpacking ComfyUI {tag}"})
            staging = Path(tempfile.mkdtemp(prefix=".unpack-", dir=root))
            try:
                unpack_7z(archive, staging)
                unpacked = staging / PORTABLE
                if not unpacked.is_dir():
                    raise ConfigError(f"{ASSET} did not hold {PORTABLE}/")
                if portable(root).exists():
                    shutil.rmtree(portable(root))
                unpacked.replace(portable(root))
            finally:
                shutil.rmtree(staging, ignore_errors=True)
            archive.unlink(missing_ok=True)
            write_text(root / "release.txt", tag + "\n")
        if not status(config).nodes:
            report("stage", {"stage": "download", "status": "running"})
            nodes_zip = fetch(
                Remote(NODES_ZIP),
                downloads / f"{NODES}.zip",
                label=NODES,
                progress=progress,
                client=client,
            )
            target = portable(root) / "ComfyUI" / "custom_nodes" / NODES
            staging = Path(tempfile.mkdtemp(prefix=".nodes-", dir=root))
            try:
                with zipfile.ZipFile(nodes_zip) as bundle:
                    bundle.extractall(staging)
                (inner,) = [p for p in staging.iterdir() if p.is_dir()]
                if target.exists():
                    shutil.rmtree(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                inner.replace(target)
            finally:
                shutil.rmtree(staging, ignore_errors=True)
            nodes_zip.unlink(missing_ok=True)
        report("stage", {"stage": "models", "status": "running"})
        for model in MODELS:
            fetch(
                model.remote,
                models_dir(root) / model.folder / model.name,
                label=model.name,
                progress=progress_of("models"),
                client=client,
            )
        shutil.rmtree(downloads, ignore_errors=True)
    finally:
        if own:
            client.close()
    return status(config)


# -- running -----------------------------------------------------------------------------


class ManagedServer:
    """A managed install started for one production's images, and stopped."""

    def __init__(self, config: ProduceConfig) -> None:
        self.config = config
        self.root = install_dir(config)
        self.process: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def available(self) -> bool:
        block = self.config.image.comfyui
        return block.autostart and is_local(block.base_url) and status(self.config).comfyui

    def start(self, ask: Callable[[], bool], sleep: Callable[[float], None]) -> None:
        """Start the server and wait (counted) until `ask()` says it answers."""
        with self._lock:
            if self.process is not None and self.process.poll() is None:
                return
            url = urlparse(self.config.image.comfyui.base_url)
            argv = [
                str(python_of(self.root)),
                "-s",
                str(Path("ComfyUI") / "main.py"),
                "--windows-standalone-build",
                "--disable-auto-launch",
                "--listen",
                url.hostname or "127.0.0.1",
                "--port",
                str(url.port or 8188),
            ]
            log = (self.root / "comfyui.log").open("ab")
            flags = 0
            if sys.platform == "win32":
                flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            self.process = subprocess.Popen(
                argv,
                cwd=portable(self.root),
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=flags,
            )
            log.close()
            for _ in range(START_POLLS):
                if ask():
                    return
                if self.process.poll() is not None:
                    raise DependencyError(
                        f"ComfyUI exited ({self.process.returncode}) while starting: see "
                        f"{self.root / 'comfyui.log'}"
                    )
                sleep(1.0)
            self.stop()
            raise DependencyError(
                f"ComfyUI did not answer within {START_POLLS} s of starting: see "
                f"{self.root / 'comfyui.log'}"
            )

    def stop(self) -> None:
        with self._lock:
            process, self.process = self.process, None
        if process is None or process.poll() is not None:
            return
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
        else:
            process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()


__all__ = [
    "DISK_GB",
    "DOWNLOAD_GB",
    "MODELS",
    "SDXL_MODELS",
    "ManagedServer",
    "Status",
    "default_install_dir",
    "install",
    "install_dir",
    "is_local",
    "latest_release",
    "preflight",
    "status",
    "unpack_7z",
]
