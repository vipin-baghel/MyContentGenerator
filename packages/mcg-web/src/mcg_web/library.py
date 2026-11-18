"""Reading batches for the screens. Never writes.

A batch is a folder directly under the batches root holding `batch.json`.
Names reaching the server from a URL are checked as plain folder names
(`safe_name`) and resolved under the root, never joined blindly.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from mcg_core.batchdir import SUMMARY_FILE, BatchDir
from mcg_core.infra.errors import McgError
from mcg_core.models.batch import Batch, CandidateSet, Selection
from mcg_core.models.piece import Piece, list_pieces, read_piece

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
MEDIA_SUFFIXES = {".jpg", ".jpeg", ".png", ".mp4", ".srt", ".txt"}


def safe_name(name: str) -> bool:
    return bool(NAME.match(name)) and ".." not in name


@dataclass
class PieceView:
    piece: Piece
    folder: Path
    exported: bool
    post_slides: list[str] = field(default_factory=list)  # paths relative to the batch
    reel: str = ""
    cover: str = ""
    image_slots: dict[str, str] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return self.piece.piece_id


@dataclass
class BatchView:
    name: str
    path: Path
    batch: Batch | None
    problem: str = ""
    candidates: CandidateSet | None = None
    selection: Selection | None = None
    pieces: list[PieceView] = field(default_factory=list)
    summary: dict | None = None

    @property
    def stage(self) -> str:
        if self.batch is None:
            return "unreadable"
        if self.batch.mode == "suggested" and self.selection is None:
            return "pick"
        locked = len(self.selection.quotes) if self.selection else 0
        if len(self.pieces) < locked:
            return "plan"
        if any(not p.exported for p in self.pieces):
            return "produce"
        return "done"

    @property
    def stage_label(self) -> str:
        return {
            "pick": "pick quotes",
            "plan": "ready to plan",
            "produce": "ready to produce",
            "done": "produced",
            "unreadable": "unreadable",
        }[self.stage]

    @property
    def thumbs(self) -> list[str]:
        out = []
        for p in self.pieces:
            if p.post_slides:
                out.append(p.post_slides[0])
            elif p.cover:
                out.append(p.cover)
        return out[:6]


class Library:
    def __init__(self, root: Path) -> None:
        self.root = root

    def batch_path(self, name: str) -> Path | None:
        if not safe_name(name):
            return None
        path = (self.root / name).resolve()
        if path.parent != self.root.resolve() or not (path / "batch.json").is_file():
            return None
        return path

    def names(self) -> list[str]:
        if not self.root.is_dir():
            return []
        found = [p for p in self.root.iterdir() if p.is_dir() and (p / "batch.json").is_file()]
        found.sort(key=lambda p: (p / "batch.json").stat().st_mtime, reverse=True)
        return [p.name for p in found if safe_name(p.name)]

    def all(self) -> list[BatchView]:
        return [self.read(n) for n in self.names()]

    def read(self, name: str) -> BatchView:
        path = self.batch_path(name)
        if path is None:
            raise KeyError(name)
        bd = BatchDir(path)
        try:
            view = BatchView(name, path, bd.batch())
        except McgError as exc:
            return BatchView(name, path, None, problem=str(exc))
        try:
            view.candidates = bd.candidates() if bd.has_candidates() else None
            view.selection = bd.selection() if bd.has_selection() else None
            view.pieces = [self._piece(path, p) for p in list_pieces(path)]
            summary = path / SUMMARY_FILE
            view.summary = (
                json.loads(summary.read_text(encoding="utf-8")) if summary.is_file() else None
            )
        except (McgError, json.JSONDecodeError) as exc:
            view.problem = str(exc)
        return view

    def _piece(self, batch: Path, piece_json: Path) -> PieceView:
        piece = read_piece(piece_json)
        folder = piece_json.parent
        rel = lambda p: p.relative_to(batch).as_posix()  # noqa: E731
        view = PieceView(
            piece=piece,
            folder=folder,
            exported=(batch / "export" / piece.piece_id).is_dir(),
            post_slides=[rel(p) for p in sorted((folder / "post").glob("slide_*"))],
        )
        reel = folder / "reel" / "reel.mp4"
        cover = folder / "reel" / "cover.jpg"
        view.reel = rel(reel) if reel.is_file() else ""
        view.cover = rel(cover) if cover.is_file() else ""
        images = folder / "work" / "images"
        if images.is_dir():
            for img in sorted(images.glob("*.png")):
                view.image_slots[img.stem.replace("_", ".", 1)] = rel(img)
        return view

    def piece(self, name: str, piece_id: str) -> tuple[BatchView, PieceView]:
        view = self.read(name)
        for p in view.pieces:
            if p.id == piece_id:
                return view, p
        raise KeyError(piece_id)

    def media(self, name: str, rel: str) -> Path | None:
        """A file inside a batch, safe to send: a known media type, inside the
        batch folder, not through a link out of it."""
        root = self.batch_path(name)
        if root is None or "\\" in rel or rel.startswith("/"):
            return None
        path = (root / rel).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            return None
        if path.suffix.lower() not in MEDIA_SUFFIXES or not path.is_file():
            return None
        return path
