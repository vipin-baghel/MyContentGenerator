"""The Ken Burns move of a scene clip. PRD 9.2.

    scale (supersampled) → crop to 16:9 → zoompan → setsar → format

Supersampling to `kenburns.supersample_width` before `zoompan` is required:
`zoompan` computes its crop in whole pixels, and at output resolution that
quantisation shows as stepping on a slow zoom. The image is cropped to the
output's aspect first, so a 1344x768 render is never stretched.

`alternate` (the default) zooms odd scenes in and even scenes out; `random`
picks by the scene's seed. A scene with `emphasis: climax` goes deeper
(`zoom_end * climax_zoom_multiplier`, at most 1.6). Each scene drifts by a
vector derived from its seed, so four hours of moves are not one identical
push, and the same bundle always moves the same way.

A held image (`image.scenes_per_image > 1`) continues one move across its
scenes: each scene renders its slice of the frames (`offset`, `total`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from mnp_produce.config import ProduceConfig


@dataclass(frozen=True)
class Move:
    zoom_start: float
    zoom_end: float
    #: Drift over the whole move, in output pixels.
    dx: float
    dy: float


def frames_for(seconds: float, fps: int) -> int:
    """Whole frames covering `seconds`, rounded up (PRD 9.2: frame-aligned clips
    keep 960 concatenations from drifting)."""
    return max(1, math.ceil(round(seconds * fps, 6)))


def move_for(position: int, seed: int, *, climax: bool, config: ProduceConfig) -> Move:
    """The move of the scene at `position` (1-based, in its chapter)."""
    kb = config.kenburns
    deep = kb.climax_zoom if climax else kb.zoom_end
    mode = kb.mode
    if mode == "alternate":
        zoom_in = position % 2 == 1
    elif mode == "random":
        zoom_in = seed & 1 == 0
    else:
        zoom_in = mode == "in"
    angle = (seed >> 1) % 360 * math.pi / 180
    reach = kb.drift_px * (0.5 + ((seed >> 10) % 1000) / 2000)
    start, end = (1.0, deep) if zoom_in else (deep, 1.0)
    return Move(start, end, reach * math.cos(angle), reach * math.sin(angle))


def _num(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def video_filter(
    move: Move,
    *,
    frames: int,
    config: ProduceConfig,
    offset: int = 0,
    total: int | None = None,
) -> str:
    """The `-filter_complex` video chain for one clip of `frames` frames,
    slice `offset` of a move `total` frames long (the clip's own by default)."""
    v = config.video
    kb = config.kenburns
    total = total or frames
    sw = kb.supersample_width - kb.supersample_width % 2
    sh = round(sw * v.height / v.width)
    sh -= sh % 2
    scale = sw / v.width
    span = max(1, total - 1)
    progress = f"(on+{offset})/{span}"
    z = f"{_num(move.zoom_start)}+({_num(move.zoom_end - move.zoom_start)})*{progress}"
    dx = _num(move.dx * scale)
    dy = _num(move.dy * scale)
    # Centred, drifting from -d/2 to +d/2 over the move, kept inside the frame.
    x = f"max(0,min(iw-iw/zoom,(iw-iw/zoom)/2+{dx}*({progress}-0.5)))"
    y = f"max(0,min(ih-ih/zoom,(ih-ih/zoom)/2+{dy}*({progress}-0.5)))"
    return (
        f"scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={sw}:{sh},"
        f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={v.width}x{v.height}:fps={v.fps},"
        f"setsar=1,format={v.pixel_format}"
    )


__all__ = ["Move", "frames_for", "move_for", "video_filter"]
