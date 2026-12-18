"""Loudness: measured across every chapter, applied to each. PRD 9.4, 9.7.

Chapters must be individually correct *and* mutually consistent, and
normalising each on its own breaks the second: an audible jump at every
chapter boundary of the merged file. So:

1. the pre-loudness chapter renders' audio, concatenated, into one WAV;
2. `loudnorm` pass 1 over that whole-story audio, for the measured values;
3. pass 2 on every chapter with **those same values** (`linear=true`), the
   video stream-copied, into `04_output/chapters/`.

Single-pass per-chapter `loudnorm` is forbidden: it behaves as a dynamic
normaliser and pumps across a twelve-minute track. `loudnorm` prints its JSON
on **stderr**, which is what `run_ffmpeg` returns.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from mnp_core.infra.errors import RenderError

from mnp_produce.config import ProduceConfig
from mnp_produce.media.ffmpeg import concat_list, run_ffmpeg
from mnp_produce.media.probe import Tools

_JSON_BLOCK = re.compile(r"\{[^{}]*\}", re.DOTALL)
_MEAN_VOLUME = re.compile(r"mean_volume:\s*(-?[\d.]+|-inf) dB")


@dataclass(frozen=True)
class Measured:
    input_i: float
    input_tp: float
    input_lra: float
    input_thresh: float
    target_offset: float

    def as_dict(self) -> dict:
        return asdict(self)


def _loudnorm_json(stderr: str, what: str) -> dict:
    blocks = _JSON_BLOCK.findall(stderr)
    for block in reversed(blocks):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        if "input_i" in data:
            return data
    raise RenderError(f"{what}: loudnorm printed no measurement")


def _target(config: ProduceConfig) -> str:
    a = config.audio
    return f"I={a.loudness_target_lufs}:TP={a.true_peak_dbtp}:LRA={a.loudness_range}"


def measure_story(
    tools: Tools, renders: Sequence[Path], work: Path, *, config: ProduceConfig
) -> Measured:
    """Pass 1 over every chapter's audio together (`chapter_audio_concat.txt`,
    the PRE-loudness renders — never the published chapters' list)."""
    listing = concat_list(renders, work / "chapter_audio_concat.txt")
    wav = work / "all_audio.wav"
    run_ffmpeg(
        tools,
        ["-y", "-f", "concat", "-safe", "0", "-i", listing, "-vn", "-c:a", "pcm_s16le", wav],
        log=work.parent / "logs" / "ffmpeg" / "all_audio.log",
        what="whole-story audio",
    )
    stderr = run_ffmpeg(
        tools,
        ["-i", wav, "-af", f"loudnorm={_target(config)}:print_format=json", "-f", "null", "-"],
        log=work.parent / "logs" / "ffmpeg" / "loudnorm_pass1.log",
        what="loudness measurement",
    )
    data = _loudnorm_json(stderr, "loudness measurement")
    measured = Measured(
        input_i=float(data["input_i"]),
        input_tp=float(data["input_tp"]),
        input_lra=float(data["input_lra"]),
        input_thresh=float(data["input_thresh"]),
        target_offset=float(data["target_offset"]),
    )
    (work / "loudnorm_pass1.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    wav.unlink(missing_ok=True)
    return measured


def apply_loudness(
    tools: Tools,
    render: Path,
    out: Path,
    measured: Measured,
    *,
    config: ProduceConfig,
    log: Path | None = None,
    subtitles: Path | None = None,
) -> None:
    """Pass 2 on one chapter with the story's measured values. With
    `subtitles`, the captions are burnt into the picture, which re-encodes
    the video (PRD 9.6); otherwise the video is copied."""
    m = measured
    v = config.video
    out.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(
        tools,
        [
            "-y",
            "-i",
            render.resolve(),
            "-af",
            f"loudnorm={_target(config)}:measured_I={m.input_i}:measured_TP={m.input_tp}:"
            f"measured_LRA={m.input_lra}:measured_thresh={m.input_thresh}:"
            f"offset={m.target_offset}:linear=true,aresample={v.audio_sample_rate}",
            *video_args(config, subtitles),
            "-c:a",
            v.audio_codec,
            "-b:a",
            v.audio_bitrate,
            "-ar",
            str(v.audio_sample_rate),
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            out.resolve(),
        ],
        log=log,
        what=f"loudness of {render.name}",
        cwd=subtitles.parent if subtitles is not None else None,
    )


def subtitle_filter(subtitles: Path, config: ProduceConfig) -> str:
    """The `subtitles` filter over `subtitles`, named relative to its own
    folder — FFmpeg runs there — so no drive colon or space in a Windows path
    has to survive the filter's escaping."""
    style = (
        f"FontName=Arial,FontSize={config.chapters.subtitle_font_size},"
        "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=2,"
        "Shadow=0,MarginV=24"
    )
    return f"subtitles=filename={subtitles.name}:force_style='{style}'"


def video_args(config: ProduceConfig, subtitles: Path | None) -> list[str]:
    """Copy the video, or burn `subtitles` into it with the clips' encoding."""
    if subtitles is None:
        return ["-map", "0:v", "-map", "0:a", "-c:v", "copy"]
    v = config.video
    return [
        "-map",
        "0:v",
        "-map",
        "0:a",
        "-vf",
        subtitle_filter(subtitles, config),
        "-c:v",
        v.codec,
        "-preset",
        v.preset,
        "-crf",
        str(v.crf),
        "-pix_fmt",
        v.pixel_format,
    ]


def burn_subtitles(
    tools: Tools,
    render: Path,
    out: Path,
    subtitles: Path,
    *,
    config: ProduceConfig,
    log: Path | None = None,
) -> None:
    """Burn `subtitles` into a chapter with no loudness pass (`--no-loudnorm`):
    the audio is copied."""
    out.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(
        tools,
        [
            "-y",
            "-i",
            render.resolve(),
            *video_args(config, subtitles),
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            out.resolve(),
        ],
        log=log,
        what=f"subtitles of {render.name}",
        cwd=subtitles.parent,
    )


def integrated_lufs(tools: Tools, path: Path, *, config: ProduceConfig) -> float:
    """A file's integrated loudness, as `loudnorm` measures it."""
    stderr = run_ffmpeg(
        tools,
        [
            "-i",
            path,
            "-vn",
            "-af",
            f"loudnorm={_target(config)}:print_format=json",
            "-f",
            "null",
            "-",
        ],
        what=f"loudness of {path.name}",
    )
    return float(_loudnorm_json(stderr, f"loudness of {path.name}")["input_i"])


def mean_volume_db(tools: Tools, path: Path) -> float:
    """`volumedetect`'s mean volume; -inf for digital silence."""
    stderr = run_ffmpeg(
        tools, ["-i", path, "-vn", "-af", "volumedetect", "-f", "null", "-"], what="volume"
    )
    match = _MEAN_VOLUME.search(stderr)
    if not match:
        raise RenderError(f"volumedetect found no mean volume in {path.name}")
    value = match.group(1)
    return float("-inf") if value == "-inf" else float(value)


__all__ = ["Measured", "apply_loudness", "integrated_lufs", "mean_volume_db", "measure_story"]
