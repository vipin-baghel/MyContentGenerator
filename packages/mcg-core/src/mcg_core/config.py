"""Typed configuration. PRD section 3.

Precedence, highest first: CLI flags, then the `--config` file (or
`config/mcg.yaml` in the working directory when no `--config` is given),
then the defaults below. The defaults live in code, not in a shipped file.

One schema covers both halves; each reads only its own blocks
(`mcg-content`: `llm`, `content`, `brand`; `mcg-produce`: `brand`, `paths`,
`comfyui`, `tts`, `post`, `reel`). Unknown blocks and keys are refused with
the nearest spelling suggested, and every problem is named at once.
"""

from __future__ import annotations

import difflib
import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from mcg_core.infra.errors import ConfigError
from mcg_core.model_root import saved_root

#: Searched in the working directory when no `--config` is given.
VOICE_FILE = Path(".mcg/instagram-voice.txt")
DEFAULT_CONFIG_FILE = Path("config") / "mcg.yaml"

#: Reels are always under a minute (operator decision, PRD 8.2).
REEL_HARD_CAP_S = 59.0

EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")


class _Block(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class LLMBlock(_Block):
    provider: str = "claude_cli"
    model: str = "claude-sonnet-5-5"
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    timeout_s: float = Field(300.0, gt=0)
    workers: int = Field(3, ge=1, le=8)
    max_calls: int = Field(60, ge=1)


class CaptionBlock(_Block):
    max_chars: int = Field(2200, ge=100, le=2200)
    max_hashtags: int = Field(5, ge=0, le=30)
    cta: str = "Follow {handle} for daily motivation."


class ReelContentBlock(_Block):
    target_s: float = Field(25.0, ge=15, le=55)
    framing: Literal["none", "light", "full"] = "light"
    #: am_michael at speed 0.95 measured 148 wpm (M0); a little under keeps
    #: estimates on the safe side of the 59 s cap.
    words_per_minute: float = Field(145.0, ge=90, le=220)
    max_words_on_screen: int = Field(6, ge=2, le=12)


class HistoryBlock(_Block):
    file: str = "history.jsonl"
    near_duplicate_threshold: float = Field(0.85, gt=0, le=1)


class ContentBlock(_Block):
    language: Literal["en"] = "en"
    candidates: int = Field(12, ge=1, le=50)
    formats: list[Literal["post", "reel"]] = Field(default_factory=lambda: ["post", "reel"])
    caption: CaptionBlock = Field(default_factory=CaptionBlock)
    reel: ReelContentBlock = Field(default_factory=ReelContentBlock)
    history: HistoryBlock = Field(default_factory=HistoryBlock)
    banned_phrases_file: str = ""


class WatermarkBlock(_Block):
    enabled: bool = True
    position: Literal["bottom_center", "bottom_right", "top_center"] = "bottom_center"
    opacity: float = Field(0.7, ge=0, le=1)


class FontsBlock(_Block):
    #: Paths to TTF/OTF files. Empty = the packaged default for that role.
    quote: str = ""
    body: str = ""
    accent: str = ""


class BrandBlock(_Block):
    handle: str = "@yourhandle"
    watermark: WatermarkBlock = Field(default_factory=WatermarkBlock)
    fonts: FontsBlock = Field(default_factory=FontsBlock)


class PathsBlock(_Block):
    local_ai_dir: str = ""  # empty: $MCG_LOCAL_AI_DIR, else C:\AI
    comfyui_dir: str = ""  # empty: <local_ai_dir>\comfyui\ComfyUI_windows_portable
    kokoro_dir: str = ""  # empty: <local_ai_dir>\kokoro
    workspace: str = ".mcg"


class ComfyUIBlock(_Block):
    base_url: str = "http://127.0.0.1:8188"
    autostart: bool = True
    launch_args: list[str] = Field(default_factory=list)
    workflow: str = "zimage_turbo"
    max_pixels: int = Field(1_048_576, ge=262_144, le=4_194_304)
    timeout_s: float = Field(600.0, gt=0)
    start_timeout_s: float = Field(180.0, gt=0)


class TTSBlock(_Block):
    voice: str = "am_michael"
    speed: float = Field(0.95, ge=0.5, le=2.0)
    lang: str = "en-us"
    lead_in_ms: int = Field(150, ge=0, le=2000)
    tail_out_ms: int = Field(300, ge=0, le=2000)


class PostBlock(_Block):
    size: tuple[int, int] = (1080, 1350)
    format: Literal["jpeg", "png"] = "jpeg"
    jpeg_quality: int = Field(92, ge=60, le=100)
    carousel_max_slides: int = Field(10, ge=2, le=20)
    min_font_px: int = Field(44, ge=16)
    max_font_px: int = Field(96, ge=24)


class AudioBlock(_Block):
    bitrate: str = "192k"
    sample_rate: int = 48000
    loudness_lufs: float = Field(-14.0, ge=-24, le=-9)
    true_peak_dbtp: float = Field(-1.5, le=0)


class KenBurnsBlock(_Block):
    zoom_end: float = Field(1.12, gt=1.0, le=1.5)
    drift_px: int = Field(30, ge=0, le=200)
    supersample_width: int = Field(3240, ge=1080, le=6480)


class TransitionBlock(_Block):
    type: Literal["none", "crossfade"] = "crossfade"
    duration_s: float = Field(0.3, ge=0, le=1.5)


class SafeZoneBlock(_Block):
    top: int = 250
    bottom: int = 420
    left: int = 60
    right: int = 140


class ReelBlock(_Block):
    size: tuple[int, int] = (1080, 1920)
    fps: int = Field(30, ge=24, le=60)
    crf: int = Field(20, ge=14, le=32)
    max_s: float = Field(REEL_HARD_CAP_S, ge=15, le=REEL_HARD_CAP_S)
    min_font_px: int = Field(54, ge=16)
    max_font_px: int = Field(110, ge=24)
    end_hold_s: float = Field(0.8, ge=0, le=3)
    audio: AudioBlock = Field(default_factory=AudioBlock)
    kenburns: KenBurnsBlock = Field(default_factory=KenBurnsBlock)
    transition: TransitionBlock = Field(default_factory=TransitionBlock)
    safe_zone: SafeZoneBlock = Field(default_factory=SafeZoneBlock)

    @model_validator(mode="after")
    def _text_area(self) -> ReelBlock:
        w, h = self.size
        z = self.safe_zone
        if w - z.left - z.right < 600 or h - z.top - z.bottom < 800:
            raise ValueError("reel.safe_zone must leave a text area of at least 600x800 px")
        return self


class Config(_Block):
    llm: LLMBlock = Field(default_factory=LLMBlock)
    content: ContentBlock = Field(default_factory=ContentBlock)
    brand: BrandBlock = Field(default_factory=BrandBlock)
    paths: PathsBlock = Field(default_factory=PathsBlock)
    comfyui: ComfyUIBlock = Field(default_factory=ComfyUIBlock)
    tts: TTSBlock = Field(default_factory=TTSBlock)
    post: PostBlock = Field(default_factory=PostBlock)
    reel: ReelBlock = Field(default_factory=ReelBlock)

    @model_validator(mode="after")
    def _reel_fits_cap(self) -> Config:
        if self.content.reel.target_s > self.reel.max_s - 4:
            raise ValueError(
                f"content.reel.target_s {self.content.reel.target_s:g} leaves less than 4 s "
                f"under reel.max_s {self.reel.max_s:g}"
            )
        return self


def _known_keys(model: type[BaseModel], prefix: str = "") -> list[str]:
    keys = []
    for name, field in model.model_fields.items():
        keys.append(prefix + name)
        ann = field.annotation
        if isinstance(ann, type) and issubclass(ann, BaseModel):
            keys += _known_keys(ann, f"{prefix}{name}.")
    return keys


def _describe(exc: ValidationError) -> str:
    known = _known_keys(Config)
    lines = []
    for err in exc.errors():
        where = ".".join(str(p) for p in err["loc"]) or "(file)"
        if err["type"] == "extra_forbidden":
            near = difflib.get_close_matches(where, known, n=1)
            hint = f" (did you mean {near[0]!r}?)" if near else ""
            lines.append(f"{where}: unknown key{hint}")
        else:
            got = err.get("input")
            shown = f" (got {got!r})" if not isinstance(got, dict | list) else ""
            lines.append(f"{where}: {err['msg']}{shown}")
    return "invalid configuration:\n  " + "\n  ".join(lines)


def parse_config(data: dict | None) -> Config:
    """Validate a mapping (a parsed YAML file) into a `Config`."""
    try:
        return Config.model_validate(_tuples(data or {}))
    except ValidationError as exc:
        raise ConfigError(_describe(exc)) from None


def _tuples(data: dict) -> dict:
    """YAML has no tuples: accept `[1080, 1350]` for the size fields."""
    out = {}
    for block, value in data.items():
        if isinstance(value, dict) and isinstance(value.get("size"), list):
            value = {**value, "size": tuple(value["size"])}
        out[block] = value
    return out


def load_config(path: str | Path | None = None, *, cwd: Path | None = None) -> Config:
    """The config at `path`, else `config/mcg.yaml` if present, else defaults."""
    if path is None:
        candidate = (cwd or Path.cwd()) / DEFAULT_CONFIG_FILE
        config = load_config(candidate) if candidate.is_file() else Config()
        preference = (cwd or Path.cwd()) / VOICE_FILE
        if preference.is_file():
            config.tts.voice = preference.read_text(encoding="utf8").strip() or config.tts.voice
        root = saved_root(cwd)
        if root:
            config.paths.local_ai_dir = str(root)
            config.paths.comfyui_dir = ""
            config.paths.kokoro_dir = ""
        return config
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from None
    if data is not None and not isinstance(data, dict):
        raise ConfigError(f"{path} must hold a mapping of blocks, not {type(data).__name__}")
    return parse_config(data)


def with_overrides(config: Config, overrides: dict[str, object]) -> Config:
    """`config` with dotted keys replaced (`{"llm.model": "x"}`), re-validated.

    How CLI flags take precedence over the file: through the same validation,
    so a flag is held to the same ranges as a key.
    """
    data = config.model_dump()
    for dotted, value in overrides.items():
        if value is None:
            continue
        node = data
        *parents, leaf = dotted.split(".")
        for part in parents:
            node = node[part]
        node[leaf] = value
    return parse_config(data)


def local_ai_dir(config: Config) -> Path:
    """The shared local AI folder: config, else $MCG_LOCAL_AI_DIR, else C:\\AI."""
    given = config.paths.local_ai_dir or os.environ.get("MCG_LOCAL_AI_DIR") or r"C:\AI"
    return Path(given)


def comfyui_dir(config: Config) -> Path:
    if config.paths.comfyui_dir:
        return Path(config.paths.comfyui_dir)
    return local_ai_dir(config) / "comfyui" / "ComfyUI_windows_portable"


def kokoro_dir(config: Config) -> Path:
    if config.paths.kokoro_dir:
        return Path(config.paths.kokoro_dir)
    return local_ai_dir(config) / "kokoro"
