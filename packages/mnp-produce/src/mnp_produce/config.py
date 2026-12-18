"""Production config: packaged defaults, a `--config` file, then flags.
PRD 3.3, 3.4, 3.5.

Precedence, highest first: a flag, the `--config` file, `defaults.yaml`
beside this module. Every block is a typed model that forbids unknown keys,
so `chapter_titel_cards: false` is refused with the nearest real spelling
instead of silently doing nothing; a block of `mnp-story`'s (`story`,
`originality`, `llm`, `quality`) is refused as the other program's, since
setting one here is almost always a key set on the wrong side. Values are
parsed strictly: a quoted number is a string, not a count.

Which flag sets which key is one table, `FLAG_KEYS`, so no flag can be
offered without being honoured.

Secrets never live in config. Keys and voice ids come from the environment
(`.env` included, PRD 3.1), read by the provider that needs them.
"""

from __future__ import annotations

import copy
import difflib
import hashlib
import json
from pathlib import Path
from typing import Any, Literal

import yaml
from mnp_core.infra.errors import ConfigError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from mcg_core.model_root import saved_root

DEFAULTS_FILE = Path(__file__).with_name("defaults.yaml")

#: `mnp-story`'s blocks: refused here as set on the wrong side (PRD 3).
STORY_BLOCKS = frozenset({"story", "originality", "llm", "quality"})

#: How far from 16:9 a frame may be before `--allow-non-16-9` is needed.
ASPECT_TOLERANCE = 0.001
#: The deepest Ken Burns zoom any scene may reach (PRD 3.5, 9.2).
MAX_ZOOM = 1.6


