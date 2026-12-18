"""`validate` says what an edit costs, in both renderings, and says it right.

The plan-drift lines printed only under `--renumber`, a deleted scene was
reported nowhere, and the drift in `total_scenes`/`total_words` was hidden
because the repair path had already patched the counts it compared against
(story-bundle-21). And one scene hash covered both halves of a scene, so a
narration typo was reported as "one narration and one image each" — an image
nobody needs to redraw (story-bundle-25). The manifest carries per-scene audio
and image hashes now; a bundle written before them still validates.
"""

from __future__ import annotations

import json

import pytest
from tests.test_runner import full_provider, make_plan, outline_payload, prose, runner
from tests.test_validate import CLOSES_THE_THREAD
from typer.testing import CliRunner

from mnp_core.models.bundle import load_bundle
from mnp_story.bundle import write_bundle
from mnp_story.cli import app
from mnp_story.validate import validate_bundle

cli = CliRunner()


@pytest.fixture
def bundle(tmp_path):
    provider = full_provider(
        outline=[outline_payload(arcs=2)],
        prose=[prose(14)],
        ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
    )
    result = runner(provider).run("premise")
    path = tmp_path / "tide"
    write_bundle(path, result, make_plan(2), premise="p", generator="g", models={})
    return path


def _edit_scene(path, index: int, **fields) -> str:
    data = json.loads((path / "script.json").read_text("utf-8"))
    scene = data["chapters"][0]["scenes"][index]
    scene.update(fields)
    (path / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return scene["scene_id"]


def _delete_scene(path, index: int) -> str:
    data = json.loads((path / "script.json").read_text("utf-8"))
    gone = data["chapters"][0]["scenes"].pop(index)
    (path / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return gone["scene_id"]


def _json(path) -> dict:
    result = cli.invoke(app, ["validate", str(path), "--dry-run", "--json"])
    return json.loads(result.stdout)["bundles"][0]


class TestWhichHalfIsStale:
    def test_a_narration_edit_stales_the_audio_alone(self, bundle) -> None:
        scene = _edit_scene(
            bundle, 2, narration="A rewritten line, fixed by hand after review."
        )
        result = validate_bundle(bundle, write=False)
        assert result.changed_audio == [scene]
        assert result.changed_images == []
        assert result.hashes_split

    def test_an_image_edit_stales_the_image_alone(self, bundle) -> None:
        scene = _edit_scene(bundle, 3, image_prompt="a lighthouse keeper at dawn, fog, wide")
        result = validate_bundle(bundle, write=False)
        assert result.changed_images == [scene]
        assert result.changed_audio == []

    def test_the_human_report_says_so(self, bundle) -> None:
        scene = _edit_scene(
            bundle, 2, narration="A rewritten line, fixed by hand after review."
        )
        out = cli.invoke(app, ["validate", str(bundle), "--dry-run"]).output
        assert f"1 MP3(s) to re-record ({scene})" in out
        assert "no image" in out
        assert "one narration and one image each" not in out

    def test_both_renderings_carry_it(self, bundle) -> None:
        scene = _edit_scene(
            bundle, 2, narration="A rewritten line, fixed by hand after review."
        )
        content = _json(bundle)["content"]
        assert content["changed_audio"] == [scene] and content["changed_images"] == []

    def test_a_manifest_from_before_the_split_still_validates(self, bundle) -> None:
        data = json.loads((bundle / "bundle.json").read_text("utf-8"))
        del data["hashes"]["audio"], data["hashes"]["images"]
        data.pop("manifest_hash")
        (bundle / "bundle.json").write_text(json.dumps(data), encoding="utf-8")
        scene = _edit_scene(
            bundle, 2, narration="A rewritten line, fixed by hand after review."
        )
        result = validate_bundle(bundle)
        assert not result.hashes_split
        assert result.changed_audio == result.changed_images == [scene]
        manifest, _ = load_bundle(bundle)
        assert manifest.hashes.audio, "re-stamped with the split hashes"

    def test_an_old_manifest_says_it_cannot_tell(self, bundle) -> None:
        data = json.loads((bundle / "bundle.json").read_text("utf-8"))
        del data["hashes"]["audio"], data["hashes"]["images"]
        (bundle / "bundle.json").write_text(json.dumps(data), encoding="utf-8")
        _edit_scene(bundle, 2, narration="A rewritten line, fixed by hand after review.")
        out = cli.invoke(app, ["validate", str(bundle), "--dry-run"]).output
        assert "predates per-scene" in out


class TestPlanDriftAndDeletions:
    def test_plan_drift_prints_without_renumber(self, bundle) -> None:
        _edit_scene(bundle, 2, narration="Three words only.")
        out = cli.invoke(app, ["validate", str(bundle), "--dry-run"]).output
        assert "total_words:" in out

    def test_a_deleted_scene_is_named_in_both_renderings(self, bundle) -> None:
        gone = _delete_scene(bundle, 4)
        payload = _json(bundle)
        assert payload["content"]["removed_scenes"] == [gone]
        assert not payload["content"]["unchanged"]
        out = cli.invoke(app, ["validate", str(bundle), "--dry-run"]).output
        assert "removed" in out and gone in out

    def test_the_drift_is_against_the_file_on_disk(self, bundle) -> None:
        """Measured before the repair patched the counts, so they show."""
        before = json.loads((bundle / "script.json").read_text("utf-8"))["plan"]
        _delete_scene(bundle, 4)
        drift = {d["field"]: d for d in _json(bundle)["plan_drift"]}
        assert drift["total_scenes"]["was"] == before["total_scenes"]
        assert drift["total_scenes"]["now"] == before["total_scenes"] - 1
        assert "total_words" in drift

    def test_an_inserted_scene_is_added(self, bundle) -> None:
        data = json.loads((bundle / "script.json").read_text("utf-8"))
        scenes = data["chapters"][0]["scenes"]
        scenes.insert(3, {**scenes[2], "scene_id": scenes[2]["scene_id"] + "a"})
        (bundle / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        result = validate_bundle(bundle, write=False)
        assert result.added_scenes == [scenes[2]["scene_id"] + "a"]
