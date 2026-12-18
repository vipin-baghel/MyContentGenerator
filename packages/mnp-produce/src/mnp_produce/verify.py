"""Output verification, on every chapter and on the merged file. PRD 9.7.

1. It exists, and is not trivially small.
2. `ffprobe` finds exactly one H.264 video stream at the configured size and
   exactly one AAC audio stream — more than one audio stream means the mux
   is wrong.
3. Its duration is within 0.5 s of expected for a chapter, 2 s for the merge.
4. Its audio is not digital silence (`volumedetect` mean above -60 dB).
5. Unless `--no-loudnorm`, its integrated loudness is within ±1 LUFS of the
   target.
6. The merged file decodes one second at ten evenly spaced points, both ends
   included: a concat defect in a four-hour file often shows only in the
   back half, where a header check never looks.

A failed assertion is an error (`RenderError`), never a warning.
"""

from __future__ import annotations

from pathlib import Path

from mnp_core.infra.errors import RenderError

from mnp_produce.config import ProduceConfig
from mnp_produce.media.audio import integrated_lufs, mean_volume_db
from mnp_produce.media.ffmpeg import run_ffmpeg
from mnp_produce.media.probe import Tools, probe

MIN_BYTES = 10_000
CHAPTER_TOLERANCE_S = 0.5
MERGE_TOLERANCE_S = 2.0
SILENCE_DB = -60.0
LOUDNESS_TOLERANCE = 1.0
SPOT_CHECKS = 10
CODEC_NAMES = {"libx264": "h264", "libx265": "hevc", "aac": "aac"}


def verify_file(
    tools: Tools,
    path: Path,
    *,
    expected_s: float,
    config: ProduceConfig,
    merged: bool = False,
    loudnorm: bool = True,
) -> list[str]:
    """Every assertion on `path`; the problems found, else []."""
    problems: list[str] = []
    if not path.is_file() or path.stat().st_size < MIN_BYTES:
        return [f"{path.name}: missing or under {MIN_BYTES} bytes"]
    info = probe(tools, path)
    v = config.video
    video, audio = info.of("video"), info.of("audio")
    want_v = CODEC_NAMES.get(v.codec, v.codec)
    want_a = CODEC_NAMES.get(v.audio_codec, v.audio_codec)
    if len(video) != 1 or video[0].codec != want_v:
        problems.append(f"{path.name}: expected one {want_v} video stream, found {video}")
    elif (video[0].width, video[0].height) != (v.width, v.height):
        problems.append(
            f"{path.name}: video is {video[0].width}x{video[0].height}, not "
            f"{v.width}x{v.height}"
        )
    if len(audio) != 1 or audio[0].codec != want_a:
        problems.append(
            f"{path.name}: expected exactly one {want_a} audio stream, found {audio}"
        )
    tolerance = MERGE_TOLERANCE_S if merged else CHAPTER_TOLERANCE_S
    if abs(info.duration_s - expected_s) > tolerance:
        problems.append(
            f"{path.name}: runs {info.duration_s:.2f} s, expected {expected_s:.2f} s "
            f"(±{tolerance} s)"
        )
    mean = mean_volume_db(tools, path)
    if mean <= SILENCE_DB:
        problems.append(f"{path.name}: audio is silent (mean {mean} dB)")
    if loudnorm:
        lufs = integrated_lufs(tools, path, config=config)
        target = config.audio.loudness_target_lufs
        if abs(lufs - target) > LOUDNESS_TOLERANCE:
            problems.append(
                f"{path.name}: integrated loudness {lufs:.1f} LUFS, target {target} "
                f"(±{LOUDNESS_TOLERANCE})"
            )
    if merged:
        last = max(0.0, info.duration_s - 1.0)
        for n in range(SPOT_CHECKS):
            at = last * n / (SPOT_CHECKS - 1)
            try:
                run_ffmpeg(
                    tools,
                    [
                        "-v",
                        "error",
                        "-ss",
                        f"{at:.3f}",
                        "-i",
                        path,
                        "-t",
                        "1",
                        "-f",
                        "null",
                        "-",
                    ],
                    what=f"decode at {at:.0f} s",
                )
            except RenderError as exc:
                problems.append(f"{path.name}: does not decode at {at:.0f} s: {exc}")
    return problems


def require(problems: list[str]) -> None:
    if problems:
        raise RenderError("output verification failed:\n" + "\n".join(problems))


__all__ = ["require", "verify_file"]
