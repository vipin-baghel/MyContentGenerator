"""Captions, timed by construction. PRD 9.6.

A scene's narration starts `lead_in_ms` into its clip and lasts the measured
audio, and its clip starts where `media.chapter.scene_starts` puts it — so the
cues are exact with no forced alignment. A narration longer than two caption
lines is split at sentence, then clause, boundaries into cues of at most
`MAX_CUE_CHARS`, each given a share of the scene's time by its length.

`captions/ch_NN.srt` is each chapter's own, zero-based; `captions.srt` is the
whole video's, each chapter offset by where it starts in the merged file.
"""

from __future__ import annotations

import re
import textwrap
from collections.abc import Sequence
from dataclasses import dataclass

#: Two lines of 42 characters: the usual caption limit.
LINE_CHARS = 42
MAX_CUE_CHARS = 2 * LINE_CHARS
_SENTENCE = re.compile(r"(?<=[.!?…])\s+")
_CLAUSE = re.compile(r"(?<=[,;:—])\s+")


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    text: str


def _pieces(text: str) -> list[str]:
    text = " ".join(text.split())
    if len(text) <= MAX_CUE_CHARS:
        return [text]
    out: list[str] = []
    for sentence in _SENTENCE.split(text):
        if len(sentence) <= MAX_CUE_CHARS:
            out.append(sentence)
            continue
        current = ""
        for clause in _CLAUSE.split(sentence):
            candidate = f"{current} {clause}".strip()
            if len(candidate) <= MAX_CUE_CHARS:
                current = candidate
                continue
            if current:
                out.append(current)
            if len(clause) <= MAX_CUE_CHARS:
                current = clause
            else:
                chunks = textwrap.wrap(clause, MAX_CUE_CHARS)
                out.extend(chunks[:-1])
                current = chunks[-1]
        if current:
            out.append(current)
    # Join neighbours that fit together, so a short sentence is not a flash.
    merged: list[str] = []
    for piece in out:
        if merged and len(merged[-1]) + 1 + len(piece) <= MAX_CUE_CHARS:
            merged[-1] = f"{merged[-1]} {piece}"
        else:
            merged.append(piece)
    return merged


def scene_cues(text: str, start: float, seconds: float) -> list[Cue]:
    """The cues of one scene's narration, spoken from `start` for `seconds`."""
    pieces = _pieces(text)
    total = sum(len(p) for p in pieces) or 1
    cues, at = [], start
    for piece in pieces:
        span = seconds * len(piece) / total
        cues.append(Cue(at, at + span, "\n".join(textwrap.wrap(piece, LINE_CHARS))))
        at += span
    return cues


def _stamp(seconds: float) -> str:
    ms = max(0, round(seconds * 1000))
    h, rest = divmod(ms, 3_600_000)
    m, rest = divmod(rest, 60_000)
    s, ms = divmod(rest, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def srt(cues: Sequence[Cue], *, offset: float = 0.0) -> str:
    blocks = []
    for n, cue in enumerate(cues, start=1):
        blocks.append(
            f"{n}\n{_stamp(cue.start + offset)} --> {_stamp(cue.end + offset)}\n{cue.text}\n"
        )
    return "\n".join(blocks)


__all__ = ["MAX_CUE_CHARS", "Cue", "scene_cues", "srt"]
