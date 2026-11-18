"""Stage 4c: the export folder, ready to upload. PRD 8.7.

```
export/<piece>/
    post_01.jpg [post_02.jpg …]
    reel.mp4
    reel_cover.jpg
    captions.srt
    caption_post.txt      caption + blank line + hashtags, ready to paste
    caption_reel.txt
    alt_text.txt
```

Exporting a piece appends it to the account's history (PRD 6.6), once.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from mcg_core import gates
from mcg_core.batchdir import BatchDir
from mcg_core.config import Config
from mcg_core.history import History, HistoryEntry
from mcg_core.infra.files import write_text
from mcg_core.models.piece import Piece


def export_piece(batch: BatchDir, piece: Piece, piece_dir: Path, config: Config) -> Path:
    out = batch.export_dir(piece.piece_id)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    if piece.post:
        for i, slide in enumerate(sorted((piece_dir / "post").glob("slide_*")), 1):
            shutil.copy2(slide, out / f"post_{i:02d}{slide.suffix}")
        write_text(
            out / "caption_post.txt",
            gates.compose_caption(piece.post.caption, piece.post.hashtags) + "\n",
        )
        if piece.post.alt_text:
            write_text(out / "alt_text.txt", piece.post.alt_text + "\n")
    if piece.reel:
        reel = piece_dir / "reel"
        shutil.copy2(reel / "reel.mp4", out / "reel.mp4")
        shutil.copy2(reel / "cover.jpg", out / "reel_cover.jpg")
        shutil.copy2(reel / "captions.srt", out / "captions.srt")
        write_text(
            out / "caption_reel.txt",
            gates.compose_caption(piece.reel.caption, piece.reel.hashtags) + "\n",
        )
    history = History(Path(config.content.history.file))
    if not history.has_piece(piece.batch_id, piece.piece_id):
        history.append(
            HistoryEntry(
                text=piece.quote.text,
                lock_sha256=piece.quote.lock_sha256,
                batch_id=piece.batch_id,
                piece_id=piece.piece_id,
                style_preset=piece.style_preset,
                formats=list(piece.formats),
            )
        )
    return out
