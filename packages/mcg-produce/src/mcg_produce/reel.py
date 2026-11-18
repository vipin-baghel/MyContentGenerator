"""Stage 4b: reels. PRD 8.2–8.6.

    voice per beat (Kokoro)  →  timeline  →  one clip per beat (Ken Burns on
    its still, text layers over it)  →  crossfaded together  →  voice lines
    placed on the timeline, loudness-normalised  →  reel.mp4 + cover + SRT

**Timeline.** Beat i lasts `d_i = max(its voice line, the role's minimum)`
and starts at `T_i = d_0 + … + d_(i-1)`. Voice lines never overlap. Each
clip but the last runs `d_i + crossfade`, so the crossfade into beat i+1
plays over the first fraction of a second of that beat; the last clip runs
`d_last + end_hold`. The reel is `Σ d_i + end_hold` long.

**The cap is hard** (operator decision: every reel under a minute). Over
`reel.max_s`, the end hold is cut to 0.3 s; still over, the voice is sped up
in 0.05 steps to at most `tts.speed + 0.1`; still over, the reel fails with
its length. Words are never cut, and a reel of 60 s or more never exists.

**Text** is drawn by `typography` (the same layout the text_fit gate ran) on
transparent layers composited by FFmpeg: hook, body and CTA text fades in
at the beat's start; a quote beat reveals its lines one by one, each when
the voice reaches it (estimated from word positions within the line).
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter

from mcg_core import gates, layout, text
from mcg_core.config import Config
from mcg_core.infra.errors import AssetValidationError, GateError
from mcg_core.infra.files import write_text
from mcg_core.models.piece import Beat, Piece
from mcg_core.styles import StylePreset
from mcg_produce import kenburns
from mcg_produce.assets import AssetCache
from mcg_produce.images import image_path
from mcg_produce.media import Tools, measure_loudness, probe, run_ffmpeg
from mcg_produce.tts import Voice, wav_duration
from mcg_produce.typography import TextReport, draw_text_layer, watermark_layer

log = logging.getLogger(__name__)

TIGHT_END_HOLD_S = 0.3
SPEED_STEP = 0.05
MAX_SPEED_GAIN = 0.1
TEXT_FADE_S = 0.15
#: Beat clips are intermediates, re-encoded once when joined: encoded fast
#: and near-lossless, so the one real encode is the join's.
INTERMEDIATE_PRESET = "veryfast"
INTERMEDIATE_CRF = 12
FINAL_PRESET = "fast"


@dataclass
class BeatTiming:
    beat: Beat
    wav: Path
    speech_s: float
    start_s: float = 0.0
    dur_s: float = 0.0


@dataclass
class ReelResult:
    path: Path
    cover: Path
    srt: Path
    duration_s: float
    speed: float
    end_hold_s: float
    text_reports: list[TextReport] = field(default_factory=list)
    loudness_lufs: float = 0.0


# -- voice and timeline -------------------------------------------------------


def voice_beats(
    piece: Piece,
    piece_dir: Path,
    voice: Voice,
    config: Config,
    cache: AssetCache,
    *,
    speed: float,
    voice_id: str,
) -> list[BeatTiming]:
    assert piece.reel is not None
    out = []
    for beat in piece.reel.beats:
        wav = piece_dir / "work" / "audio" / f"{beat.id}.wav"
        slot = f"voice.{beat.id}"
        key = AssetCache.key(
            text=beat.vo,
            voice=voice_id,
            speed=speed,
            lang=config.tts.lang,
            lead=config.tts.lead_in_ms,
            tail=config.tts.tail_out_ms,
        )
        if not cache.fresh(slot, key, wav):
            voice.speak(beat.vo, wav, voice=voice_id, speed=speed)
            cache.record(slot, key)
        out.append(BeatTiming(beat=beat, wav=wav, speech_s=wav_duration(wav)))
    return out


def lay_out(timings: list[BeatTiming], end_hold: float) -> float:
    """Place beats back to back; return the reel's length."""
    t = 0.0
    for bt in timings:
        bt.start_s = t
        bt.dur_s = max(bt.speech_s, gates.MIN_BEAT_S.get(bt.beat.role, 1.2))
        t += bt.dur_s
    return t + end_hold