class _Block(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


# -- tts --------------------------------------------------------------------------------


class VoiceSettings(_Block):
    stability: float = Field(ge=0, le=1)
    similarity_boost: float = Field(ge=0, le=1)
    style: float = Field(ge=0, le=1)
    use_speaker_boost: bool


class ElevenLabsBlock(_Block):
    model_id: str = Field(min_length=1)
    voice_settings: VoiceSettings
    output_format: str = Field(min_length=1)
    #: What `estimate` prices a thousand characters at. The plan decides the
    #: bill; this only sizes the figure shown before a run.
    usd_per_1k_chars: float = Field(ge=0)


class KokoroBlock(_Block):
    voice: str = Field(min_length=1)
    speed: float = Field(ge=0.5, le=2.0)
    lang: str = Field(min_length=2, max_length=12)
    #: Where the model files are; empty for `kokoro/` in the machine's shared
    #: local AI folder (`MNP_LOCAL_AI_DIR`), else the user cache
    #: (`providers.tts.kokoro.default_model_dir`).
    model_dir: str


class TTSBlock(_Block):
    provider: Literal["elevenlabs", "kokoro"]
    send_context: bool
    lead_in_ms: int = Field(ge=0, le=5000)
    tail_out_ms: int = Field(ge=0, le=5000)
    elevenlabs: ElevenLabsBlock
    kokoro: KokoroBlock


# -- image ------------------------------------------------------------------------------


class ReplicateBlock(_Block):
    #: `owner/name:version` of the model an image with no reference is drawn
    #: by (every sheet, and a scene with no conditioned cast): it takes
    #: `width`, `height`, `guidance_scale`, `scheduler`.
    text_model: str = Field(min_length=3)
    #: `owner/name:version` of the model a referenced scene is drawn by: it
    #: takes the IP-Adapter inputs `image`, `scale`, and draws a square.
    reference_model: str = Field(min_length=3)
    scheduler: str = Field(min_length=1)
    #: What Replicate bills a second of the hardware these models run on. A
    #: prediction is booked at its own `metrics.predict_time` times this.
    usd_per_second: float = Field(ge=0)
    #: Seconds `estimate` assumes a prediction of each model takes (the
    #: model pages' own figures): estimate only.
    estimate_text_s: float = Field(ge=0)
    estimate_reference_s: float = Field(ge=0)
    poll_s: float = Field(gt=0, le=60)
    timeout_s: float = Field(ge=30, le=3600)


class FalBlock(_Block):
    #: fal model ids: no reference, one reference (`image_url`), and two or
    #: more (`image_urls`).
    text_endpoint: str = Field(min_length=3)
    reference_endpoint: str = Field(min_length=3)
    multi_reference_endpoint: str = Field(min_length=3)
    guidance_scale: float = Field(gt=0, le=20)
    safety_tolerance: Literal["1", "2", "3", "4", "5", "6"]
    #: fal's list prices, booked per image: it reports no cost per request.
    usd_per_image: float = Field(ge=0)
    usd_per_multi_image: float = Field(ge=0)
    poll_s: float = Field(gt=0, le=60)
    timeout_s: float = Field(ge=30, le=3600)


class ComfyUIBlock(_Block):
    base_url: str = Field(pattern=r"^https?://")
    #: A checkpoint file in ComfyUI's `models/checkpoints` (SD1.5 on a small
    #: GPU). The default is the one `comfyui-install` downloads.
    checkpoint: str
    #: Where `comfyui-install` puts its ComfyUI; empty for `comfyui/` in the
    #: machine's shared local AI folder (`MNP_LOCAL_AI_DIR`), else the user cache.
    install_dir: str
    #: Start that install when `base_url` is this machine's and nothing
    #: answers there, and stop it when the images are drawn.
    autostart: bool
    sampler: str = Field(min_length=1)
    scheduler: str = Field(min_length=1)
    #: The IPAdapter Unified Loader preset (ComfyUI_IPAdapter_plus).
    ipadapter_preset: str = Field(min_length=1)
    #: How each IPAdapterAdvanced applies its reference: `start_at` past 0
    #: leaves the first steps — where the composition forms — to the prompt,
    #: so the reference sets the face, not the pose.
    ipadapter_weight_type: str = Field(min_length=1)
    ipadapter_start_at: float = Field(ge=0, lt=1)
    ipadapter_end_at: float = Field(gt=0, le=1)
    #: The most pixels a draw is rendered at, the aspect kept and each side a
    #: multiple of 64; the result is resized to the size asked for.
    max_pixels: int = Field(ge=262144, le=4194304)
    #: The checkpoint's own conventions (its quality tags, its negative
    #: prompt), appended to every prompt it draws.
    positive_suffix: str
    negative_suffix: str
    poll_s: float = Field(gt=0, le=60)
    timeout_s: float = Field(ge=30, le=3600)


class ImageBlock(_Block):
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    width: int = Field(ge=512, le=4096)
    height: int = Field(ge=512, le=4096)
    steps: int = Field(ge=1, le=150)
    cfg_scale: float = Field(gt=0, le=30)
    seed_salt: str
    scenes_per_image: int = Field(ge=1, le=8)
    style_suffix: str
    negative_prompt: str
    replicate: ReplicateBlock
    fal: FalBlock
    comfyui: ComfyUIBlock


class SheetBlock(_Block):
    width: int = Field(ge=512, le=4096)
    height: int = Field(ge=512, le=4096)
    steps: int = Field(ge=1, le=150)
    cfg_scale: float = Field(gt=0, le=30)
    #: A sheet's style words, in place of the scenes' `image.style_suffix`
    #: (which asks for cinematic 16:9 composition) and the story's setting.
    style: str


class ConditioningBlock(_Block):
    ip_adapter_model: str = Field(min_length=1)
    weight: float = Field(ge=0, le=1)
    weight_multi_character: float = Field(ge=0, le=1)
    max_refs_per_scene: int = Field(ge=0, le=4)


class QABlock(_Block):
    enabled: bool
    min_similarity: float = Field(ge=0, lt=1)
    max_retries: int = Field(ge=0, le=10)
    sample_rate: float = Field(gt=0, le=1)
    max_retry_share: float = Field(ge=0, le=1)
    on_fail: Literal["warn", "placeholder", "fail"]


View = Literal["bust", "body"]


class ViewsBlock(_Block):
    principal: list[View]
    recurring: list[View]
    minor: list[View]


class CharactersBlock(_Block):
    enabled: bool
    views: ViewsBlock
    reference_mode: Literal["ip_adapter", "seed_lock", "prompt_only"]
    sheet: SheetBlock
    conditioning: ConditioningBlock
    qa: QABlock


# -- assembly ---------------------------------------------------------------------------


class VideoBlock(_Block):
    width: int = Field(ge=320, le=7680)
    height: int = Field(ge=240, le=4320)
    fps: int = Field(ge=12, le=60)
    codec: str = Field(min_length=1)
    preset: str = Field(min_length=1)
    crf: int = Field(ge=0, le=51)
    pixel_format: str = Field(min_length=1)
    audio_codec: str = Field(min_length=1)
    audio_bitrate: str = Field(pattern=r"^[0-9]+k$")
    audio_sample_rate: int = Field(ge=8000, le=192000)


class ChaptersBlock(_Block):
    emit_standalone: bool
    merge: bool
    title_cards: bool
    title_card_s: float = Field(ge=0, le=30)
    cleanup_scene_clips: bool
    #: Burn the captions into the picture of every published chapter (PRD
    #: 9.6): the loudness pass then re-encodes the video instead of copying it.
    burn_subs: bool
    #: Caption size, in the subtitle renderer's units (a 288-line canvas
    #: scaled to the frame: 18 is about a sixteenth of its height).
    subtitle_font_size: int = Field(ge=8, le=60)


class KenBurnsBlock(_Block):
    mode: Literal["in", "out", "alternate", "random"]
    zoom_end: float = Field(gt=1.0, le=MAX_ZOOM)
    climax_zoom_multiplier: float = Field(ge=1.0, le=MAX_ZOOM)
    supersample_width: int = Field(ge=1920, le=15360)
    drift_px: int = Field(ge=0, le=400)

    @property
    def climax_zoom(self) -> float:
        """The end zoom of a climax scene: clamped to `MAX_ZOOM` (PRD 3.5)."""
        return min(self.zoom_end * self.climax_zoom_multiplier, MAX_ZOOM)


class TransitionsBlock(_Block):
    type: Literal["none", "crossfade"]
    duration_s: float = Field(ge=0, le=5)


class AudioBlock(_Block):
    loudness_target_lufs: float = Field(ge=-24, le=-9)
    true_peak_dbtp: float = Field(le=0)
    loudness_range: float = Field(gt=0, le=50)


# -- motion -----------------------------------------------------------------------------

MotionInput = str | int | float | bool


class MotionBlock(_Block):
    """AI motion clips: a few scenes' stills animated by an image-to-video
    model (fal.ai's queue), each clip played at the start of its scene and
    the scene's still moving under Ken Burns after it. Off by default: each
    clip is a paid call."""

    enabled: bool
    provider: Literal["fal"]
    #: The fal model id, and the input field its still goes in
    #: (`image_url`, or `start_image_url` for Wan).
    endpoint: str = Field(min_length=3)
    image_field: Literal["image_url", "start_image_url"]
    #: Further inputs sent as they are (resolution, frames, duration…): the
    #: endpoint's own names, since every model names them differently.
    inputs: dict[str, MotionInput]
    #: Appended to the scene's image prompt as the motion prompt.
    prompt_suffix: str
    #: Which scenes move: `climax` (emphasis climax) and/or `opener` (each
    #: chapter's first scene), at most `per_chapter` a chapter and
    #: `max_clips` a run (0: no cap).
    select: list[Literal["climax", "opener"]] = Field(min_length=1)
    per_chapter: int = Field(ge=0, le=20)
    max_clips: int = Field(ge=0, le=2000)
    #: What a clip is booked at (fal reports no cost), and what `estimate`
    #: assumes it lasts.
    usd_per_clip: float = Field(ge=0)
    clip_s: float = Field(gt=0, le=30)
    poll_s: float = Field(gt=0, le=60)
    timeout_s: float = Field(ge=30, le=3600)


# -- shared -----------------------------------------------------------------------------


class ProjectBlock(_Block):
    project_root: str = Field(min_length=1)
    slug_max_len: int = Field(ge=8, le=80)


class CostBlock(_Block):
    max_usd: float = Field(ge=0)
    confirm_above_usd: float = Field(ge=0)


class RetryBlock(_Block):
    max_attempts: int = Field(ge=1, le=10)
    initial_wait_s: float = Field(ge=0)
    max_wait_s: float = Field(ge=0)
    multiplier: float = Field(ge=1)
    jitter_s: float = Field(ge=0)


class ConcurrencyBlock(_Block):
    tts_workers: int = Field(ge=1, le=16)
    character_workers: int = Field(ge=1, le=16)
    image_workers: int = Field(ge=1, le=16)
    render_workers: int = Field(ge=1, le=32)
    qa_workers: int = Field(ge=1, le=8)


class ProduceConfig(_Block):
    tts: TTSBlock
    image: ImageBlock
    characters: CharactersBlock
    video: VideoBlock
    chapters: ChaptersBlock
    kenburns: KenBurnsBlock
    transitions: TransitionsBlock
    audio: AudioBlock
    motion: MotionBlock
    project: ProjectBlock
    cost: CostBlock
    retry: RetryBlock
    concurrency: ConcurrencyBlock
    #: Set by `--allow-non-16-9` only; never a key.
    allow_non_16_9: bool = Field(default=False, exclude=True)

    @model_validator(mode="after")
    def _ipadapter_span(self) -> ProduceConfig:
        block = self.image.comfyui
        if block.ipadapter_start_at >= block.ipadapter_end_at:
            raise ValueError("image.comfyui.ipadapter_start_at must be below ipadapter_end_at")
        return self

    @model_validator(mode="after")
    def _known_providers(self) -> ProduceConfig:
        from mnp_produce.providers.readiness import (
            IMAGE_PROVIDERS,
            PLANNED_IMAGE_PROVIDERS,
        )

        known = (*IMAGE_PROVIDERS, *PLANNED_IMAGE_PROVIDERS)
        if self.image.provider not in known:
            raise ValueError(
                f"image.provider {self.image.provider!r} is not one of {', '.join(known)}"
            )
        return self

    @model_validator(mode="after")
    def _sixteen_by_nine(self) -> ProduceConfig:
        if self.allow_non_16_9:
            return self
        ratio = self.video.width / self.video.height
        if abs(ratio - 16 / 9) > ASPECT_TOLERANCE:
            raise ValueError(
                f"video.width / video.height is {self.video.width}x{self.video.height}, "
                "not 16:9; pass --allow-non-16-9 to render it anyway"
            )
        return self

    def as_dict(self) -> dict:
        """Every key, as a file would hold it (for `config.resolved.yaml`)."""
        return self.model_dump(mode="json")


# -- flags ------------------------------------------------------------------------------

#: Each flag that sets a config key, and the key. `run`, `estimate` and
#: `validate` resolve their flags through it.
FLAG_KEYS: dict[str, str] = {
    "tts_provider": "tts.provider",
    "no_tts_context": "tts.send_context",
    "image_provider": "image.provider",
    "scenes_per_image": "image.scenes_per_image",
    "seed_salt": "image.seed_salt",
    "reference_mode": "characters.reference_mode",
    "character_weight": "characters.conditioning.weight",
    "no_characters": "characters.enabled",
    "no_consistency_qa": "characters.qa.enabled",
    "min_similarity": "characters.qa.min_similarity",
    "qa_sample_rate": "characters.qa.sample_rate",
    "no_title_cards": "chapters.title_cards",
    "no_merge": "chapters.merge",
    "burn_subs": "chapters.burn_subs",
    "motion": "motion.enabled",
    "zoom": "kenburns.zoom_end",
    "kenburns": "kenburns.mode",
    "transitions": "transitions.type",
    "max_cost": "cost.max_usd",
}

#: Flags whose presence sets their key to false (`--no-merge` is
#: `chapters.merge: false`).
NEGATING_FLAGS = frozenset(
    {"no_tts_context", "no_characters", "no_consistency_qa", "no_title_cards", "no_merge"}
)


# -- loading ----------------------------------------------------------------------------


def _read_yaml(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise ConfigError(f"config file {path} does not exist") from exc
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"config file {path} could not be read: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"config file {path} must hold a mapping of blocks")
    return data


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _set(data: dict, dotted: str, value: object) -> None:
    node = data
    *parents, leaf = dotted.split(".")
    for part in parents:
        node = node.setdefault(part, {})
    node[leaf] = value


def _keys_at(defaults: dict, loc: tuple) -> list[str]:
    node: Any = defaults
    for part in loc:
        if not isinstance(node, dict) or part not in node:
            return []
        node = node[part]
    return list(node) if isinstance(node, dict) else []


def _problems(exc: ValidationError, defaults: dict) -> list[str]:
    found = []
    for error in exc.errors():
        loc = tuple(str(p) for p in error.get("loc", ()))
        where = ".".join(loc) or "config"
        if error.get("type") == "extra_forbidden":
            known = _keys_at(defaults, loc[:-1])
            near = difflib.get_close_matches(loc[-1], known, n=1)
            hint = f" (did you mean {'.'.join((*loc[:-1], near[0]))}?)" if near else ""
            found.append(f"{where}: not a production setting{hint}")
            continue
        got = error.get("input")
        shown = f" (got {got!r})" if isinstance(got, (str, int, float, bool)) else ""
        found.append(f"{where}: {error.get('msg', 'invalid')}{shown}")
    return found


def load_config(
    path: Path | None = None,
    *,
    flags: dict[str, object] | None = None,
    allow_non_16_9: bool = False,
) -> ProduceConfig:
    """The effective production config.

    `flags` maps a `FLAG_KEYS` name to its value; one left at None is not
    given. Every problem in the file is named at once, as `block.key`.
    """
    defaults = _read_yaml(DEFAULTS_FILE)
    data = copy.deepcopy(defaults)
    if path is not None:
        given = _read_yaml(Path(path))
        wrong_side = sorted(STORY_BLOCKS & set(given))
        if wrong_side:
            raise ConfigError(
                f"{path}: {', '.join(wrong_side)} "
                f"{'is' if len(wrong_side) == 1 else 'are'} mnp-story's, not production's: "
                "set it in the story's preset (mnp-story --config), not here"
            )
        unknown = sorted(set(given) - set(defaults))
        if unknown:
            hints = []
            for block in unknown:
                near = difflib.get_close_matches(block, list(defaults), n=1)
                hints.append(f"{block}{f' (did you mean {near[0]}?)' if near else ''}")
            raise ConfigError(f"{path}: unknown block {', '.join(hints)}")
        data = _merge(defaults, given)
    for name, value in (flags or {}).items():
        if value is None or (value is False and name in NEGATING_FLAGS):
            continue
        key = FLAG_KEYS[name]
        _set(data, key, False if name in NEGATING_FLAGS else value)
    data["allow_non_16_9"] = allow_non_16_9
    try:
        config = ProduceConfig.model_validate(data)
        if saved_root():
            config.image.comfyui.install_dir = ""
            config.tts.kokoro.model_dir = ""
        return config
    except ValidationError as exc:
        source = f"{path}: " if path is not None else ""
        raise ConfigError(source + "; ".join(_problems(exc, defaults))) from exc


# -- what a change invalidates (PRD 10.4) ------------------------------------------------


def _digest(payload: object) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


#: How a prompt is built from the bundle (`images.scene_prompt`,
#: `sheet_prompt`): part of the `image` hash, so a change to those rules
#: redraws what they drew. 2: sheets without the setting, referenced
#: characters by their cue, weighted emphasis where read.
IMAGE_PROMPT_RULES = 2

#: A provider block's keys that change how an image is fetched, not what is
#: drawn: no image is remade for them.
UNHASHED_IMAGE_KEYS = frozenset({"poll_s", "timeout_s", "base_url", "install_dir", "autostart"})


def config_hashes(config: ProduceConfig, *, voice_id: str = "") -> dict[str, str]:
    """One hash per group of settings whose change invalidates the same work
    (PRD 10.4's config table): `tts` all audio, `image` every sheet and
    scene image, `conditioning` the ref-conditioned scene images, `clips`
    the clips and chapter renders, `audio` the loudness pass. QA settings
    invalidate nothing, so they are in no group."""
    c = config
    tts_block = getattr(c.tts, c.tts.provider).model_dump(mode="json")
    tts_block.pop("usd_per_1k_chars", None)
    provider_block = getattr(c.image, c.image.provider, None)
    image_block = provider_block.model_dump(mode="json") if provider_block else {}
    for key in list(image_block):
        if key.startswith(("usd_", "estimate_")) or key in UNHASHED_IMAGE_KEYS:
            del image_block[key]
    return {
        "tts": _digest(
            {
                "provider": c.tts.provider,
                "block": tts_block,
                "send_context": c.tts.send_context,
                "voice_id": voice_id,
            }
        ),
        "image": _digest(
            {
                "provider": c.image.provider,
                # Only a provider with a block of its own: the placeholder's
                # hash, and every project drawn with it, stays as it was.
                **({"block": image_block} if image_block else {}),
                "model": c.image.model,
                "size": [c.image.width, c.image.height],
                "steps": c.image.steps,
                "cfg_scale": c.image.cfg_scale,
                "seed_salt": c.image.seed_salt,
                "style_suffix": c.image.style_suffix,
                "negative_prompt": c.image.negative_prompt,
                "prompt_rules": IMAGE_PROMPT_RULES,
                "sheet": c.characters.sheet.model_dump(mode="json"),
                "views": c.characters.views.model_dump(mode="json"),
            }
        ),
        "conditioning": _digest(
            {
                "enabled": c.characters.enabled,
                "reference_mode": c.characters.reference_mode,
                "conditioning": c.characters.conditioning.model_dump(mode="json"),
            }
        ),
        "clips": _digest(
            {
                "kenburns": c.kenburns.model_dump(mode="json"),
                "video": c.video.model_dump(mode="json"),
                "transitions": c.transitions.model_dump(mode="json"),
                "title_cards": c.chapters.title_cards,
                "title_card_s": c.chapters.title_card_s,
                "lead_in_ms": c.tts.lead_in_ms,
                "tail_out_ms": c.tts.tail_out_ms,
            }
        ),
        "audio": _digest(c.audio.model_dump(mode="json")),
        # What a motion clip is drawn by; which scenes move (`select`,
        # `per_chapter`, `max_clips`) remakes none that already moved.
        "motion": _digest(
            {
                "provider": c.motion.provider,
                "endpoint": c.motion.endpoint,
                "image_field": c.motion.image_field,
                "inputs": c.motion.inputs,
                "prompt_suffix": c.motion.prompt_suffix,
            }
        ),
    }


def resolved_yaml(config: ProduceConfig) -> str:
    """The effective config as `config.resolved.yaml` holds it. It carries no
    secret: none is ever a config key."""
    return yaml.safe_dump(config.as_dict(), sort_keys=False, allow_unicode=True)


__all__ = [
    "DEFAULTS_FILE",
    "FLAG_KEYS",
    "MAX_ZOOM",
    "STORY_BLOCKS",
    "ProduceConfig",
    "config_hashes",
    "load_config",
    "resolved_yaml",
]
