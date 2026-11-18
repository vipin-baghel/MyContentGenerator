"""The account's history: every quote ever exported. PRD 6.6.

Append-only JSON lines. Written by `mcg-produce` on export, not on plan, so
planned-but-abandoned pieces do not count. Read by `mcg-content` to flag a
repeat (never to drop one) and to steer suggestions away from it, and by
both to spread style presets.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mcg_core import text
from mcg_core.models.batch import HistoryMatch, now

log = logging.getLogger(__name__)


class HistoryEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str
    lock_sha256: str
    batch_id: str
    piece_id: str
    style_preset: str = ""
    formats: list[str] = Field(default_factory=list)
    exported_at: str = Field(default_factory=now)


class History:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def entries(self) -> list[HistoryEntry]:
        if not self.path.is_file():
            return []
        out = []
        for number, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                out.append(HistoryEntry.model_validate(json.loads(line)))
            except (json.JSONDecodeError, ValidationError):
                log.warning("%s line %d is not a history entry; skipped", self.path, number)
        return out

    def append(self, entry: HistoryEntry) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(entry.model_dump_json() + "\n")

    def has_piece(self, batch_id: str, piece_id: str) -> bool:
        return any(e.batch_id == batch_id and e.piece_id == piece_id for e in self.entries())

    def closest(self, quote: str, threshold: float) -> HistoryMatch | None:
        """The most similar earlier quote at or above `threshold`, or None."""
        best: tuple[float, HistoryEntry] | None = None
        for entry in self.entries():
            score = similarity_or_exact(quote, entry)
            if score >= threshold and (best is None or score > best[0]):
                best = (score, entry)
        if best is None:
            return None
        score, entry = best
        return HistoryMatch(
            text=entry.text, used_on=entry.exported_at[:10], similarity=round(score, 3)
        )

    def recent_texts(self, limit: int = 200) -> list[str]:
        return [e.text for e in self.entries()[-limit:]]

    def recent_presets(self, limit: int = 7) -> list[str]:
        return [e.style_preset for e in self.entries()[-limit:] if e.style_preset]


def similarity_or_exact(quote: str, entry: HistoryEntry) -> float:
    if text.lock_hash(quote) == entry.lock_sha256:
        return 1.0
    return text.similarity(quote, entry.text)