def fit_under_cap(
    piece: Piece, piece_dir: Path, voice: Voice, config: Config, cache: AssetCache
) -> tuple[list[BeatTiming], float, float, float]:
    """Voice the beats and lay them out under `reel.max_s` (PRD 8.2)."""
    assert piece.reel is not None
    cap = config.reel.max_s
    voice_id = piece.reel.voice or config.tts.voice
    speed = config.tts.speed
    end_hold = config.reel.end_hold_s
    timings = voice_beats(
        piece, piece_dir, voice, config, cache, speed=speed, voice_id=voice_id
    )
    total = lay_out(timings, end_hold)
    if total > cap:
        end_hold = min(end_hold, TIGHT_END_HOLD_S)
        total = lay_out(timings, end_hold)
    while total > cap and speed < config.tts.speed + MAX_SPEED_GAIN - 1e-9:
        speed = round(speed + SPEED_STEP, 2)
        log.info(
            "%s: %.1f s is over %.0f s; voicing at speed %.2f",
            piece.piece_id,
            total,
            cap,
            speed,
        )
        timings = voice_beats(
            piece, piece_dir, voice, config, cache, speed=speed, voice_id=voice_id
        )
        total = lay_out(timings, end_hold)
    if total > cap:
        raise GateError(
            f"{piece.piece_id}: the reel runs {total:.1f} s even sped up, over the "
            f"{cap:.0f} s cap; re-plan with --framing light, fewer body beats, or a shorter "
            "quote (no reel of a minute or more is ever exported)"
        )
    return timings, total, speed, end_hold


# -- visuals ------------------------------------------------------------------


def beat_backgrounds(piece: Piece, piece_dir: Path, config: Config) -> dict[str, Image.Image]:
    """Each beat's still at reel size; a beat without its own image reuses
    the previous beat's, blurred and darkened (the CTA)."""
    assert piece.reel is not None
    size = config.reel.size
    out: dict[str, Image.Image] = {}
    previous: Image.Image | None = None
    for beat in piece.reel.beats:
        if beat.image_subject:
            image = Image.open(image_path(piece_dir, f"reel.{beat.id}")).convert("RGB")
            previous = image if image.size == size else image.resize(size)
            out[beat.id] = previous
        elif previous is not None:
            out[beat.id] = ImageEnhance.Brightness(
                previous.filter(ImageFilter.GaussianBlur(16))
            ).enhance(0.55)
        else:
            raise GateError(f"{piece.piece_id}: beat {beat.id} has no image to reuse")
    return out


def _reveal_times(lines: tuple[str, ...], bt: BeatTiming, config: Config) -> list[float]:
    """When each line of a quote beat appears: as the voice reaches it,
    estimated by the line's first word's position in the spoken words."""
    lead = config.tts.lead_in_ms / 1000
    tail = config.tts.tail_out_ms / 1000
    spoken = max(bt.speech_s - lead - tail, 0.1)
    total = max(sum(text.word_count(ln) for ln in lines), 1)
    times, seen = [], 0
    for line in lines:
        times.append(round(lead + spoken * seen / total, 3) if seen else 0.0)
        seen += text.word_count(line)
    return times


def text_layers(
    bt: BeatTiming, background: Image.Image, work: Path, style: StylePreset, config: Config
) -> tuple[list[tuple[Path, float]], TextReport]:
    """The beat's text layers as PNGs, each with the time it appears."""
    beat = bt.beat
    box = layout.reel_text_box(config)
    font = layout.font_path(config, style.type.font)
    drawn = gates.display_text(beat.on_screen, beat.role, style)
    fitted = layout.fit_text(
        drawn,
        font,
        box.w,
        box.h,
        max_px=config.reel.max_font_px,
        min_px=config.reel.min_font_px,
    )
    if fitted is None:
        raise GateError(f"beat {beat.id}: text does not fit; run mcg-content gates")
    folder = work / "layers"
    folder.mkdir(parents=True, exist_ok=True)
    if beat.role == "quote" and len(fitted.lines) > 1:
        layers, report = [], None
        for k, at in enumerate(_reveal_times(fitted.lines, bt, config), 1):
            layer, report = draw_text_layer(
                config.reel.size,
                box,
                fitted,
                style=style,
                config=config,
                background=background,
                emphasis=beat.emphasis,
                visible_lines=k,
            )
            path = folder / f"{beat.id}_{k}.png"
            layer.save(path)
            layers.append((path, at))
        assert report is not None
        return layers, report
    layer, report = draw_text_layer(
        config.reel.size,
        box,
        fitted,
        style=style,
        config=config,
        background=background,
        emphasis=beat.emphasis,
    )
    path = folder / f"{beat.id}.png"
    layer.save(path)
    return [(path, 0.0)], report


