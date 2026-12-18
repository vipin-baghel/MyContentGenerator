"""Where this machine keeps its local AI tools — the managed ComfyUI and
Kokoro's model — shared by every project that uses them.

`MNP_LOCAL_AI_DIR` (the environment, or `.env`) names one folder, and each
tool lives in its own folder inside it (`comfyui/`, `kokoro/`), so another
project, or ComfyUI's own `extra_model_paths.yaml`, can point at the same
files instead of downloading them again. It is a machine's setting, not a
production's, so it is never a config key; a tool's own key
(`image.comfyui.install_dir`, `tts.kokoro.model_dir`) still overrides it.
Unset, each tool lives in the user cache (`%LOCALAPPDATA%/mnp-produce`).
"""

from __future__ import annotations

import os
from pathlib import Path

from mcg_core.model_root import saved_root

ENV = "MNP_LOCAL_AI_DIR"


def local_ai_dir() -> Path | None:
    """The shared folder `MNP_LOCAL_AI_DIR` names, or None."""
    given = os.environ.get(ENV, "").strip()
    return saved_root() or (Path(given).expanduser() if given else None)


def user_cache() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(Path.home(), ".cache")
    return Path(base) / "mnp-produce"


def tool_dir(name: str) -> Path:
    """Where the tool `name` lives by default."""
    return (local_ai_dir() or user_cache()) / name


__all__ = ["ENV", "local_ai_dir", "tool_dir", "user_cache"]
