"""Find FFmpeg and FFprobe, and read what a media file holds. PRD 2.1, 7.2, 9.7.

`mnp-produce` hard-fails at startup, with what to do, when either cannot be
executed (`DependencyError`, exit 3): `FFMPEG_BINARY` / `FFPROBE_BINARY` name
them, else `PATH`. Version 6.0 is the minimum (PRD 2.1); a development build
(`N-…`, no release number) is taken as current.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from mnp_core.infra.errors import DependencyError

MIN_MAJOR = 6
_VERSION = re.compile(r"version\s+n?(\d+)\.", re.IGNORECASE)
_TIMEOUT_S = 30


@dataclass(frozen=True)
class Tools:
    ffmpeg: str
    ffprobe: str
    #: `ffmpeg -version`'s first line.
    version: str


def _find(env_name: str, default: str) -> str:
    given = os.environ.get(env_name, "").strip()
    candidate = given or default
    found = shutil.which(candidate)
    if not found:
        where = f"{env_name}={given!r}" if given else f"{default!r} on PATH"
        raise DependencyError(
            f"{default} not found ({where}). mnp-produce needs FFmpeg {MIN_MAJOR}.0 or "
            f"newer: install it (Windows: `winget install Gyan.FFmpeg`; macOS: `brew "
            f"install ffmpeg`; Linux: your package manager), or point {env_name} at it."
        )
    return found


def find_tools() -> Tools:
    """FFmpeg and FFprobe, checked runnable and new enough."""
    ffmpeg = _find("FFMPEG_BINARY", "ffmpeg")
    ffprobe = _find("FFPROBE_BINARY", "ffprobe")
    lines = []
    for binary in (ffmpeg, ffprobe):
        try:
            proc = subprocess.run(
                [binary, "-hide_banner", "-version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DependencyError(f"{binary} could not be run: {exc}") from exc
        first = (proc.stdout or proc.stderr or "").splitlines()[:1]
        if proc.returncode != 0 or not first:
            raise DependencyError(f"{binary} -version failed (exit {proc.returncode})")
        lines.append(first[0].strip())
    # A development build (`ffmpeg version N-112345-g…`) has no release
    # number to compare, so the pattern finds none and it is taken.
    match = _VERSION.search(lines[0])
    if match and int(match.group(1)) < MIN_MAJOR:
        raise DependencyError(
            f"{lines[0]}: mnp-produce needs FFmpeg {MIN_MAJOR}.0 or newer. Update it, or "
            "point FFMPEG_BINARY and FFPROBE_BINARY at a newer build."
        )
    return Tools(ffmpeg=ffmpeg, ffprobe=ffprobe, version=lines[0])


@dataclass(frozen=True)
class Stream:
    kind: str  # "video" | "audio" | other
    codec: str
    width: int = 0
    height: int = 0
    sample_rate: int = 0


@dataclass(frozen=True)
class MediaInfo:
    duration_s: float
    streams: tuple[Stream, ...]
    size_bytes: int

    def of(self, kind: str) -> list[Stream]:
        return [s for s in self.streams if s.kind == kind]


def probe(tools: Tools, path: Path) -> MediaInfo:
    """What `path` holds, by `ffprobe`: the authoritative duration (PRD 7.2)."""
    try:
        proc = subprocess.run(
            [
                tools.ffprobe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_TIMEOUT_S * 4,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DependencyError(f"ffprobe could not read {path}: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()[-1:] or ["no output"]
        raise DependencyError(f"ffprobe could not read {path}: {detail[0]}")
    data = json.loads(proc.stdout or "{}")
    streams = tuple(
        Stream(
            kind=str(s.get("codec_type") or ""),
            codec=str(s.get("codec_name") or ""),
            width=int(s.get("width") or 0),
            height=int(s.get("height") or 0),
            sample_rate=int(s.get("sample_rate") or 0),
        )
        for s in data.get("streams") or []
    )
    fmt = data.get("format") or {}
    return MediaInfo(
        duration_s=float(fmt.get("duration") or 0.0),
        streams=streams,
        size_bytes=int(fmt.get("size") or 0),
    )


__all__ = ["MIN_MAJOR", "MediaInfo", "Stream", "Tools", "find_tools", "probe"]
