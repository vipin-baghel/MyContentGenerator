"""Stage 4a: posts. PRD 8.7.

Each slide is its background (the slide's own image, or the one before it)
with its text typeset over it, the attribution under a quote, and the brand
watermark — exported as JPEG (or PNG) at the post size. Text stays inside
the central square, so the profile grid's crop never cuts it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter

from mcg_core import gates, layout
from mcg_core.config import Config
from mcg_core.infra.errors import GateError
from mcg_core.models.piece import Piece
from mcg_core.styles import StylePreset
from mcg_produce.images import image_path
from mcg_produce.typography import TextReport, draw_text_layer, watermark_layer


@dataclass
class SlideResult:
    path: Path
    report: TextReport


def slide_name(index: int, config: Config) -> str:
    return f"slide_{index:02d}.{'jpg' if config.post.format == 'jpeg' else 'png'}"


def render_post(
    piece: Piece, piece_dir: Path, style: StylePreset, config: Config
) -> list[SlideResult]:
    assert piece.post is not None
    size = tuple(piece.post.size)
    font = layout.font_path(config, style.type.font)
    out_dir = piece_dir / "post"
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("slide_*"):
        stale.unlink()
    results: list[SlideResult] = []
    background: Image.Image | None = None
    for i, slide in enumerate(piece.post.slides, 1):
        if slide.image_subject:
            background = Image.open(image_path(piece_dir, f"post.{i}")).convert("RGB")
        if background is None:
            raise GateError(f"{piece.piece_id}: slide {i} has no background to reuse")
        base = background
        if slide.role == "cta":
            base = ImageEnhance.Brightness(
                background.filter(ImageFilter.GaussianBlur(18))
            ).enhance(0.6)
        base = base.resize(size) if base.size != size else base
        box = layout.post_text_box(size, with_attribution=bool(slide.attribution))
        drawn = gates.display_text(slide.text, slide.role, style)
        fitted = layout.fit_text(
            drawn,
            font,
            box.w,
            box.h,
            max_px=config.post.max_font_px,
            min_px=config.post.min_font_px,
        )
        if fitted is None:
            raise GateError(
                f"{piece.piece_id}: slide {i} text does not fit; run mcg-content gates"
            )
        layer, report = draw_text_layer(
            size,
            box,
            fitted,
            style=style,
            config=config,
            background=base,
            emphasis=slide.layout.emphasis,
            attribution=slide.attribution,
            align=slide.layout.align,
        )
        composed = Image.alpha_composite(base.convert("RGBA"), layer)
        mark = watermark_layer(size, config, bottom_margin=(size[1] - min(size)) // 2 + 36)
        if mark is not None:
            composed = Image.alpha_composite(composed, mark)
        path = out_dir / slide_name(i, config)
        if config.post.format == "jpeg":
            composed.convert("RGB").save(
                path, "JPEG", quality=config.post.jpeg_quality, optimize=True, progressive=True
            )
        else:
            composed.convert("RGB").save(path, "PNG")
        results.append(SlideResult(path, report))
    return results
