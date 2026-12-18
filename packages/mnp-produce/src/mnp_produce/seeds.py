"""Seeds derive from the bundle, never the run. PRD 8.7.

    character_seed = sha256(bundle_id + "|" + character_id + "|" + seed_salt) mod 2**31
    scene_seed     = sha256(bundle_id + "|" + scene_id     + "|" + seed_salt) mod 2**31
    retry_seed(n)  = sha256(<base seed> + "|retry|" + str(n))         mod 2**31

Producing one bundle twice therefore draws the same cast and the same images
— what makes one bundle, many productions usable for A/B-testing a voice or
an image provider — and an inserted or deleted scene shifts no other scene's
seed. `image.seed_salt` rerolls a whole bundle on purpose. Every look
(variant) of a character shares the character's seed, which keeps the face
across an outfit change (PRD 8.3).
"""

from __future__ import annotations

import hashlib

MODULUS = 2**31


def _seed(text: str) -> int:
    return int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest(), "big") % MODULUS


def character_seed(bundle_id: str, character_id: str, salt: str = "") -> int:
    return _seed(f"{bundle_id}|{character_id}|{salt}")


def scene_seed(bundle_id: str, scene_id: str, salt: str = "") -> int:
    return _seed(f"{bundle_id}|{scene_id}|{salt}")


def retry_seed(base: int, attempt: int) -> int:
    """The seed of retry `attempt` (1, 2, …) of a draw seeded `base`."""
    return _seed(f"{base}|retry|{attempt}")


__all__ = ["MODULUS", "character_seed", "retry_seed", "scene_seed"]
