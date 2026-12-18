"""The deliverables beside the video. PRD 9.6.

- `chapters.txt`: the paste-ready YouTube chapter list (`00:00 Chapter 1 —
  Title`). Mandatory at this length: four hours without markers is far less
  watchable. Starts are where each published chapter begins in the merged
  file, from the chapters' measured durations.
- `metadata.json`: title, a description carrying the chapter markers, the
  chapters with their starts, the duration, and tags — empty, since the
  contract's `style.genre_tags` is reserved and always written empty.
- `transcript.txt`: the narration, by chapter.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from mnp_core.infra.files import write_text
from mnp_core.models.script import Script


@dataclass(frozen=True)
class Published:
    chapter_id: str
    number: int
    title: str
    path: Path
    seconds: float


def timestamp(seconds: float) -> str:
    """`MM:SS`, or `H:MM:SS` past an hour, as YouTube reads chapter markers."""
    total = int(seconds)
    h, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def starts(chapters: Sequence[Published]) -> list[float]:
    out, at = [], 0.0
    for chapter in chapters:
        out.append(at)
        at += chapter.seconds
    return out


def chapter_markers(chapters: Sequence[Published]) -> str:
    return "\n".join(
        f"{timestamp(at)} Chapter {c.number} — {c.title}"
        for c, at in zip(chapters, starts(chapters), strict=True)
    )


def write_outputs(script: Script, chapters: Sequence[Published], output: Path) -> None:
    markers = chapter_markers(chapters)
    write_text(output / "chapters.txt", markers + "\n")
    total = sum(c.seconds for c in chapters)
    metadata = {
        "title": script.title,
        "description": f"{script.title}\n\n{markers}\n",
        "duration_s": round(total, 3),
        "chapters": [
            {
                "chapter_id": c.chapter_id,
                "number": c.number,
                "title": c.title,
                "start_s": round(at, 3),
                "duration_s": round(c.seconds, 3),
                "file": f"chapters/{c.path.name}",
            }
            for c, at in zip(chapters, starts(chapters), strict=True)
        ],
        # The contract's genre_tags is reserved and written empty (PRD 4.5),
        # so there is no source for tags yet.
        "tags": [],
        "ai_generated": True,
    }
    write_text(
        output / "metadata.json", json.dumps(metadata, indent=2, ensure_ascii=False) + "\n"
    )
    lines = [script.title, "=" * len(script.title), ""]
    for n, chapter in enumerate(script.chapters, start=1):
        heading = f"Chapter {n} — {chapter.title}"
        lines += [heading, "-" * len(heading), ""]
        lines += [scene.narration for scene in chapter.scenes]
        lines.append("")
    write_text(output / "transcript.txt", "\n".join(lines))


__all__ = ["Published", "chapter_markers", "starts", "timestamp", "write_outputs"]
