"""Stage 2: background images. PRD 7.

Each image slot of a piece (`post.1`, `reel.b2`, …) is drawn once from its
style preset's prompt template and its seed:

* `kind: diffusion` presets go to ComfyUI (at C:\\AI, started if needed),
  through the preset's workflow or `comfyui.workflow`, at the target's
  aspect capped at `max_pixels`, then resized up with Lanczos;
* `kind: gradient` presets are drawn here with Pillow: no GPU.

Out of memory steps the size down once to 75% of the pixels, then fails the
piece (never the batch). No text is ever asked of the model: all words are
typeset later (PRD 7.2).
"""

from __future__ import annotations

import io
import logging
import random
import threading
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from mcg_core.config import Config
from mcg_core.infra.errors import ConfigError, DependencyError, ProviderError
from mcg_core.infra.hashing import canonical_json, content_hash, derive_seed
from mcg_core.models.piece import Piece
from mcg_core.styles import StylePreset
from mcg_produce.assets import AssetCache
from mcg_produce.comfyui.client import ComfyUIClient, OutOfMemory
from mcg_produce.comfyui.server import ManagedServer
from mcg_produce.comfyui.workflows import Workflow, load_workflows, missing_models
from mcg_produce.typography import hex_rgb

log = logging.getLogger(__name__)

OOM_STEP = 0.75


@dataclass(frozen=True)
class ImageSlot:
    slot: str
    subject: str
    seed: int
    size: tuple[int, int]


def image_slots(piece: Piece, config: Config) -> list[ImageSlot]:
    """Every image a piece needs, in order. Slides and beats without a
    subject reuse the one before, so they need none of their own."""
    out: list[ImageSlot] = []
    salt = piece.seed_salt

    def seeded(seed: int | None, slot: str) -> int:
        base = seed if seed is not None else derive_seed(piece.piece_id, slot)
        return derive_seed(str(base), salt) if salt else base

    if piece.post:
        for i, slide in enumerate(piece.post.slides, 1):
            if slide.image_subject:
                out.append(
                    ImageSlot(
                        f"post.{i}",
                        slide.image_subject,
                        seeded(slide.seed, f"post.{i}"),
                        tuple(piece.post.size),
                    )
                )
    if piece.reel:
        for beat in piece.reel.beats:
            if beat.image_subject:
                slot = f"reel.{beat.id}"
                out.append(
                    ImageSlot(
                        slot, beat.image_subject, seeded(beat.seed, slot), config.reel.size
                    )
                )
    return out


def image_path(piece_dir: Path, slot: str) -> Path:
    return piece_dir / "work" / "images" / f"{slot.replace('.', '_')}.png"


