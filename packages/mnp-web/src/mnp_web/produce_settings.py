"""Production's settings, as the Settings screen keeps them. PRD 12.5 "Settings".

`<workspace>/produce.yaml` is a `mnp-produce --config` file. The Settings
screen writes the keys it offers — `tts.provider`, the active narration
provider, and `tts.kokoro.voice`; `image.provider`, the active image
provider, and ComfyUI's `image.comfyui.checkpoint` and `base_url` — and keeps
whatever else the operator put there. A save is checked by mnp-produce itself
before it replaces the file (`config --json --config <candidate>`): the web
knows the key names it offers, never what makes a production config valid.

Every production this server starts is given an unchanging copy of the file
(`presets.pin`, named by its content), so what a review priced is what runs,
however long it queues, and `argv.json` reproduces it.
"""

from __future__ import annotations

import secrets
from pathlib import Path

import yaml
from mnp_core.infra.files import write_text

from mnp_web.presets import pin
from mnp_web.producecli import ProduceCLI, ProduceCLIError

SETTINGS_FILE = "produce.yaml"


class SettingsRefused(Exception):
    """mnp-produce refused the settings: nothing was saved."""


def settings_path(workspace: Path) -> Path:
    return workspace / SETTINGS_FILE


def read_settings(workspace: Path) -> dict:
    """The file as a mapping, {} when there is none or it does not read."""
    try:
        data = yaml.safe_load(settings_path(workspace).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def save_settings(workspace: Path, cli: ProduceCLI, updates: dict[str, object]) -> None:
    """Set each dotted key of `updates` in the file, checked by mnp-produce
    before the file is replaced. A file that does not read is refused, never
    overwritten."""
    path = settings_path(workspace)
    if path.is_file():
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise SettingsRefused(
                f"{path.name} does not read ({exc}); fix or remove it by hand first"
            ) from exc
        if loaded is not None and not isinstance(loaded, dict):
            raise SettingsRefused(f"{path.name} does not hold a mapping; fix or remove it")
    data = read_settings(workspace)
    for dotted, value in updates.items():
        node = data
        *parents, leaf = dotted.split(".")
        for part in parents:
            if not isinstance(node.get(part), dict):
                node[part] = {}
            node = node[part]
        node[leaf] = value
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    workspace.mkdir(parents=True, exist_ok=True)
    candidate = workspace / f".produce-{secrets.token_hex(6)}.yaml"
    candidate.write_text(text, encoding="utf-8")
    try:
        cli.run(["config", "--json", "--config", str(candidate)])
    except ProduceCLIError as exc:
        raise SettingsRefused(exc.detail or exc.error) from exc
    finally:
        candidate.unlink(missing_ok=True)
    write_text(settings_path(workspace), text)
    cli.forget()


def save_narration(
    workspace: Path, cli: ProduceCLI, *, provider: str, voice: str | None = None
) -> None:
    """Make `provider` the active TTS provider (and `voice` Kokoro's voice)."""
    updates: dict[str, object] = {"tts.provider": provider}
    if voice:
        updates["tts.kokoro.voice"] = voice
    save_settings(workspace, cli, updates)


def save_images(
    workspace: Path,
    cli: ProduceCLI,
    *,
    provider: str,
    checkpoint: str | None = None,
    base_url: str | None = None,
) -> None:
    """Make `provider` the active image provider; ComfyUI's checkpoint and
    server address are set when given."""
    updates: dict[str, object] = {"image.provider": provider}
    if checkpoint is not None:
        updates["image.comfyui.checkpoint"] = checkpoint
    if base_url:
        updates["image.comfyui.base_url"] = base_url
    save_settings(workspace, cli, updates)


def pinned_settings(workspace: Path) -> Path | None:
    """The copy a production is given, or None when nothing was ever saved."""
    path = settings_path(workspace)
    return pin(path, workspace) if path.is_file() else None


def config_args(workspace: Path) -> list[str]:
    """`--config <pinned copy>` for a free call or a run, or nothing."""
    path = settings_path(workspace)
    return ["--config", str(path)] if path.is_file() else []


__all__ = [
    "SETTINGS_FILE",
    "SettingsRefused",
    "config_args",
    "pinned_settings",
    "read_settings",
    "save_images",
    "save_narration",
    "save_settings",
    "settings_path",
]
