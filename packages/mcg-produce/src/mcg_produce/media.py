"""FFmpeg and FFprobe: finding them, running them, reading what they made."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from mcg_core.infra.errors import DependencyError, RenderError


@dataclass(frozen=True)
class Tools:
    ffmpeg: str
    ffprobe: str


def find_tools() -> Tools:
    found = {}
    for name, env in (("ffmpeg", "FFMPEG_BINARY"), ("ffprobe", "FFPROBE_BINARY")):
        candidate = os.environ.get(env) or name
        resolved = shutil.which(candidate)
        if not resolved:
            raise DependencyError(
                f"{name} not found (looked for {candidate!r}); install FFmpeg 6+ or set {env}"
            )
        found[name] = resolved
    return Tools(**found)


def run_ffmpeg(tools: Tools, args: list[str], *, what: str) -> None:
    argv = [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args]
    proc = subprocess.run(
        argv, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if proc.returncode != 0:
        raise RenderError(f"ffmpeg failed while {what}: {proc.stderr.strip()[-1200:]}")


def ffmpeg_output(tools: Tools, args: list[str]) -> str:
    """Run ffmpeg for its stderr report (loudnorm's measurement)."""
    argv = [tools.ffmpeg, "-hide_banner", "-nostats", *args]
    proc = subprocess.run(
        argv, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if proc.returncode != 0:
        raise RenderError(f"ffmpeg failed: {proc.stderr.strip()[-800:]}")
    return proc.stderr


@dataclass(frozen=True)
class Probe:
    duration_s: float
    width: int = 0
    height: int = 0
    fps: float = 0.0
    video_codec: str = ""
    audio_codec: str = ""
    sample_rate: int = 0


def probe(tools: Tools, path: Path) -> Probe:
    argv = [
        tools.ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height,avg_frame_rate,sample_rate",
        "-of",
        "json",
        str(path),
    ]
    proc = subprocess.run(
        argv, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if proc.returncode != 0:
        raise RenderError(f"ffprobe could not read {path}: {proc.stderr.strip()[:400]}")
    data = json.loads(proc.stdout or "{}")
    out: dict = {"duration_s": float((data.get("format") or {}).get("duration") or 0.0)}
    for stream in data.get("streams") or []:
        if stream.get("codec_type") == "video":
            num, _, den = str(stream.get("avg_frame_rate") or "0/1").partition("/")
            out.update(
                width=int(stream.get("width") or 0),
                height=int(stream.get("height") or 0),
                fps=float(num) / float(den or 1) if float(den or 1) else 0.0,
                video_codec=stream.get("codec_name") or "",
            )
        elif stream.get("codec_type") == "audio":
            out.update(
                audio_codec=stream.get("codec_name") or "",
                sample_rate=int(stream.get("sample_rate") or 0),
            )
    return Probe(**out)


def measure_loudness(tools: Tools, path: Path) -> dict:
    """EBU R128 integrated loudness, true peak and range of `path`."""
    report = ffmpeg_output(
        tools,
        ["-i", str(path), "-af", "loudnorm=print_format=json", "-f", "null", "-"],
    )
    start = report.rfind("{")
    end = report.rfind("}")
    if start < 0 or end < start:
        raise RenderError("ffmpeg's loudnorm printed no measurement")
    return json.loads(report[start : end + 1])
