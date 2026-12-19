"""Style presets: one coherent visual look each. PRD 3.3, 6.6.

Packaged presets live in `mcg_core/data/styles/`; an operator adds or
overrides one by dropping `<id>.yaml` into `config/styles/` (a file there
with a packaged id replaces it). Both halves read presets: `mcg-content`
offers their ids and moods to the planner and spreads them across a batch;
`mcg-produce` fills their prompt templates and draws their type.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mcg_core.infra.errors import ConfigError

USER_STYLES_DIR = Path("config") / "styles"


class Palette(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = "#FFFFFF"
    accent: str = "#F2C14E"
    scrim: str = "#000000"
    #: Top and bottom colours, for `kind: gradient` presets.
    gradient: list[str] = Field(default_factory=lambda: ["#141E30", "#243B55"])


class TypeStyle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    font: Literal["quote", "body", "accent"] = "quote"
    case: Literal["sentence", "upper"] = "sentence"
    align: Literal["center", "left"] = "center"
    scrim: Literal["radial", "bottom", "box", "full"] = "radial"
    shadow: bool = True


class Motion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kenburns: Literal["slow_in", "slow_out", "alternate", "drift"] = "alternate"
    grain: float = Field(0.0, ge=0, le=1)
    vignette: bool = False


class StylePreset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    description: str = ""
    kind: Literal["diffusion", "gradient"] = "diffusion"
    prompt: str = "{subject}"
    negative: str = ""
    subjects_hint: str = ""
    workflow: str = ""  # empty: comfyui.workflow
    palette: Palette = Field(default_factory=Palette)
    type: TypeStyle = Field(default_factory=TypeStyle)
    motion: Motion = Field(default_factory=Motion)
    moods: list[str] = Field(default_factory=list)

    def render_prompt(self, subject: str) -> str:
        return self.prompt.replace("{subject}", subject.strip().rstrip("."))


def _parse(text: str, where: str) -> StylePreset:
    try:
        data = yaml.safe_load(text)
        return StylePreset.model_validate(data)
    except (yaml.YAMLError, ValidationError) as exc:
        raise ConfigError(f"style preset {where} is invalid: {exc}") from None


def load_styles(user_dir: Path | None = None) -> dict[str, StylePreset]:
    """Every preset by id: packaged ones, then the operator's over them."""
    styles: dict[str, StylePreset] = {}
    packaged = resources.files("mcg_core") / "data" / "styles"
    for entry in sorted(packaged.iterdir(), key=lambda e: e.name):
        if entry.name.endswith(".yaml"):
            preset = _parse(entry.read_text(encoding="utf-8"), entry.name)
            styles[preset.id] = preset
    folder = USER_STYLES_DIR if user_dir is None else user_dir
    if folder.is_dir():
        for path in sorted(folder.glob("*.yaml")):
            preset = _parse(path.read_text(encoding="utf-8-sig"), str(path))
            styles[preset.id] = preset
    return styles


def spread(
    count: int,
    eligible: list[str],
    *,
    recent: list[str] = (),
    preferred: list[str | None] = (),
) -> list[str]:
    """Assign a preset to each of `count` pieces so none repeats until every
    eligible one has been used (PRD 6.6, G7).

    `preferred[i]` is the planner's pick for piece i, honoured when it is
    still unused in the current round; presets in `recent` (the account's
    last pieces) are offered last.
    """
    if not eligible:
        raise ConfigError("no style presets are available")
    recent_set = set(recent)
    order = [s for s in eligible if s not in recent_set] + [
        s for s in eligible if s in recent_set
    ]
    out: list[str] = []
    unused = list(order)
    for i in range(count):
        if not unused:
            unused = list(order)
        want = preferred[i] if i < len(preferred) else None
        pick = want if want in unused else unused[0]
        unused.remove(pick)
        out.append(pick)
    return out