class ImageRenderer:
    """Draws image slots; owns the ComfyUI server for a run."""

    def __init__(self, config: Config, styles: dict[str, StylePreset]) -> None:
        self.config = config
        self.styles = styles
        self.workflows = load_workflows()
        self.server = ManagedServer(config)
        self._client: ComfyUIClient | None = None
        self._lock = threading.Lock()
        self.server_state = ""
        self.timings: list[float] = []

    # -- server ----------------------------------------------------------------

    def workflow_for(self, style: StylePreset) -> Workflow:
        wid = style.workflow or self.config.comfyui.workflow
        if wid not in self.workflows:
            raise ConfigError(f"unknown workflow {wid!r}; known: {sorted(self.workflows)}")
        return self.workflows[wid]

    def _connect(self, workflow: Workflow) -> ComfyUIClient:
        missing = missing_models(workflow, self.server.root)
        if missing:
            listed = ", ".join(str(m) for m in missing)
            raise DependencyError(
                f"workflow {workflow.id} needs model files that are not in C:\\AI: {listed}"
            )
        if self._client is None:
            self.server_state = self.server.ensure()
            self._client = ComfyUIClient(
                self.config.comfyui.base_url, self.config.comfyui.timeout_s
            )
            if "SaveImageWebsocket" not in self._client.node_types():
                raise DependencyError(
                    "this ComfyUI has no SaveImageWebsocket node "
                    "(custom_nodes/websocket_image_save.py), which keeps images out of its "
                    "output folder"
                )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
        self.server.stop()

    # -- drawing ---------------------------------------------------------------

    def key(self, piece: Piece, slot: ImageSlot) -> str:
        style = self.styles[piece.style_preset]
        if style.kind == "gradient":
            return content_hash(
                {
                    "gradient": style.palette.gradient,
                    "seed": slot.seed,
                    "size": slot.size,
                    "grain": style.motion.grain,
                }
            )
        workflow = self.workflow_for(style)
        return content_hash(
            {
                "prompt": style.render_prompt(slot.subject),
                "negative": style.negative,
                "seed": slot.seed,
                "size": slot.size,
                "workflow": workflow.id,
                "graph": content_hash(canonical_json(workflow.graph)),
                "max_pixels": self.config.comfyui.max_pixels,
            }
        )

    def draw(
        self,
        piece: Piece,
        piece_dir: Path,
        slot: ImageSlot,
        cache: AssetCache,
        *,
        force: bool = False,
    ) -> Path:
        out = image_path(piece_dir, slot.slot)
        key = self.key(piece, slot)
        if not force and cache.fresh(slot.slot, key, out):
            return out
        style = self.styles[piece.style_preset]
        if style.kind == "gradient":
            image = gradient(slot.size, style.palette.gradient, slot.seed)
        else:
            image = self._diffuse(style, slot)
        out.parent.mkdir(parents=True, exist_ok=True)
        image.save(out, "PNG")
        cache.record(slot.slot, key)
        return out

    def _diffuse(self, style: StylePreset, slot: ImageSlot) -> Image.Image:
        workflow = self.workflow_for(style)
        with self._lock:  # one GPU, one ComfyUI queue (PRD 13.1)
            client = self._connect(workflow)
            pixels = self.config.comfyui.max_pixels
            for attempt in range(2):
                width, height = workflow.render_size(*slot.size, pixels)
                graph = workflow.build(
                    prompt=style.render_prompt(slot.subject),
                    negative=style.negative,
                    seed=slot.seed,
                    width=width,
                    height=height,
                )
                try:
                    result = client.run(graph, workflow.output_node)
                    break
                except OutOfMemory:
                    if attempt:
                        raise
                    pixels = int(pixels * OOM_STEP)
                    log.warning(
                        "%s: out of GPU memory; retrying at %d pixels", slot.slot, pixels
                    )
            self.timings.append(result.seconds)
        try:
            image = Image.open(io.BytesIO(result.image)).convert("RGB")
        except OSError as exc:
            raise ProviderError(f"ComfyUI sent an image that does not decode: {exc}") from exc
        return ImageOps.fit(image, slot.size, Image.Resampling.LANCZOS)


def gradient(size: tuple[int, int], colors: list[str], seed: int) -> Image.Image:
    """A soft vertical gradient with a faint glow and grain: the `gradient`
    presets' background, drawn without a GPU."""
    w, h = size
    top, bottom = (hex_rgb(c) for c in (colors[0], colors[-1]))
    base = Image.linear_gradient("L").resize((w, h))
    image = Image.composite(Image.new("RGB", size, bottom), Image.new("RGB", size, top), base)
    rng = random.Random(seed)
    glow = Image.new("L", size, 0)
    gx, gy = int(w * rng.uniform(0.25, 0.75)), int(h * rng.uniform(0.2, 0.5))
    radius = int(min(w, h) * 0.55)
    ImageDraw.Draw(glow).ellipse((gx - radius, gy - radius, gx + radius, gy + radius), fill=70)
    glow = glow.filter(ImageFilter.GaussianBlur(radius // 2))
    image = Image.composite(Image.new("RGB", size, (255, 255, 255)), image, glow)
    noise = Image.effect_noise(size, 18).convert("RGB")
    return Image.blend(image, noise, 0.04)
