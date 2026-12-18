"""Hash granularity and stability. PRD sections 4.5 and 10.4.

These tests protect the review-and-edit workflow. If a scene hash moved when
an unrelated field changed, fixing one typo would discard 720 images and
roughly $25 of spend, and operators would simply stop editing.
"""

from __future__ import annotations

import json

from tests.conftest import make_script

from mnp_core.infra.hashing import canonical_json, content_hash, derive_seed, scene_hash
from mnp_core.models.bundle import compute_hashes


class TestCanonicalisation:
    def test_key_order_does_not_matter(self) -> None:
        assert content_hash({"a": 1, "b": 2}) == content_hash({"b": 2, "a": 1})

    def test_whitespace_in_the_source_file_does_not_matter(self) -> None:
        compact = json.loads('{"a":1,"b":[2,3]}')
        pretty = json.loads('{\n  "a": 1,\n  "b": [\n    2,\n    3\n  ]\n}')
        assert content_hash(compact) == content_hash(pretty)

    def test_unicode_normalisation_is_applied(self) -> None:
        """Saving the file from a different editor must not invalidate assets."""
        composed = "Señor"  # U+00F1
        decomposed = "Señor"  # n + combining tilde
        assert composed != decomposed
        assert content_hash({"x": composed}) == content_hash({"x": decomposed})

    def test_non_ascii_survives_serialisation(self) -> None:
        assert "é" in canonical_json({"x": "é"})


class TestSceneHashGranularity:
    def test_narration_change_moves_the_hash(self) -> None:
        a = {"narration": "one", "image_prompt": "p", "characters_in_scene": []}
        b = {**a, "narration": "two"}
        assert scene_hash(a) != scene_hash(b)

    def test_image_prompt_change_moves_the_hash(self) -> None:
        a = {"narration": "one", "image_prompt": "p", "characters_in_scene": []}
        b = {**a, "image_prompt": "q"}
        assert scene_hash(a) != scene_hash(b)

    def test_assembly_only_fields_do_not_move_the_hash(self) -> None:
        """beat_index, emphasis and duration_hint steer assembly, not generation.

        Changing them must not throw away a perfectly good MP3 and JPEG.
        """
        a = {
            "narration": "one",
            "image_prompt": "p",
            "characters_in_scene": [],
            "beat_index": 0,
            "emphasis": "build",
            "duration_hint_s": 12.0,
        }
        b = {**a, "beat_index": 4, "emphasis": "climax", "duration_hint_s": 19.0}
        assert scene_hash(a) == scene_hash(b)


class TestBundleHashes:
    def test_editing_one_scene_moves_exactly_one_hash(self) -> None:
        """The property the whole review workflow rests on."""
        before = make_script()
        payload = before.model_dump(mode="json")
        payload["chapters"][1]["scenes"][2]["narration"] = (
            "A different line entirely, rewritten by hand in the bundle after review."
        )
        payload["plan"]["total_words"] = sum(
            len(s["narration"].split()) for c in payload["chapters"] for s in c["scenes"]
        )
        after = type(before).model_validate(payload)

        h1, h2 = compute_hashes(before), compute_hashes(after)
        changed = {sid for sid, h in h1.scenes.items() if h2.scenes.get(sid) != h}
        edited_id = before.chapters[1].scenes[2].scene_id

        assert changed == {edited_id}
        assert h1.style == h2.style
        assert h1.characters == h2.characters

    def test_every_scene_is_covered(self) -> None:
        script = make_script()
        hashes = compute_hashes(script)
        assert set(hashes.scenes) == {s.scene_id for s in script.scenes}

    def _edited(self, **fields):
        before = make_script()
        payload = before.model_dump(mode="json")
        payload["chapters"][1]["scenes"][2].update(fields)
        payload["plan"]["total_words"] = sum(
            len(s["narration"].split()) for c in payload["chapters"] for s in c["scenes"]
        )
        return before, type(before).model_validate(payload), before.chapters[1].scenes[2]

    @staticmethod
    def _moved(first: dict, second: dict) -> set[str]:
        return {sid for sid, digest in first.items() if second.get(sid) != digest}

    def test_one_narration_edit_moves_one_audio_hash_and_no_image_hash(self) -> None:
        """PRD 10.4: a narration change invalidates that scene's audio, not its image."""
        before, after, scene = self._edited(
            narration="A different line entirely, rewritten by hand in the bundle."
        )
        h1, h2 = compute_hashes(before), compute_hashes(after)
        assert self._moved(h1.audio, h2.audio) == {scene.scene_id}
        assert self._moved(h1.images, h2.images) == set()

    def test_one_image_prompt_edit_moves_one_image_hash_and_no_audio_hash(self) -> None:
        before, after, scene = self._edited(
            image_prompt="a lighthouse keeper at dawn, thick fog, wide shot"
        )
        h1, h2 = compute_hashes(before), compute_hashes(after)
        assert self._moved(h1.images, h2.images) == {scene.scene_id}
        assert self._moved(h1.audio, h2.audio) == set()
        assert self._moved(h1.scenes, h2.scenes) == {scene.scene_id}, "the clip still moves"

    def test_a_cast_change_is_an_image_change(self) -> None:
        before, after, scene = self._edited(characters_in_scene=[])
        h1, h2 = compute_hashes(before), compute_hashes(after)
        assert self._moved(h1.images, h2.images) == {scene.scene_id}
        assert self._moved(h1.audio, h2.audio) == set()

    def test_every_scene_has_both_halves(self) -> None:
        script = make_script()
        hashes = compute_hashes(script)
        ids = {s.scene_id for s in script.scenes}
        assert set(hashes.audio) == ids == set(hashes.images)

    def test_style_edit_moves_only_the_style_hash(self) -> None:
        before = make_script()
        payload = before.model_dump(mode="json")
        payload["style"]["visual_identity"] = "sun-bleached desert, harsh noon light"
        after = type(before).model_validate(payload)

        h1, h2 = compute_hashes(before), compute_hashes(after)
        assert h1.style != h2.style
        assert h1.scenes == h2.scenes


class TestSeedDerivation:
    def test_seeds_are_stable_across_runs(self) -> None:
        """Producing the same bundle twice must yield the same artwork."""
        a = derive_seed("bundle_x", "noh_kiyan", "")
        b = derive_seed("bundle_x", "noh_kiyan", "")
        assert a == b

    def test_different_bundles_diverge(self) -> None:
        assert derive_seed("bundle_x", "noh_kiyan") != derive_seed("bundle_y", "noh_kiyan")

    def test_salt_rerolls_the_look(self) -> None:
        assert derive_seed("b", "c", "") != derive_seed("b", "c", "take2")

    def test_seed_is_in_range(self) -> None:
        for i in range(200):
            assert 0 <= derive_seed("bundle", f"{i:04d}") < 2**31

    def test_per_id_derivation_isolates_scenes(self) -> None:
        """Inserting a scene must not shift any other scene's seed.

        A sequential RNG would renumber the whole stream; per-id hashing does
        not, which is what makes scene insertion cheap (PRD 5.3).
        """
        original = [derive_seed("b", sid) for sid in ("0001", "0002", "0003")]
        with_insert = [derive_seed("b", sid) for sid in ("0001", "0001a", "0002", "0003")]
        assert original == [with_insert[0], *with_insert[2:]]
