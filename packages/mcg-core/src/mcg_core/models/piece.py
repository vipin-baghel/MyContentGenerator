"""`piece.json`: the contract between `mcg-content` and `mcg-produce`. PRD 5.2.

Everything production needs is here: every word on screen, every voiceover
line, every image prompt subject. `mcg-produce` never reads the batch's
other files for content, and never calls an LLM.

The locked quote appears literally in every slot that shows or speaks it
(`role: quote`); `gates.verbatim` holds each to `quote.text`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mcg_core.infra.errors import BundleError
from mcg_core.infra.files import write_text
from mcg_core.models.batch import SCHEMA_VERSION, Format, Framing, Source, now

PIECE_FILE = "piece.json"


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Quote(_Record):
    text: str
    attribution: str | None = None
    source: Source
    lock_sha256: str


class Layout(_Record):
    align: Literal["center", "left"] = "center"
    #: Words of the slide's text drawn in the accent colour. Spelling and
    #: order of the text are never touched by emphasis.
    emphasis: list[str] = Field(default_factory=list)


class Slide(_Record):
    role: Literal["hook", "quote", "cta"]
    text: str
    #: What the background shows, filled into the style preset's prompt
    #: template. None: the slide reuses the previous slide's background.
    image_subject: str | None = None
    seed: int | None = None
    layout: Layout = Field(default_factory=Layout)
    #: Shown under the text in a smaller size (the quote's attribution).
    attribution: str | None = None


class PostPlan(_Record):
    kind: Literal["single", "carousel"] = "single"
    size: tuple[int, int] = (1080, 1350)
    slides: list[Slide]
    caption: str
    hashtags: list[str] = Field(default_factory=list)
    alt_text: str = ""


class Beat(_Record):
    id: str
    role: Literal["hook", "body", "quote", "cta"]
    #: Spoken by the voice. For `quote` beats, a run of the locked quote.
    vo: str
    #: Shown on screen. Shorter than `vo` except on `quote` beats.
    on_screen: str
    image_subject: str | None = None
    seed: int | None = None
    emphasis: list[str] = Field(default_factory=list)


class Cover(_Record):
    text: str
    from_beat: str


class ReelPlan(_Record):
    target_s: float
    framing: Framing
    voice: str = "am_michael"
    beats: list[Beat]
    cover: Cover
    caption: str
    hashtags: list[str] = Field(default_factory=list)
    #: The planner's runtime estimate from word counts (PRD 6.5).
    estimated_s: float = 0.0


class Edit(_Record):
    at: str = Field(default_factory=now)
    by: Literal["mcg-produce", "operator"] = "mcg-produce"
    what: str


class Provenance(_Record):
    backend: str = ""
    model: str = ""
    planned_at: str = Field(default_factory=now)
    gates: Literal["pass", "warn", "fail", "unchecked"] = "unchecked"
    gate_notes: list[str] = Field(default_factory=list)
    edits: list[Edit] = Field(default_factory=list)


class Piece(_Record):
    schema_version: int = SCHEMA_VERSION
    piece_id: str
    batch_id: str
    quote: Quote
    formats: list[Format]
    style_preset: str
    seed_salt: str = ""
    post: PostPlan | None = None
    reel: ReelPlan | None = None
    provenance: Provenance = Field(default_factory=Provenance)


def piece_path(batch_dir: Path, piece_id: str) -> Path:
    return batch_dir / "pieces" / piece_id / PIECE_FILE


def read_piece(path: Path) -> Piece:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise BundleError(f"no piece at {path}") from None
    except json.JSONDecodeError as exc:
        raise BundleError(f"{path} is not valid JSON: {exc}") from None
    version = data.get("schema_version") if isinstance(data, dict) else None
    if isinstance(version, int) and version > SCHEMA_VERSION:
        raise BundleError(
            f"{path} is schema version {version}; this program reads up to {SCHEMA_VERSION}"
        )
    try:
        return Piece.model_validate(data)
    except ValidationError as exc:
        raise BundleError(f"{path} does not match the piece contract:\n{exc}") from None


def write_piece(path: Path, piece: Piece) -> None:
    write_text(path, piece.model_dump_json(indent=2) + "\n")


def list_pieces(batch_dir: Path) -> list[Path]:
    root = batch_dir / "pieces"
    if not root.is_dir():
        return []
    return sorted(p / PIECE_FILE for p in root.iterdir() if (p / PIECE_FILE).is_file())
