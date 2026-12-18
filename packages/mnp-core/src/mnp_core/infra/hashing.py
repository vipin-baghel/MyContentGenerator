"""Canonical hashing for the bundle manifest. PRD section 4.5.

Hashes are computed per produced artifact, not over the whole bundle, so that
fixing one typo in one narration line regenerates one MP3 instead of discarding
720 images. That granularity is a product requirement (PRD 10.4), which makes
the canonicalisation rules below load-bearing: reformatting `script.json` by
hand, reordering its keys, or saving it with different Unicode normalisation
must not invalidate a single asset.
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


def scene_hash(scene: Any) -> str:
    """Hash the fields of a scene that determine its produced assets.

    Covers narration, image prompt, cast presence, and variant selection. It
    deliberately excludes `beat_index`, `emphasis`, and `duration_hint_s`:
    the first two steer assembly, not generation, and the third is reserved
    (no pass writes it), so changing them must not discard a perfectly good
    MP3 or JPEG.

    This is the scene's clip: it moves when either of its inputs does.
    `audio_hash` and `image_hash` split it, so a narration edit can say it
    invalidates the audio and not the image.
    """
    return content_hash(
        {
            "narration": _get(scene, "narration"),
            "image_prompt": _get(scene, "image_prompt"),
            "characters_in_scene": list(_get(scene, "characters_in_scene") or []),
            "character_variants": dict(_get(scene, "character_variants") or {}),
        }
    )


def audio_hash(scene: Any) -> str:
    """Hash what decides one scene's MP3: its narration, and nothing else.

    Split from `scene_hash` so a typo fixed in one line re-records one MP3
    and buys no image (PRD 10.4). The neighbours' narration a TTS request
    carries as prosodic context (PRD 7.1) is deliberately left out: counting
    it would make every edit re-record three clips, and the context only
    steers delivery, not the words spoken.
    """
    return content_hash({"narration": _get(scene, "narration")})


def image_hash(scene: Any) -> str:
    """Hash what decides one scene's image: the prompt and who is in it.

    The cast and their variants select the reference sheets the image is
    conditioned on, so a changed variant is a changed picture. Narration is
    not here — rewording a line must not re-buy its artwork.
    """
    return content_hash(
        {
            "image_prompt": _get(scene, "image_prompt"),
            "characters_in_scene": list(_get(scene, "characters_in_scene") or []),
            "character_variants": dict(_get(scene, "character_variants") or {}),
        }
    )


def variant_hash(variant: Any) -> str:
    """Hash the fields of a character variant that determine its reference sheets."""
    return content_hash(
        {
            "appearance": _get(variant, "appearance"),
            "identity_cue": _get(variant, "identity_cue"),
        }
    )


def style_hash(style: Any) -> str:
    """Hash the visual style block that conditions every generated image."""
    return content_hash({"visual_identity": _get(style, "visual_identity")})


def _get(obj: Any, field: str) -> Any:
    """Read a field from either a mapping or a model instance."""
    if isinstance(obj, dict):
        return obj.get(field)
    return getattr(obj, field, None)


def derive_seed(*parts: str, modulus: int = 2**31) -> int:
    """Derive a stable image seed from bundle-scoped identifiers. PRD section 8.7.

    Seeds come from the bundle id, never a run id, so producing the same bundle
    twice yields identical artwork — which is what makes "one bundle, many
    productions" usable for A/B testing a voice without the cast changing
    underneath. Deriving per identifier rather than from a sequential RNG means
    inserting or deleting a scene never shifts any other scene's seed.
    """
    joined = "|".join(parts)
    digest = hashlib.sha256(joined.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % modulus
