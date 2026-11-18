"""Canonical hashing for per-asset invalidation. PRD section 8.8.

Hashes are computed per produced asset (one image, one voice line), so
editing one beat's prompt redraws one image rather than the whole reel. The
canonicalisation rules are load-bearing: reformatting `piece.json` by hand,
reordering its keys, or saving it with different Unicode normalisation must
not invalidate a single asset.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from typing import Any

HASH_PREFIX = "sha256:"


def _normalise(value: Any) -> Any:
    """Recursively NFC-normalise strings so that visually identical text hashes alike."""
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, dict):
        return {_normalise(k): _normalise(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalise(v) for v in value]
    return value


def canonical_json(payload: Any) -> str:
    """Serialise deterministically: sorted keys, no incidental whitespace, NFC text."""
    return json.dumps(
        _normalise(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def content_hash(payload: Any) -> str:
    """Return the prefixed sha256 of a payload's canonical serialisation."""
    digest = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
    return f"{HASH_PREFIX}{digest}"


def derive_seed(*parts: str, modulus: int = 2**31) -> int:
    """Derive a stable image seed from piece-scoped identifiers. PRD section 5.3.

    Seeds come from the piece id and slot, never a run id, so producing the
    same piece twice yields identical artwork. Deriving per identifier rather
    than from a sequential RNG means adding a beat never shifts another's seed.
    """
    joined = "|".join(parts)
    digest = hashlib.sha256(joined.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % modulus
