"""Typesetting: every word the audience reads is drawn here. PRD 7.3.

Lines come from `mcg_core.layout` (the same code the text_fit gate ran), so
what was checked is what is drawn. A diffusion model never draws text.

Legibility is measured, not assumed: the background under the text block is
sampled, and if the contrast of text against it (WCAG ratio, against the
region's 90th-percentile luminance for light text, 10th for dark) is below
4.5:1, a scrim is laid under the text with rising opacity up to 0.75; if
that is still not enough the text colour flips to whichever of black or
white contrasts more.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from mcg_core import layout, text
from mcg_core.config import Config
from mcg_core.layout import Box, FittedText
from mcg_core.styles import StylePreset

MIN_CONTRAST = 4.5
SCRIM_STEPS = (0.0, 0.25, 0.4, 0.55, 0.65, 0.75)


def hex_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _linear(channel: np.ndarray) -> np.ndarray:
    c = channel / 255.0
    return np.where(c <= 0.03928, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def luminance(rgb: np.ndarray) -> np.ndarray:
    r, g, b = (_linear(rgb[..., i].astype(np.float64)) for i in range(3))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(l1: float, l2: float) -> float:
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


@dataclass
class TextReport:
    contrast: float
    scrim_opacity: float
    flipped: bool
    font_px: int
    lines: tuple[str, ...]


def region_contrast(background: Image.Image, box: Box, text_rgb: tuple[int, int, int]) -> float:
    crop = np.asarray(
        background.convert("RGB").crop((box.x, box.y, box.x + box.w, box.y + box.h))
    )
    lum = luminance(crop).ravel()
    text_lum = float(luminance(np.array([[text_rgb]], dtype=np.uint8))[0, 0])
    # Light text fails against the brightest patches; dark text the darkest.
    worst = np.percentile(lum, 90 if text_lum > 0.5 else 10)
    return contrast(text_lum, float(worst))


def _scrim(
    size: tuple[int, int], block: Box, kind: str, color: tuple[int, int, int], opacity: float
) -> Image.Image:
    w, h = size
    alpha = Image.new("L", size, 0)
    draw = ImageDraw.Draw(alpha)
    level = int(255 * opacity)
    pad = 70
    if kind == "full":
        alpha.paste(level, (0, 0, w, h))
    elif kind == "bottom":
        top = max(block.y - pad * 2, 0)
        for y in range(top, h):
            ramp = min(1.0, (y - top) / max(pad * 2, 1))
            draw.line([(0, y), (w, y)], fill=int(level * ramp))
    elif kind == "box":
        draw.rounded_rectangle(
            (
                block.x - pad // 2,
                block.y - pad // 2,
                block.x + block.w + pad // 2,
                block.y + block.h + pad // 2,
            ),
            radius=28,
            fill=level,
        )
    else:  # radial: a soft ellipse behind the block
        draw.ellipse(
            (
                block.x - pad * 2,
                block.y - pad * 2,
                block.x + block.w + pad * 2,
                block.y + block.h + pad * 2,
            ),
            fill=level,
        )
        alpha = alpha.filter(ImageFilter.GaussianBlur(pad))
    layer = Image.new("RGBA", size, (*color, 0))
    layer.putalpha(alpha)
    return layer


def block_box(fitted: FittedText, box: Box, align: str, extra_h: int = 0) -> Box:
    """Where the fitted text block sits: centred vertically in `box`."""
    height = fitted.height + extra_h
    y = box.y + (box.h - height) // 2
    x = box.x + (box.w - fitted.width) // 2 if align == "center" else box.x
    return Box(x=x, y=y, w=fitted.width, h=height)


def draw_text_layer(
    size: tuple[int, int],
    box: Box,
    fitted: FittedText,
    *,
    style: StylePreset,
    config: Config,
    background: Image.Image | None,
    emphasis: list[str] = (),
    attribution: str | None = None,
    align: str | None = None,
    visible_lines: int | None = None,
) -> tuple[Image.Image, TextReport]:
    """A transparent layer with the text (and its scrim) drawn on it.

    `visible_lines` draws only the first N lines (the reel's line-by-line
    reveal) while keeping the block where the whole text puts it.
    """
    align = align or style.type.align
    text_rgb = hex_rgb(style.palette.text)
    accent_rgb = hex_rgb(style.palette.accent)
    scrim_rgb = hex_rgb(style.palette.scrim)
    font = layout.load_font(fitted.font_path, fitted.font_px)
    attr_font = None
    attr_h = 0
    if attribution:
        attr_px = max(int(fitted.font_px * 0.5), 24)
        attr_font = layout.load_font(str(layout.font_path(config, "body")), attr_px)
        attr_h = int(attr_px * 2.0)
    block = block_box(fitted, box, align, attr_h)

    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    opacity, flipped, ratio = 0.0, False, 21.0
    if background is not None:
        for opacity in SCRIM_STEPS:
            trial = background.convert("RGBA")
            if opacity:
                trial = Image.alpha_composite(
                    trial, _scrim(size, block, style.type.scrim, scrim_rgb, opacity)
                )
            ratio = region_contrast(trial, block, text_rgb)
            if ratio >= MIN_CONTRAST:
                break
        if ratio < MIN_CONTRAST:
            light = region_contrast(trial, block, (255, 255, 255))
            dark = region_contrast(trial, block, (0, 0, 0))
            text_rgb = (255, 255, 255) if light >= dark else (0, 0, 0)
            ratio, flipped = max(light, dark), True
        if opacity:
            layer = Image.alpha_composite(
                layer, _scrim(size, block, style.type.scrim, scrim_rgb, opacity)
            )

    glyphs = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(glyphs)
    wanted = {e.lower() for e in emphasis}
    lines = fitted.lines if visible_lines is None else fitted.lines[:visible_lines]
    ascent = font.getmetrics()[0]
    for i, line in enumerate(lines):
        width = fitted.line_widths[i]
        x = block.x + (fitted.width - width) // 2 if align == "center" else block.x
        y = block.y + i * fitted.line_height + (fitted.line_height - fitted.font_px) // 2
        _draw_line(draw, line, x, y, font, text_rgb, accent_rgb, wanted, ascent)
    if (
        attribution
        and attr_font is not None
        and (visible_lines is None or visible_lines >= len(fitted.lines))
    ):
        label = f"— {attribution}"
        aw = layout.text_width(attr_font, label)
        ax = block.x + (fitted.width - aw) // 2 if align == "center" else block.x
        ay = block.y + fitted.height + int(attr_h * 0.3)
        draw.text((ax, ay), label, font=attr_font, fill=(*text_rgb, 230))

    if style.type.shadow:
        alpha = glyphs.getchannel("A").filter(
            ImageFilter.GaussianBlur(max(fitted.font_px // 14, 2))
        )
        shadow = Image.new("RGBA", size, (0, 0, 0, 0))
        shadow.putalpha(alpha.point(lambda a: int(a * 0.6)))
        layer = Image.alpha_composite(layer, shadow)
    layer = Image.alpha_composite(layer, glyphs)
    return layer, TextReport(round(ratio, 2), opacity, flipped, fitted.font_px, tuple(lines))


def _draw_line(draw, line, x, y, font, color, accent, wanted, ascent) -> None:
    """One line, word by word, emphasis words in the accent colour. Words are
    placed at the widths of their prefixes, so kerning matches the measure."""
    words = line.split(" ")
    for j, word in enumerate(words):
        prefix = " ".join(words[:j]) + (" " if j else "")
        wx = x + font.getlength(prefix)
        token = text.tokens(word)
        fill = accent if token and token[0] in wanted else color
        draw.text((wx, y), word, font=font, fill=(*fill, 255))
    del ascent


def watermark_layer(
    size: tuple[int, int], config: Config, *, bottom_margin: int, side_margin: int = 60
) -> Image.Image | None:
    mark = config.brand.watermark
    if not mark.enabled or not config.brand.handle:
        return None
    font = layout.load_font(str(layout.font_path(config, "body")), 30)
    label = config.brand.handle
    w, h = size
    tw = layout.text_width(font, label)
    x = w - side_margin - tw if mark.position == "bottom_right" else (w - tw) // 2
    y = 40 if mark.position == "top_center" else h - bottom_margin - 30
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    alpha = int(255 * mark.opacity)
    draw.text((x + 2, y + 2), label, font=font, fill=(0, 0, 0, alpha // 2))
    draw.text((x, y), label, font=font, fill=(255, 255, 255, alpha))
    return layer
