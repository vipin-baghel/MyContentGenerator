"""The batch folder's records, before the contract. PRD 5.1, 6.2–6.4.

```
<batch>/batch.json        what kind of batch, and its settings
<batch>/request.json      Mode A: the quotes as typed · Mode B: the brief
<batch>/candidates.json   Mode B only: every candidate from every round
<batch>/selection.json    the locked quotes
<batch>/pieces/<id>/piece.json   the contract (models.piece)
```
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 1

Format = Literal["post", "reel"]
Framing = Literal["none", "light", "full"]
Source = Literal["provided", "suggested", "suggested_edited"]


def now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Batch(_Record):
    schema_version: int = SCHEMA_VERSION
    batch_id: str
    mode: Literal["provided", "suggested"]
    created_at: str = Field(default_factory=now)
    formats: list[Format] = Field(default_factory=lambda: ["post", "reel"])
    framing: Framing = "light"
    reel_target_s: float = 25.0
    theme: str = ""
    tone: str = ""
    audience: str = ""


class ProvidedQuote(_Record):
    text: str
    attribution: str | None = None


class Request(_Record):
    """What the operator asked for, kept as asked."""

    mode: Literal["provided", "suggested"]
    quotes: list[ProvidedQuote] = Field(default_factory=list)
    theme: str = ""
    tone: str = ""
    audience: str = ""
    avoid: list[str] = Field(default_factory=list)
    count: int = 0


class HistoryMatch(_Record):
    text: str
    used_on: str
    similarity: float


class Candidate(_Record):
    n: int
    round: int
    text: str
    angle: str = ""
    tone: list[str] = Field(default_factory=list)
    fits: list[Format] = Field(default_factory=list)
    cliche_risk: Literal["low", "medium", "high"] = "medium"
    resembles_known: str | None = None
    #: Set when the model added an attribution, which was stripped (PRD 6.3).
    attribution_stripped: bool = False
    history_match: HistoryMatch | None = None


class Round(_Record):
    round: int
    created_at: str = Field(default_factory=now)
    backend: str
    model: str
    count: int
    like: list[int] = Field(default_factory=list)
    note: str = ""


class CandidateSet(_Record):
    schema_version: int = SCHEMA_VERSION
    rounds: list[Round] = Field(default_factory=list)
    candidates: list[Candidate] = Field(default_factory=list)

    def by_number(self) -> dict[int, Candidate]:
        return {c.n: c for c in self.candidates}


class LockedQuote(_Record):
    piece_id: str
    text: str
    attribution: str | None = None
    source: Source
    lock_sha256: str
    candidate: int | None = None
    formats: list[Format] = Field(default_factory=lambda: ["post", "reel"])
    history_match: HistoryMatch | None = None


class Selection(_Record):
    schema_version: int = SCHEMA_VERSION
    locked_at: str = Field(default_factory=now)
    quotes: list[LockedQuote] = Field(default_factory=list)
