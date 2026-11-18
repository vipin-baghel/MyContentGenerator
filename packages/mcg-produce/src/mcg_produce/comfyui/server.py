"""ComfyUI at C:\\AI: reused when running, started when not. PRD 7.1.

1. If something answers at `comfyui.base_url`, it is reused and never
   stopped — MyManhuaGenerator's managed server, or the operator's own.
2. Otherwise, with `autostart`, the portable install at
   `<local_ai_dir>\\comfyui\\ComfyUI_windows_portable` is started with its
   own embedded Python, output to this project's `.mcg/comfyui.log` (never a
   log inside C:\\AI), and asked `/system_stats` until it answers.
3. A server this process started is stopped (its whole process tree) when
   `stop()` is called, at the end of a run.

Ported from MyManhuaGenerator's `comfyui_setup.ManagedServer`, without the
installer: this project never installs or updates ComfyUI.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

import httpx

from mcg_core.config import Config, comfyui_dir
from mcg_core.infra.errors import DependencyError


def is_local(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1") or host.startswith("127.")


def python_of(root: Path) -> Path:
    return root / "python_embeded" / "python.exe"


def install_problem(root: Path) -> str | None:
    """Why `root` is not a usable portable ComfyUI, or None."""
    if not root.is_dir():
        return f"no ComfyUI at {root}"
    if not python_of(root).is_file():
        return f"{root} has no python_embeded\\python.exe"
    if not (root / "ComfyUI" / "main.py").is_file():
        return f"{root} has no ComfyUI\\main.py"
    return None


class ManagedServer:
    def __init__(self, config: Config, workspace: Path | None = None) -> None:
        self.config = config
        self.root = comfyui_dir(config)
        self.workspace = workspace or Path(config.paths.workspace)
        self.process: subprocess.Popen | None = None
        self._lock = threading.Lock()

    @property
    def base_url(self) -> str:
        return self.config.comfyui.base_url.rstrip("/")

    @property
    def log_path(self) -> Path:
        return self.workspace / "comfyui.log"

    def answers(self, client: httpx.Client | None = None) -> bool:
        try:
            getter = client.get if client else httpx.get
            response = getter(self.base_url + "/system_stats", timeout=5.0)
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    def ensure(
        self, client: httpx.Client | None = None, sleep: Callable[[float], None] = time.sleep
    ) -> str:
        """Make sure a server answers. Returns `reused` or `started`."""
        if self.answers(client):
            return "reused"
        block = self.config.comfyui
        if not block.autostart:
            raise DependencyError(
                f"ComfyUI is not answering at {self.base_url} and comfyui.autostart is off: "
                f"start it ({self.root / 'run_nvidia_gpu.bat'}) and try again"
            )
        if not is_local(block.base_url):
            raise DependencyError(
                f"ComfyUI is not answering at {self.base_url}, which is not this machine, so "
                "it cannot be started from here"
            )
        problem = install_problem(self.root)
        if problem:
            raise DependencyError(
                f"ComfyUI is not answering at {self.base_url}, and it cannot be started: "
                f"{problem}. Set paths.comfyui_dir (this project never installs ComfyUI)."
            )
        self.start(lambda: self.answers(client), sleep)
        return "started"

    def start(self, ask: Callable[[], bool], sleep: Callable[[float], None]) -> None:
        with self._lock:
            if self.process is not None and self.process.poll() is None:
                return
            url = urlparse(self.config.comfyui.base_url)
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
                *self.config.comfyui.launch_args,
            ]
            self.workspace.mkdir(parents=True, exist_ok=True)
            flags = 0
            if sys.platform == "win32":
                flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            with self.log_path.open("ab") as log:
                self.process = subprocess.Popen(
                    argv,
                    cwd=self.root,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    creationflags=flags,
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                )
        deadline = int(self.config.comfyui.start_timeout_s)
        for _ in range(deadline):
            if ask():
                return
            if self.process.poll() is not None:
                code = self.process.returncode
                self.process = None
                raise DependencyError(
                    f"ComfyUI exited ({code}) while starting: see {self.log_path}"
                )
            sleep(1.0)
        self.stop()
        raise DependencyError(
            f"ComfyUI did not answer within {deadline} s of starting: see {self.log_path}"
        )

    @property
    def started_here(self) -> bool:
        return self.process is not None

    def stop(self) -> None:
        """Stop a server this process started; one found running is left."""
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