def with_grain(image: Image.Image, amount: float, seed: int) -> Image.Image:
    """Film grain baked into the still (it then moves with the slow zoom).
    Temporal grain in FFmpeg doubled a clip's render time for a difference
    no one sees at phone size."""
    if amount <= 0:
        return image
    rng = np.random.default_rng(seed)
    pixels = np.asarray(image.convert("RGB"), dtype=np.float32)
    noise = rng.normal(0.0, 6 + 14 * amount, pixels.shape[:2])[..., None]
    return Image.fromarray(np.clip(pixels + noise, 0, 255).astype(np.uint8))


def frame_layer(
    style: StylePreset, config: Config, out: Path, *, bottom_margin: int
) -> Path | None:
    """The static layer over every frame: the preset's vignette and the
    brand watermark. None when there is neither."""
    size = config.reel.size
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    used = False
    if style.motion.vignette:
        w, h = size
        y, x = np.ogrid[:h, :w]
        dist = np.sqrt(((x - w / 2) / (w / 2)) ** 2 + ((y - h / 2) / (h / 2)) ** 2)
        alpha = np.clip((dist - 0.55) / 0.75, 0, 1) ** 1.6 * 200
        layer = Image.fromarray(
            np.dstack([np.zeros((h, w, 3), np.uint8), alpha.astype(np.uint8)]), "RGBA"
        )
        used = True
    mark = watermark_layer(size, config, bottom_margin=bottom_margin)
    if mark is not None:
        layer = Image.alpha_composite(layer, mark)
        used = True
    if not used:
        return None
    out.parent.mkdir(parents=True, exist_ok=True)
    layer.save(out)
    return out


def render_clip(
    tools: Tools,
    *,
    still: Path,
    layers: list[tuple[Path, float]],
    seconds: float,
    move: kenburns.Move,
    style: StylePreset,
    config: Config,
    out: Path,
    watermark: Path | None,
) -> None:
    fps = config.reel.fps
    frames = kenburns.frames_for(seconds, fps)
    chain = kenburns.video_filter(move, frames=frames, config=config)
    del style  # grain is baked into the still, the vignette into the frame layer
    graph = [f"[0:v]{chain},format=yuv420p[bg]"]
    args = ["-i", str(still)]
    current = "bg"
    overlays = [*layers, *([(watermark, 0.0)] if watermark else [])]
    for n, (path, at) in enumerate(overlays, 1):
        # Converted to yuva420p once and repeated by the `loop` filter, then
        # overlaid in yuv420: converting a full-frame RGBA layer on every
        # frame made a 6 s clip cost 18 s; this costs under 3.
        args += ["-i", str(path)]
        fade = (
            f"fade=t=in:st={at:.3f}:d={TEXT_FADE_S}:alpha=1" if (path != watermark) else "null"
        )
        graph.append(
            f"[{n}:v]format=yuva420p,loop=loop={frames - 1}:size=1:start=0,"
            f"setpts=N/{fps}/TB,{fade}[t{n}]"
        )
        nxt = f"v{n}"
        graph.append(f"[{current}][t{n}]overlay=0:0:format=yuv420:shortest=1[{nxt}]")
        current = nxt
    graph.append(f"[{current}]format=yuv420p[out]")
    run_ffmpeg(
        tools,
        [
            *args,
            "-filter_complex",
            ";".join(graph),
            "-map",
            "[out]",
            "-frames:v",
            str(frames),
            "-r",
            str(fps),
            "-c:v",
            "libx264",
            "-preset",
            INTERMEDIATE_PRESET,
            "-crf",
            str(INTERMEDIATE_CRF),
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(out),
        ],
        what=f"rendering {out.name}",
    )


def join_clips(
    tools: Tools, clips: list[Path], timings: list[BeatTiming], config: Config, out: Path
) -> None:
    fade = (
        config.reel.transition.duration_s if config.reel.transition.type == "crossfade" else 0
    )
    args: list[str] = []
    for clip in clips:
        args += ["-i", str(clip)]
    if len(clips) == 1 or not fade:
        graph = (
            "".join(f"[{i}:v]" for i in range(len(clips)))
            + f"concat=n={len(clips)}:v=1:a=0[out]"
        )
    else:
        parts, current = [], "0:v"
        for i in range(1, len(clips)):
            offset = timings[i].start_s
            nxt = f"x{i}"
            parts.append(
                f"[{current}][{i}:v]xfade=transition=fade:duration={fade:.3f}:offset={offset:.3f}[{nxt}]"
            )
            current = nxt
        parts.append(f"[{current}]format=yuv420p[out]")
        graph = ";".join(parts)
    run_ffmpeg(
        tools,
        [
            *args,
            "-filter_complex",
            graph,
            "-map",
            "[out]",
            "-c:v",
            "libx264",
            "-preset",
            FINAL_PRESET,
            "-crf",
            str(config.reel.crf),
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(config.reel.fps),
            str(out),
        ],
        what="joining the beats",
    )


