"""Text layout by measured font metrics. PRD 6.7 (text_fit) and 7.3.

In `mcg_core` so both halves use the same geometry without importing each
other: `mcg-content`'s text_fit gate asks whether every text block fits
before a GPU minute is spent, and `mcg-produce` draws exactly the lines this
module chose. Pure Pillow font metrics; no pixels are rendered here.

Wrapping is by measured width, balanced (minimum raggedness), with no widow
(a single word alone on the last line) where the text has three or more
words. Text is shrunk from the maximum size to the minimum until it fits;
`fit_text` returns None if it does not fit even at the minimum.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from pathlib import Path

from PIL import ImageFont

from mcg_core.config import Config
from mcg_core.infra.errors import ConfigError

#: Packaged fonts (SIL Open Font License), by role, when the brand names none.
DEFAULT_FONTS = {
    "quote": "DMSerifDisplay-Regular.ttf",
    "body": "Poppins-SemiBold.ttf",
    "accent": "Anton-Regular.ttf",
}

LINE_SPACING = 1.18
#: Margin inside a post's central square, and the square's own size.
POST_MARGIN = 96


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    w: int
    h: int


@dataclass(frozen=True)
class FittedText:
    lines: tuple[str, ...]
    font_path: str
    font_px: int
    line_height: int
    #: Widths of each line in pixels, and the block's overall size.
    line_widths: tuple[int, ...]
    width: int
    height: int


def font_path(config: Config, role: str) -> Path:
    """The font file for a role: the brand's, else the packaged default."""
    given = getattr(config.brand.fonts, role, "") if role in DEFAULT_FONTS else ""
    if given:
        path = Path(given)
        if not path.is_file():
            raise ConfigError(f"brand.fonts.{role}: font file not found: {path}")
        return path
    packaged = resources.files("mcg_core") / "data" / "fonts" / DEFAULT_FONTS[role]
    return Path(str(packaged))


@lru_cache(maxsize=256)
def load_font(path: str, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(path, size)
    except OSError as exc:
        raise ConfigError(f"cannot load font {path}: {exc}") from None


def text_width(font: ImageFont.FreeTypeFont, text: str) -> int:
    return round(font.getlength(text))


def _wrap(words: list[str], widths: list[int], space: int, max_w: int) -> list[int] | None:
    """Balanced line breaks: indices where each line starts, or None if a
    single word is wider than `max_w`. Dynamic programming over the words,
    minimising the sum of squared slack, the last line counted lightly but
    penalised heavily for holding one word when there are three or more."""
    n = len(words)
    if any(w > max_w for w in widths):
        return None
    inf = float("inf")
    cost = [inf] * (n + 1)
    cost[n] = 0.0
    nxt = [n] * (n + 1)
    for i in range(n - 1, -1, -1):
        line_w = -space
        for j in range(i, n):
            line_w += widths[j] + space
            if line_w > max_w:
                break
            slack = max_w - line_w
            if j == n - 1:
                penalty = 0.25 * slack**2
                if i == j and n >= 3:
                    penalty += (max_w**2) * 4
            else:
                penalty = float(slack**2)
            total = penalty + cost[j + 1]
            if total < cost[i]:
                cost[i] = total
                nxt[i] = j + 1
    if cost[0] == inf:
        return None
    starts, i = [], 0
    while i < n:
        starts.append(i)
        i = nxt[i]
    return starts


def wrap_at(text: str, font: ImageFont.FreeTypeFont, max_w: int) -> list[str] | None:
    words = text.split()
    if not words:
        return []
    widths = [text_width(font, w) for w in words]
    starts = _wrap(words, widths, text_width(font, " "), max_w)
    if starts is None:
        return None
    bounds = [*starts, len(words)]
    return [" ".join(words[a:b]) for a, b in itertools.pairwise(bounds)]


def fit_text(
    text: str,
    font_file: Path | str,
    box_w: int,
    box_h: int,
    *,
    max_px: int,
    min_px: int,
    step: int = 2,
    max_lines: int = 12,
) -> FittedText | None:
    """The largest size at which `text` wraps into the box, or None."""
    path = str(font_file)
    size = max_px
    while size >= min_px:
        font = load_font(path, size)
        lines = wrap_at(text, font, box_w)
        if lines is not None and len(lines) <= max_lines:
            line_h = round(size * LINE_SPACING)
            height = line_h * len(lines)
            if height <= box_h:
                widths = tuple(text_width(font, ln) for ln in lines)
                return FittedText(
                    lines=tuple(lines),
                    font_path=path,
                    font_px=size,
                    line_height=line_h,
                    line_widths=widths,
                    width=max(widths, default=0),
                    height=height,
                )
        size -= step
    return None


# -- geometry ----------------------------------------------------------------


def post_text_box(size: tuple[int, int], *, with_attribution: bool = False) -> Box:
    """The text area of a post: inside the central square, so the profile
    grid's crop never cuts it (PRD 7.3), less a margin and room for the
    watermark and, when present, an attribution line."""
    w, h = size
    square = min(w, h)
    top = (h - square) // 2
    reserve = 120 if with_attribution else 40
    return Box(
        x=POST_MARGIN,
        y=top + POST_MARGIN,
        w=w - 2 * POST_MARGIN,
        h=square - 2 * POST_MARGIN - reserve,
    )


def reel_text_box(config: Config) -> Box:
    """The text area of a reel frame: inside the safe zone, in its middle
    two-thirds, where the eye sits and Instagram's UI does not."""
    w, h = config.reel.size
    z = config.reel.safe_zone
    safe_h = h - z.top - z.bottom
    box_h = int(safe_h * 0.66)
    return Box(x=z.left, y=z.top + (safe_h - box_h) // 2, w=w - z.left - z.right, h=box_h)


def cover_text_box(config: Config) -> Box:
    """A reel cover's text: inside the central 3:4 crop the grid shows."""
    w, h = config.reel.size
    crop_h = int(w * 4 / 3)
    top = (h - crop_h) // 2
    return Box(x=90, y=top + 160, w=w - 180, h=crop_h - 320)
