"""Chapter title cards. PRD 9.3.

A `title_card_s` card (3.5 s by default) opens each chapter: the chapter
number and title over a darkened still from that chapter's highest-variance
image, with short fades. The card is drawn with Pillow rather than FFmpeg's
`drawtext`, so a title holding a colon, a quote or a percent sign needs no
filtergraph escaping and no font path, and is encoded with exactly the scene
clips' parameters (`encode_args`) so the chapter concat can stay a stream
copy.
"""

from __future__ import annotations

import textwrap
from collections.abc import Sequence
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps, ImageStat

from mnp_produce.config import ProduceConfig
from mnp_produce.media.ffmpeg import run_ffmpeg
from mnp_produce.media.kenburns import frames_for
from mnp_produce.media.probe import Tools

#: Fonts tried, in order, before Pillow's own scalable default.
FONT_CANDIDATES = (
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
)
FADE_S = 0.5


def encode_args(config: ProduceConfig) -> list[str]:
    """The encoding every clip and card shares, so concatenation can copy."""
    v = config.video
    return [
        "-c:v",
        v.codec,
        "-preset",
        v.preset,
        "-crf",
        str(v.crf),
        "-pix_fmt",
        v.pixel_format,
        "-r",
        str(v.fps),
        "-video_track_timescale",
        "90000",
        "-c:a",
        v.audio_codec,
        "-b:a",
        v.audio_bitrate,
        "-ar",
        str(v.audio_sample_rate),
        "-ac",
        "2",
    ]


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)


def busiest(paths: Sequence[Path]) -> Path | None:
    """The image with the most tonal variance: the still a card is drawn over."""
    best, best_var = None, -1.0
    for path in paths:
        try:
            with Image.open(path) as image:
                var = ImageStat.Stat(image.convert("L").resize((160, 90))).var[0]
        except OSError:
            continue
        if var > best_var:
            best, best_var = path, var
    return best


def draw_card(
    still: Path | None, number: int, title: str, out: Path, *, width: int, height: int
) -> Path:
    """The card as a PNG: `CHAPTER N` and the wrapped title over the still,
    darkened, or over a dark gradient when the chapter has no image."""
    if still is not None:
        with Image.open(still) as image:
            base = ImageOps.fit(image.convert("RGB"), (width, height))
        base = ImageEnhance.Brightness(base).enhance(0.38)
    else:
        top, bottom = (24, 26, 38), (6, 6, 10)
        base = Image.new("RGB", (width, height))
        draw = ImageDraw.Draw(base)
        for y in range(height):
            t = y / max(1, height - 1)
            draw.line(
                [(0, y), (width, y)],
                fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom, strict=True)),
            )
    draw = ImageDraw.Draw(base)
    small = _font(round(height * 0.05))
    large = _font(round(height * 0.08))
    label = f"CHAPTER {number}"
    lines = textwrap.wrap(title, width=28) or [title]
    gap = round(height * 0.025)
    label_h = draw.textbbox((0, 0), label, font=small)[3]
    line_h = [draw.textbbox((0, 0), line, font=large)[3] for line in lines]
    block = label_h + gap + sum(line_h) + gap * (len(lines) - 1)
    y = (height - block) / 2
    w = draw.textlength(label, font=small)
    draw.text(((width - w) / 2, y), label, font=small, fill=(218, 218, 218))
    y += label_h + gap
    for line, h in zip(lines, line_h, strict=True):
        w = draw.textlength(line, font=large)
        draw.text(((width - w) / 2, y), line, font=large, fill=(255, 255, 255))
        y += h + gap
    out.parent.mkdir(parents=True, exist_ok=True)
    base.save(out, "PNG")
    return out


def render_card(
    tools: Tools, card: Path, out: Path, *, config: ProduceConfig, log: Path | None = None
) -> float:
    """Encode the card as a clip with silent audio; its duration in seconds."""
    v = config.video
    frames = frames_for(config.chapters.title_card_s, v.fps)
    seconds = frames / v.fps
    fade_out = max(0.0, seconds - FADE_S)
    run_ffmpeg(
        tools,
        [
            "-y",
            "-loop",
            "1",
            "-framerate",
            str(v.fps),
            "-t",
            f"{seconds:.6f}",
            "-i",
            card,
            "-f",
            "lavfi",
            "-t",
            f"{seconds:.6f}",
            "-i",
            f"anullsrc=channel_layout=stereo:sample_rate={v.audio_sample_rate}",
            "-filter_complex",
            f"[0:v]scale={v.width}:{v.height},fade=t=in:st=0:d={FADE_S},"
            f"fade=t=out:st={fade_out:.3f}:d={FADE_S},setsar=1,format={v.pixel_format}[v]",
            "-map",
            "[v]",
            "-map",
            "1:a",
            "-frames:v",
            str(frames),
            *encode_args(config),
            "-shortest",
            out,
        ],
        log=log,
        what=f"title card {out.name}",
    )
    return seconds


__all__ = ["busiest", "draw_card", "encode_args", "render_card"]