def mix_voice(
    tools: Tools, timings: list[BeatTiming], total: float, config: Config, out: Path
) -> None:
    """Every voice line at its beat's start, mixed, at 48 kHz."""
    args: list[str] = []
    parts = []
    for i, bt in enumerate(timings):
        args += ["-i", str(bt.wav)]
        ms = round(bt.start_s * 1000)
        parts.append(
            f"[{i}:a]aresample={config.reel.audio.sample_rate},adelay={ms}:all=1[a{i}]"
        )
    inputs = "".join(f"[a{i}]" for i in range(len(timings)))
    parts.append(
        f"{inputs}amix=inputs={len(timings)}:normalize=0:dropout_transition=0,"
        # Gentle speech compression: Kokoro's peaks otherwise hold a linear
        # loudnorm a decibel short of -14 LUFS under the -1.5 dBTP ceiling.
        f"acompressor=threshold=0.1:ratio=3:attack=8:release=150:makeup=2,"
        f"apad,atrim=0:{total:.3f}[mix]"
    )
    run_ffmpeg(
        tools,
        [
            *args,
            "-filter_complex",
            ";".join(parts),
            "-map",
            "[mix]",
            "-ac",
            "2",
            "-ar",
            str(config.reel.audio.sample_rate),
            str(out),
        ],
        what="mixing the voice",
    )


def mux(
    tools: Tools, video: Path, audio: Path, config: Config, out: Path, total: float
) -> None:
    """Video + loudness-normalised voice (two-pass loudnorm, PRD 8.6)."""
    a = config.reel.audio
    m = measure_loudness(tools, audio)
    norm = (
        f"loudnorm=I={a.loudness_lufs}:TP={a.true_peak_dbtp}:LRA=11:"
        f"measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}:"
        f"measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true"
    )
    run_ffmpeg(
        tools,
        [
            "-i",
            str(video),
            "-i",
            str(audio),
            "-filter_complex",
            f"[1:a]{norm},aresample={a.sample_rate}[a]",
            "-map",
            "0:v",
            "-map",
            "[a]",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            a.bitrate,
            "-ar",
            str(a.sample_rate),
            "-t",
            f"{total:.3f}",
            "-movflags",
            "+faststart",
            str(out),
        ],
        what="muxing the reel",
    )


def write_srt(timings: list[BeatTiming], config: Config, out: Path) -> None:
    lead = config.tts.lead_in_ms / 1000
    tail = config.tts.tail_out_ms / 1000

    def stamp(t: float) -> str:
        ms = round(t * 1000)
        return (
            f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
        )

    blocks = []
    for n, bt in enumerate(timings, 1):
        start = bt.start_s + lead
        end = bt.start_s + max(bt.speech_s - tail, lead + 0.2)
        blocks.append(f"{n}\n{stamp(start)} --> {stamp(end)}\n{bt.beat.vo}\n")
    write_text(out, "\n".join(blocks))


def render_cover(
    piece: Piece,
    backgrounds: dict[str, Image.Image],
    style: StylePreset,
    config: Config,
    out: Path,
) -> TextReport:
    assert piece.reel is not None
    cover = piece.reel.cover
    background = backgrounds.get(cover.from_beat) or next(iter(backgrounds.values()))
    box = layout.cover_text_box(config)
    font = layout.font_path(config, "accent")
    fitted = layout.fit_text(
        cover.text.upper(), font, box.w, box.h, max_px=180, min_px=config.reel.min_font_px
    )
    if fitted is None:
        raise GateError(f"{piece.piece_id}: the cover text does not fit")
    cover_style = style.model_copy(
        update={"type": style.type.model_copy(update={"scrim": "full"})}
    )
    layer, report = draw_text_layer(
        config.reel.size,
        box,
        fitted,
        style=cover_style,
        config=config,
        background=background,
        align="center",
    )
    composed = Image.alpha_composite(background.convert("RGBA"), layer)
    out.parent.mkdir(parents=True, exist_ok=True)
    composed.convert("RGB").save(out, "JPEG", quality=92, optimize=True)
    return report


