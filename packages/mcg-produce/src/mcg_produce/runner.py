"""`mcg-produce run`: a batch's pieces, from piece.json to the export folder.

1. Every piece's gates run again (PRD 6.7); a failing piece is skipped.
2. Images (GPU, one at a time through ComfyUI) and voices (CPU) are made
   concurrently: ComfyUI is started once for the batch, not per piece.
3. Each piece's post and reel are rendered and verified, then exported.

A failed piece never fails the batch (PRD 9): `run_summary.json` says what
happened to each, and the exit status is non-zero if any failed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from mcg_core import gates
from mcg_core.batchdir import SUMMARY_FILE, BatchDir, write_json
from mcg_core.config import Config
from mcg_core.infra.errors import McgError
from mcg_core.models.batch import now
from mcg_core.models.piece import Piece, list_pieces, read_piece
from mcg_core.styles import StylePreset
from mcg_produce.assets import AssetCache
from mcg_produce.export import export_piece
from mcg_produce.images import ImageRenderer, image_slots
from mcg_produce.media import Tools, find_tools
from mcg_produce.post import render_post
from mcg_produce.reel import render_reel, voice_beats
from mcg_produce.tts import Voice

log = logging.getLogger(__name__)

Progress = Callable[[str], None]


@dataclass
class PieceOutcome:
    piece_id: str
    status: str = "pending"  # done | failed | skipped
    reason: str = ""
    export: str = ""
    reel_s: float = 0.0
    slides: int = 0
    min_contrast: float = 0.0
    seconds: float = 0.0
    notes: list[str] = field(default_factory=list)


@dataclass
class Produced:
    pieces: list[PieceOutcome]
    comfyui: str
    image_seconds: list[float]

    @property
    def failed(self) -> bool:
        return any(p.status == "failed" for p in self.pieces)


def _load(batch: BatchDir, only: list[str] | None) -> list[tuple[Path, Piece]]:
    pieces = [(p, read_piece(p)) for p in list_pieces(batch.path)]
    if only:
        known = {piece.piece_id for _, piece in pieces}
        unknown = sorted(set(only) - known)
        if unknown:
            raise McgError(f"no planned piece {unknown} in {batch.path}")
        pieces = [(p, piece) for p, piece in pieces if piece.piece_id in only]
    return pieces


def produce(
    batch: BatchDir,
    *,
    config: Config,
    styles: dict[str, StylePreset],
    only: list[str] | None = None,
    formats: list[str] | None = None,
    force_slots: dict[str, set[str]] | None = None,
    voice_override: str | None = None,
    progress: Progress = print,
    tools: Tools | None = None,
    renderer: ImageRenderer | None = None,
    voice: Voice | None = None,
) -> Produced:
    batch.require()
    loaded = _load(batch, only)
    if not loaded:
        raise McgError(f"{batch.path} has no planned pieces: run `mcg-content plan` first")
    tools = tools or find_tools()
    renderer = renderer or ImageRenderer(config, styles)
    voice = voice or Voice(config)
    force_slots = force_slots or {}
    outcomes: dict[str, PieceOutcome] = {}
    ready: list[tuple[Path, Piece, AssetCache]] = []

    for path, piece in loaded:
        outcome = outcomes.setdefault(piece.piece_id, PieceOutcome(piece.piece_id))
        if formats:
            piece.post = piece.post if "post" in formats else None
            piece.reel = piece.reel if "reel" in formats else None
        if voice_override and piece.reel:
            piece.reel.voice = voice_override
        report = gates.run_gates(piece, config, styles)
        if report.status == "fail":
            outcome.status, outcome.reason = (
                "skipped",
                "; ".join(f.message for f in report.failed()),
            )
            progress(f"  skip  {piece.piece_id}: gates failed ({outcome.reason})")
            continue
        ready.append((path.parent, piece, AssetCache(path.parent)))

    def images() -> None:
        for piece_dir, piece, cache in ready:
            for slot in image_slots(piece, config):
                if outcomes[piece.piece_id].status == "failed":
                    break
                try:
                    forced = slot.slot in force_slots.get(piece.piece_id, set())
                    started = time.monotonic()
                    renderer.draw(piece, piece_dir, slot, cache, force=forced)
                    took = time.monotonic() - started
                    if took > 1:
                        progress(f"  image {piece.piece_id} {slot.slot} ({took:.0f}s)")
                except McgError as exc:
                    _fail(outcomes[piece.piece_id], exc, progress)

    def voices() -> None:
        for piece_dir, piece, cache in ready:
            if not piece.reel:
                continue
            try:
                voice_beats(
                    piece,
                    piece_dir,
                    voice,
                    config,
                    cache,
                    speed=config.tts.speed,
                    voice_id=piece.reel.voice or config.tts.voice,
                )
                progress(f"  voice {piece.piece_id} ({len(piece.reel.beats)} lines)")
            except McgError as exc:
                _fail(outcomes[piece.piece_id], exc, progress)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(images), pool.submit(voices)]
            for job in jobs:
                job.result()
    finally:
        state = renderer.server_state
        renderer.close()

    for piece_dir, piece, cache in ready:
        outcome = outcomes[piece.piece_id]
        if outcome.status == "failed":
            continue
        started = time.monotonic()
        style = styles[piece.style_preset]
        try:
            contrasts = []
            if piece.post:
                slides = render_post(piece, piece_dir, style, config)
                outcome.slides = len(slides)
                contrasts += [s.report.contrast for s in slides]
                progress(
                    f"  post  {piece.piece_id} ({len(slides)} slide{'s' * (len(slides) > 1)})"
                )
            if piece.reel:
                result = render_reel(piece, piece_dir, style, config, voice, tools, cache)
                outcome.reel_s = round(result.duration_s, 2)
                contrasts += [r.contrast for r in result.text_reports]
                if result.speed != config.tts.speed:
                    outcome.notes.append(
                        f"voice sped to {result.speed:.2f} to stay under the cap"
                    )
                progress(
                    f"  reel  {piece.piece_id} ({result.duration_s:.1f}s, "
                    f"{result.loudness_lufs:.1f} LUFS)"
                )
            outcome.min_contrast = round(min(contrasts), 2) if contrasts else 0.0
            outcome.export = str(export_piece(batch, piece, piece_dir, config))
            outcome.status = "done"
        except McgError as exc:
            _fail(outcome, exc, progress)
        outcome.seconds = round(time.monotonic() - started, 1)

    produced = Produced(
        pieces=[outcomes[piece.piece_id] for _, piece in loaded],
        comfyui=state,
        image_seconds=[round(s, 1) for s in renderer.timings],
    )
    write_json(
        batch.path / SUMMARY_FILE,
        {
            "finished_at": now(),
            "comfyui": produced.comfyui,
            "image_seconds": produced.image_seconds,
            "pieces": [o.__dict__ for o in produced.pieces],
        },
    )
    return produced


def _fail(outcome: PieceOutcome, exc: Exception, progress: Progress) -> None:
    outcome.status, outcome.reason = "failed", str(exc)
    progress(f"  FAIL  {outcome.piece_id}: {exc}")
