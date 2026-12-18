"""The placeholder image provider: a titled card, drawn here, for free.

Until a real image provider is chosen (the user deferred it), this lets a
whole video be produced and its assembly, timing, captions and loudness be
judged: each image is a gradient coloured from its seed, the prompt written
across it, and — when given reference sheets — their thumbnails along the
bottom edge, so reference conditioning visibly reaches every scene it should
and no other. It costs nothing and calls nothing.
"""

from __future__ import annotations

import colorsys
import textwrap
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from mnp_core.models.results import ImageResult, ImageSpec, ReferenceImage
from PIL import Image, ImageDraw, ImageFont, ImageOps

from mnp_produce.providers.image.base import check_references, register

_FONTS = (
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in _FONTS:
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)


def _colours(seed: int) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    hue = (seed % 360) / 360
    top = colorsys.hls_to_rgb(hue, 0.32, 0.45)
    bottom = colorsys.hls_to_rgb((hue + 0.08) % 1, 0.12, 0.35)
    return tuple(round(c * 255) for c in top), tuple(round(c * 255) for c in bottom)  # type: ignore[return-value]


@dataclass
class PlaceholderProvider:
    name: str = "placeholder"
    supports_reference_images: bool = True
    max_reference_images: int = 4

    def generate(
        self,
        prompt: str,
        negative: str,
        spec: ImageSpec,
        out_path: Path,
        references: Sequence[ReferenceImage] = (),
    ) -> ImageResult:
        del negative
        check_references(self, references)
        w, h = spec.width, spec.height
        top, bottom = _colours(spec.seed)
        image = Image.new("RGB", (w, h))
        draw = ImageDraw.Draw(image)
        for y in range(h):
            t = y / max(1, h - 1)
            draw.line(
                [(0, y), (w, y)],
                fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom, strict=True)),
            )
        # A soft disc so the Ken Burns move has something to move over.
        r = min(w, h) // 3
        cx = w // 2 + (spec.seed % 200) - 100
        cy = h // 2 + (spec.seed // 200 % 120) - 60
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 255, 255), width=3)
        font = _font(max(14, h // 26))
        # Inside the area a full Ken Burns zoom (1.6x) still shows.
        margin_x, margin_y = int(w * 0.2), int(h * 0.2)
        usable = w - 2 * margin_x
        lines = textwrap.wrap(prompt, width=max(16, usable // max(1, font.size // 2 + 1)))[:6]
        y = margin_y
        for line in lines:
            draw.text((margin_x, y), line, font=font, fill=(240, 240, 240))
            y += font.size + font.size // 3
        applied = []
        thumb = h // 4
        for n, ref in enumerate(references):
            try:
                with Image.open(ref.path) as sheet:
                    tile = ImageOps.fit(sheet.convert("RGB"), (thumb, thumb))
            except OSError:
                continue
            # Bottom right of the area a full zoom still shows.
            x = w - margin_x - (n + 1) * (thumb + 12)
            image.paste(tile, (x, h - margin_y - thumb))
            applied.append(ref.character_id)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(out_path, "JPEG", quality=92)
        return ImageResult(
            path=out_path,
            width=w,
            height=h,
            seed=spec.seed,
            model="placeholder",
            refs_applied=applied,
            cost_usd=0.0,
        )


@register("placeholder")
def _factory(**_: object) -> PlaceholderProvider:
    return PlaceholderProvider()


__all__ = ["PlaceholderProvider"]
