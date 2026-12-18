"""Running FFmpeg. PRD 9.1, 10.6.

FFmpeg through `subprocess` is the assembly backend. Every invocation writes
its own log under `logs/ffmpeg/`, and a non-zero exit is a `RenderError`
(exit 7) carrying the log's last 20 lines, which is where FFmpeg says what
went wrong. Arguments are a list, never a shell string, so a chapter title or
a path with a quote in it is never re-parsed.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

from mnp_core.infra.errors import RenderError
from mnp_core.infra.files import write_text

from mnp_produce.media.probe import Tools

#: How many lines of a failed invocation's log a `RenderError` repeats.
TAIL_LINES = 20


def run_ffmpeg(
    tools: Tools,
    args: Sequence[str | Path],
    *,
    log: Path | None = None,
    what: str = "ffmpeg",
    timeout_s: float | None = None,
    cwd: Path | None = None,
) -> str:
    """Run `ffmpeg <args>` and return its stderr (where FFmpeg reports, the
    loudness pass's JSON included). Raises `RenderError` on a non-zero exit."""
    argv = [tools.ffmpeg, "-hide_banner", "-nostdin", *map(str, args)]
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
            cwd=cwd,
        )
    except subprocess.TimeoutExpired as exc:
        raise RenderError(f"{what}: ffmpeg did not finish in {timeout_s:.0f} s") from exc
    except OSError as exc:
        raise RenderError(f"{what}: ffmpeg could not be run: {exc}") from exc
    stderr = proc.stderr or ""
    if log is not None:
        log.parent.mkdir(parents=True, exist_ok=True)
        write_text(log, " ".join(argv) + "\n\n" + stderr)
    if proc.returncode != 0:
        tail = "\n".join(stderr.strip().splitlines()[-TAIL_LINES:])
        where = f" (log: {log})" if log is not None else ""
        raise RenderError(f"{what}: ffmpeg exited {proc.returncode}{where}\n{tail}")
    return stderr


def concat_list(entries: Sequence[Path], target: Path) -> Path:
    """An FFmpeg concat-demuxer list of `entries`, written to `target`.

    Each path is absolute and single-quoted, with a quote inside escaped as
    the demuxer wants (`'\\''`), so a project path holding a space or a quote
    still reads."""
    lines = ["ffconcat version 1.0"]
    for entry in entries:
        text = str(Path(entry).resolve()).replace("\\", "/").replace("'", "'\\''")
        lines.append(f"file '{text}'")
    write_text(target, "\n".join(lines) + "\n")
    return target


__all__ = ["TAIL_LINES", "concat_list", "run_ffmpeg"]