def render_reel(
    piece: Piece,
    piece_dir: Path,
    style: StylePreset,
    config: Config,
    voice: Voice,
    tools: Tools,
    cache: AssetCache,
) -> ReelResult:
    assert piece.reel is not None
    work = piece_dir / "work"
    reel_dir = piece_dir / "reel"
    reel_dir.mkdir(parents=True, exist_ok=True)
    timings, total, speed, end_hold = fit_under_cap(piece, piece_dir, voice, config, cache)
    backgrounds = beat_backgrounds(piece, piece_dir, config)

    zone = config.reel.safe_zone
    mark_path = frame_layer(
        style, config, work / "layers" / "frame.png", bottom_margin=zone.bottom + 24
    )

    fade = (
        config.reel.transition.duration_s if config.reel.transition.type == "crossfade" else 0
    )
    clips: list[Path] = []
    reports: list[TextReport] = []
    for i, bt in enumerate(timings):
        last = i == len(timings) - 1
        seconds = bt.dur_s + (end_hold if last else fade)
        still = work / "stills" / f"{bt.beat.id}.png"
        still.parent.mkdir(parents=True, exist_ok=True)
        with_grain(backgrounds[bt.beat.id], style.motion.grain, bt.beat.seed or i).save(still)
        layers, report = text_layers(bt, backgrounds[bt.beat.id], work, style, config)
        reports.append(report)
        move = kenburns.move_for(
            i + 1,
            bt.beat.seed or i,
            pattern=style.motion.kenburns,
            quote=bt.beat.role == "quote",
            config=config,
        )
        clip = work / "clips" / f"{bt.beat.id}.mp4"
        clip.parent.mkdir(parents=True, exist_ok=True)
        key = AssetCache.key(
            still=_file_key(still),
            layers=[(_file_key(p), at) for p, at in layers],
            seconds=round(seconds, 3),
            move=move.__dict__,
            grain=style.motion.grain,
            vignette=style.motion.vignette,
            size=config.reel.size,
            fps=config.reel.fps,
            crf=config.reel.crf,
            kb=config.reel.kenburns.model_dump(),
            mark=_file_key(mark_path) if mark_path else None,
        )
        if not cache.fresh(f"clip.{bt.beat.id}", key, clip):
            render_clip(
                tools,
                still=still,
                layers=layers,
                seconds=seconds,
                move=move,
                style=style,
                config=config,
                out=clip,
                watermark=mark_path,
            )
            cache.record(f"clip.{bt.beat.id}", key)
        clips.append(clip)

    video = work / "video.mp4"
    join_clips(tools, clips, timings, config, video)
    mix = work / "audio" / "mix.wav"
    mix_voice(tools, timings, total, config, mix)
    out = reel_dir / "reel.mp4"
    mux(tools, video, mix, config, out, total)

    srt = reel_dir / "captions.srt"
    write_srt(timings, config, srt)
    cover = reel_dir / "cover.jpg"
    render_cover(piece, backgrounds, style, config, cover)
    loudness = verify_reel(tools, out, total, config)
    return ReelResult(out, cover, srt, total, speed, end_hold, reports, loudness)


def _file_key(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def verify_reel(tools: Tools, path: Path, total: float, config: Config) -> float:
    """PRD 8.7: shape, frame rate, codecs, length within 0.2 s, under the
    cap, loudness within 1 LU. Returns the measured integrated loudness."""
    p = probe(tools, path)
    w, h = config.reel.size
    problems = []
    if (p.width, p.height) != (w, h):
        problems.append(f"is {p.width}x{p.height}, not {w}x{h}")
    if abs(p.fps - config.reel.fps) > 0.01:
        problems.append(f"runs at {p.fps:.2f} fps")
    if p.video_codec != "h264" or p.audio_codec != "aac":
        problems.append(f"is {p.video_codec}/{p.audio_codec}, not h264/aac")
    if abs(p.duration_s - total) > 0.2:
        problems.append(f"is {p.duration_s:.2f} s long, the timeline {total:.2f} s")
    if p.duration_s >= 60 or p.duration_s > config.reel.max_s + 0.2:
        problems.append(f"is {p.duration_s:.1f} s, over the cap")
    loud = float(measure_loudness(tools, path)["input_i"])
    if abs(loud - config.reel.audio.loudness_lufs) > 1.0:
        problems.append(f"measures {loud:.1f} LUFS, not {config.reel.audio.loudness_lufs}")
    if problems:
        raise AssetValidationError(f"{path} " + "; ".join(problems))
    return loud
