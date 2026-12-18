"""A chapter's render: title card, then every scene clip. PRD 9.3.

With `transitions.type: none` the clips are concatenated by stream copy —
valid only because every clip and card was encoded identically, which is
checked (`assert_uniform`) before copying. With `crossfade` the scenes are
joined by an `xfade`/`acrossfade` chain, re-encoded, which shortens the body
by `(n - 1) * duration_s` (PRD 3.4's duration model counts it); the card is
then put in front by stream copy, since the chain was encoded with the same
parameters.

    scene k starts at  card_s + sum(clip_s[:k]) - k * crossfade_s

which is what the captions are timed from (`scene_starts`).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from mnp_core.infra.errors import RenderError

from mnp_produce.config import ProduceConfig
from mnp_produce.media.ffmpeg import concat_list, run_ffmpeg
from mnp_produce.media.probe import Tools, probe
from mnp_produce.media.titlecard import encode_args


def scene_starts(clip_s: Sequence[float], *, card_s: float, crossfade_s: float) -> list[float]:
    """Where each scene clip starts in the chapter render, in seconds."""
    starts, at = [], card_s
    for k, seconds in enumerate(clip_s):
        starts.append(at)
        at += seconds - (crossfade_s if k < len(clip_s) - 1 else 0.0)
    return starts


def assert_uniform(tools: Tools, parts: Sequence[Path]) -> None:
    """Refuse a stream-copy concat of parts encoded differently: copying them
    makes a file that plays wrong rather than one that fails."""
    seen = set()
    for part in parts:
        info = probe(tools, part)
        video = info.of("video")
        audio = info.of("audio")
        if len(video) != 1 or len(audio) != 1:
            raise RenderError(f"{part.name}: expected one video and one audio stream")
        seen.add(
            (
                video[0].codec,
                video[0].width,
                video[0].height,
                audio[0].codec,
                audio[0].sample_rate,
            )
        )
    if len(seen) > 1:
        raise RenderError(f"chapter parts are not encoded alike, so not copied: {sorted(seen)}")


def _copy_concat(
    tools: Tools, parts: Sequence[Path], listing: Path, out: Path, log: Path | None
):
    assert_uniform(tools, parts)
    concat_list(parts, listing)
    run_ffmpeg(
        tools,
        ["-y", "-f", "concat", "-safe", "0", "-i", listing, "-c", "copy", out],
        log=log,
        what=f"concat {out.name}",
    )


def _crossfade(
    tools: Tools,
    clips: Sequence[Path],
    clip_s: Sequence[float],
    out: Path,
    *,
    config: ProduceConfig,
    log: Path | None,
) -> None:
    d = config.transitions.duration_s
    inputs: list[str | Path] = []
    for clip in clips:
        inputs += ["-i", clip]
    graph, video, audio, elapsed = [], "[0:v]", "[0:a]", clip_s[0]
    for k in range(1, len(clips)):
        offset = elapsed - d
        v_out, a_out = f"[v{k}]", f"[a{k}]"
        graph.append(
            f"{video}[{k}:v]xfade=transition=fade:duration={d}:offset={offset:.6f}{v_out}"
        )
        graph.append(f"{audio}[{k}:a]acrossfade=d={d}:c1=tri:c2=tri{a_out}")
        video, audio = v_out, a_out
        elapsed += clip_s[k] - d
    run_ffmpeg(
        tools,
        [
            "-y",
            *inputs,
            "-filter_complex",
            ";".join(graph),
            "-map",
            video,
            "-map",
            audio,
            *encode_args(config),
            out,
        ],
        log=log,
        what=f"crossfade {out.name}",
    )


def render_chapter(
    tools: Tools,
    card: Path | None,
    clips: Sequence[Path],
    clip_s: Sequence[float],
    out: Path,
    *,
    work: Path,
    config: ProduceConfig,
    log: Path | None = None,
) -> None:
    """`card` (if any) and `clips`, in order, into `out` (`05_work/ch_NN.mp4`)."""
    if not clips:
        raise RenderError(f"{out.name}: a chapter with no scene clip cannot be rendered")
    work.mkdir(parents=True, exist_ok=True)
    crossfade = config.transitions.type == "crossfade" and config.transitions.duration_s > 0
    if not crossfade or len(clips) == 1:
        parts = [card, *clips] if card is not None else list(clips)
        _copy_concat(tools, parts, work / "scene_concat.txt", out, log)
        return
    body = work / "body.mp4"
    _crossfade(tools, clips, clip_s, body, config=config, log=log)
    if card is None:
        body.replace(out)
        return
    _copy_concat(tools, [card, body], work / "scene_concat.txt", out, log)
    body.unlink(missing_ok=True)


__all__ = ["assert_uniform", "render_chapter", "scene_starts"]
