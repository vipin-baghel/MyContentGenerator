"""One scene's clip: its image under the Ken Burns move, its narration with
the lead-in and tail-out around it. PRD 9.2, Appendix B.

    clip_duration = audio_duration + lead_in + tail_out, rounded up to a frame

The narration is delayed by the lead-in and padded with silence to the whole
clip, resampled to the output rate in stereo, and encoded with exactly the
parameters every other clip and card uses (`titlecard.encode_args`), so a
chapter's clips concatenate by stream copy.

A scene with an AI motion clip (`motion.py`) plays the clip first — at the
output's rate, cropped to the frame, cut at the scene's length — and, when
the narration runs longer, continues on the clip's last frame under a Ken
Burns push from a zoom of 1.0, which starts on exactly that frame. Same
frames, same encoding: the chapter still concatenates by copy.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mnp_produce.config import ProduceConfig
from mnp_produce.media.ffmpeg import run_ffmpeg
from mnp_produce.media.kenburns import Move, frames_for, video_filter
from mnp_produce.media.probe import Tools, probe
from mnp_produce.media.titlecard import encode_args


@dataclass(frozen=True)
class ClipPlan:
    """What one clip is made of, and how long it runs."""

    scene_id: str
    image: Path
    audio: Path
    audio_s: float
    move: Move
    frames: int
    #: This clip's slice of a move held across several scenes (PRD 8.7).
    offset: int = 0
    total: int | None = None
    #: The scene's AI motion clip, played first, when it has one.
    motion: Path | None = None

    def seconds(self, fps: int) -> float:
        return self.frames / fps


def clip_frames(audio_s: float, config: ProduceConfig) -> int:
    lead = config.tts.lead_in_ms / 1000
    tail = config.tts.tail_out_ms / 1000
    return frames_for(audio_s + lead + tail, config.video.fps)


def render_clip(
    tools: Tools, plan: ClipPlan, out: Path, *, config: ProduceConfig, log: Path | None = None
) -> float:
    """Render `plan` to `out`; the clip's duration in seconds."""
    if plan.motion is not None:
        return render_motion_clip(tools, plan, out, config=config, log=log)
    v = config.video
    seconds = plan.seconds(v.fps)
    lead_ms = config.tts.lead_in_ms
    chain = video_filter(
        plan.move, frames=plan.frames, config=config, offset=plan.offset, total=plan.total
    )
    audio = (
        f"[1:a]aformat=sample_rates={v.audio_sample_rate}:channel_layouts=stereo,"
        f"adelay=delays={lead_ms}:all=1,apad=whole_dur={seconds:.6f}[a]"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(
        tools,
        [
            "-y",
            "-i",
            plan.image,
            "-i",
            plan.audio,
            "-filter_complex",
            f"[0:v]{chain}[v];{audio}",
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-frames:v",
            str(plan.frames),
            "-t",
            f"{seconds:.6f}",
            *encode_args(config),
            out,
        ],
        log=log,
        what=f"scene {plan.scene_id}",
    )
    return seconds


def _audio_chain(index: int, seconds: float, config: ProduceConfig) -> str:
    v = config.video
    return (
        f"[{index}:a]aformat=sample_rates={v.audio_sample_rate}:channel_layouts=stereo,"
        f"adelay=delays={config.tts.lead_in_ms}:all=1,apad=whole_dur={seconds:.6f}[a]"
    )


def last_frame(tools: Tools, clip: Path, out: Path, *, log: Path | None = None) -> Path:
    """The final frame of `clip`, as a still (each decoded frame of its last
    second overwrites the one before)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(
        tools,
        ["-y", "-sseof", "-1", "-i", clip, "-update", "1", "-q:v", "2", out],
        log=log,
        what=f"last frame of {clip.name}",
    )
    return out


def render_motion_clip(
    tools: Tools, plan: ClipPlan, out: Path, *, config: ProduceConfig, log: Path | None = None
) -> float:
    """A scene that opens on its motion clip; its duration in seconds."""
    assert plan.motion is not None
    v = config.video
    seconds = plan.seconds(v.fps)
    moving = min(plan.frames, max(1, int(probe(tools, plan.motion).duration_s * v.fps)))
    rest = plan.frames - moving
    motion = (
        f"[0:v]fps={v.fps},scale={v.width}:{v.height}:force_original_aspect_ratio=increase:"
        f"flags=lanczos,crop={v.width}:{v.height},setsar=1,format={v.pixel_format},"
        f"trim=end_frame={moving},setpts=PTS-STARTPTS"
    )
    inputs: list[str | Path] = ["-i", plan.motion]
    if rest:
        still = last_frame(tools, plan.motion, out.with_name(f"{out.stem}_last.jpg"), log=log)
        deeper = max(plan.move.zoom_start, plan.move.zoom_end)
        push = video_filter(
            Move(1.0, deeper, plan.move.dx, plan.move.dy), frames=rest, config=config
        )
        inputs += ["-i", still]
        chain = f"{motion}[m];[1:v]{push}[k];[m][k]concat=n=2:v=1:a=0[v]"
        audio_index = 2
    else:
        chain = f"{motion}[v]"
        audio_index = 1
    inputs += ["-i", plan.audio]
    out.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(
        tools,
        [
            "-y",
            *inputs,
            "-filter_complex",
            f"{chain};{_audio_chain(audio_index, seconds, config)}",
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-frames:v",
            str(plan.frames),
            "-t",
            f"{seconds:.6f}",
            *encode_args(config),
            out,
        ],
        log=log,
        what=f"scene {plan.scene_id} (motion)",
    )
    out.with_name(f"{out.stem}_last.jpg").unlink(missing_ok=True)
    return seconds


__all__ = ["ClipPlan", "clip_frames", "last_frame", "render_clip", "render_motion_clip"]
