"""The Ken Burns move of a reel beat. PRD 8.3. Ported from MyManhuaGenerator.

    scale (supersampled) → crop to 9:16 → zoompan → setsar → format

Supersampling to `kenburns.supersample_width` before `zoompan` is required:
`zoompan` computes its crop in whole pixels, and at output resolution that
quantisation shows as stepping on a slow zoom.

Each beat drifts by a vector derived from its seed, so a batch of reels is
not one identical push, and the same piece always moves the same way. The
style preset picks the pattern: `slow_in`, `slow_out`, `alternate` (in on
odd beats, out on even), or `drift` (barely zooms, mostly slides). The quote
beat always gets the slowest move.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from mcg_core.config import Config


@dataclass(frozen=True)
class Move:
    zoom_start: float
    zoom_end: float
    dx: float
    dy: float


def frames_for(seconds: float, fps: int) -> int:
    return max(1, math.ceil(round(seconds * fps, 6)))


def move_for(position: int, seed: int, *, pattern: str, quote: bool, config: Config) -> Move:
    kb = config.reel.kenburns
    deep = kb.zoom_end
    if quote:
        deep = 1 + (deep - 1) * 0.6
    if pattern == "drift":
        deep = 1 + (deep - 1) * 0.35
    if pattern == "slow_in":
        zoom_in = True
    elif pattern == "slow_out":
        zoom_in = False
    else:
        zoom_in = position % 2 == 1
    angle = (seed >> 1) % 360 * math.pi / 180
    reach = kb.drift_px * (0.5 + ((seed >> 10) % 1000) / 2000)
    if pattern == "drift":
        reach *= 2.5
    start, end = (1.0, deep) if zoom_in else (deep, 1.0)
    return Move(start, end, reach * math.cos(angle), reach * math.sin(angle))


def _num(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def video_filter(move: Move, *, frames: int, config: Config) -> str:
    w, h = config.reel.size
    sw = config.reel.kenburns.supersample_width
    sw -= sw % 2
    sh = round(sw * h / w)
    sh -= sh % 2
    scale = sw / w
    span = max(1, frames - 1)
    progress = f"on/{span}"
    z = f"{_num(move.zoom_start)}+({_num(move.zoom_end - move.zoom_start)})*{progress}"
    dx = _num(move.dx * scale)
    dy = _num(move.dy * scale)
    x = f"max(0,min(iw-iw/zoom,(iw-iw/zoom)/2+{dx}*({progress}-0.5)))"
    y = f"max(0,min(ih-ih/zoom,(ih-ih/zoom)/2+{dy}*({progress}-0.5)))"
    return (
        f"scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={sw}:{sh},"
        f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={w}x{h}:fps={config.reel.fps},"
        f"setsar=1"
    )
