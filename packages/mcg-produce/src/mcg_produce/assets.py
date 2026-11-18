"""Per-asset invalidation. PRD 8.8.

Every produced asset (one image, one voice line, one rendered clip) is keyed
by a hash of exactly the inputs that make it. A rerun redoes only what
changed: edit one beat's prompt and one image is redrawn and one reel
re-rendered, nothing else. The record is `<piece>/work/hashes.json`.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from mcg_core.infra.files import write_text
from mcg_core.infra.hashing import content_hash


class AssetCache:
    def __init__(self, piece_dir: Path) -> None:
        self.work = piece_dir / "work"
        self.path = self.work / "hashes.json"
        self._lock = threading.Lock()
        try:
            self._hashes: dict[str, str] = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            self._hashes = {}

    @staticmethod
    def key(**inputs: object) -> str:
        return content_hash(inputs)

    def fresh(self, slot: str, key: str, *files: Path) -> bool:
        """Whether `slot` was made from exactly `key` and its files still exist."""
        return self._hashes.get(slot) == key and all(f.is_file() for f in files)

    def record(self, slot: str, key: str) -> None:
        with self._lock:
            self._hashes[slot] = key
            write_text(self.path, json.dumps(self._hashes, indent=2, sort_keys=True) + "\n")

    def forget(self, slot: str) -> None:
        with self._lock:
            if self._hashes.pop(slot, None) is not None:
                write_text(self.path, json.dumps(self._hashes, indent=2, sort_keys=True) + "\n")
