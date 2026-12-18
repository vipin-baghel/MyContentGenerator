"""A bundle id is unique across stories and always fits the contract.

Every part's folder is `part_NN`, and the id was taken from the folder, so
part one of every multi-part story was `part_01` — the id production seeds
images from and tells stories apart by (PRD 8.7, 10.4) (story-bundle-6). And
the id was never bounded above: an `-o` folder over eighty characters passed
the dry run and crashed the bundle write after the whole run was paid for
(story-bundle-26).
"""

from __future__ import annotations

import json

from tests.test_parts import make_plan as part_plan
from tests.test_parts import run as run_parts
from tests.test_runner import full_provider, make_plan, outline_payload, runner

from mnp_core.models.bundle import load_bundle
from mnp_story.bundle import MAX_BUNDLE_ID, write_bundle, write_story
from mnp_story.validate import validate_bundle

LONG = "every_lantern_he_snuffs_makes_him_stronger_and_costs_him_a_year_of_his_life_opus_hi"


def _single(path):
    result = runner(full_provider(outline=[outline_payload(arcs=2)])).run("p")
    write_bundle(path, result, make_plan(2), premise="p", generator="g", models={})
    return path


def _ids(path) -> tuple[str, str]:
    script = json.loads((path / "script.json").read_text(encoding="utf-8"))
    manifest = json.loads((path / "bundle.json").read_text(encoding="utf-8"))
    return script["bundle_id"], manifest["bundle_id"]


class TestPartsOfDifferentStories:
    def test_part_one_of_two_stories_differ(self, tmp_path) -> None:
        result = run_parts()
        for name in ("alpha", "beta"):
            write_story(
                tmp_path / name, result, part_plan(), premise="p", generator="g", models={}
            )
        alpha, _ = _ids(tmp_path / "alpha" / "part_01")
        beta, _ = _ids(tmp_path / "beta" / "part_01")
        assert alpha == "alpha_part_01" and beta == "beta_part_01"

    def test_script_and_manifest_agree_and_load(self, tmp_path) -> None:
        write_story(
            tmp_path / "saga", run_parts(), part_plan(), premise="p", generator="g", models={}
        )
        for part in ("part_01", "part_02"):
            script_id, manifest_id = _ids(tmp_path / "saga" / part)
            assert script_id == manifest_id
            manifest, _ = load_bundle(tmp_path / "saga" / part)
            assert manifest.part.story_id == "saga"


class TestTheContractsBound:
    def test_a_long_folder_name_still_writes(self, tmp_path) -> None:
        assert len(LONG) > MAX_BUNDLE_ID
        path = _single(tmp_path / LONG)
        script_id, manifest_id = _ids(path)
        assert script_id == manifest_id
        assert len(script_id) <= MAX_BUNDLE_ID
        load_bundle(path)

    def test_two_long_names_sharing_a_prefix_stay_apart(self, tmp_path) -> None:
        first = _single(tmp_path / f"{LONG}_one")
        second = _single(tmp_path / f"{LONG}_two")
        assert _ids(first)[0] != _ids(second)[0]

    def test_a_long_story_names_its_parts_within_the_bound(self, tmp_path) -> None:
        write_story(
            tmp_path / LONG, run_parts(), part_plan(), premise="p", generator="g", models={}
        )
        script_id, _ = _ids(tmp_path / LONG / "part_02")
        assert len(script_id) <= MAX_BUNDLE_ID
        assert script_id.endswith("_part_02")

    def test_a_short_name_is_still_padded(self, tmp_path) -> None:
        assert _ids(_single(tmp_path / "x"))[0] == "x_story"


class TestAnExistingIdIsNeverRewritten:
    def test_validate_keeps_an_old_style_part_id(self, tmp_path) -> None:
        path = _single(tmp_path / "legacy")
        for name in ("script.json", "bundle.json"):
            data = json.loads((path / name).read_text(encoding="utf-8"))
            data["bundle_id"] = "part_01"
            (path / name).write_text(json.dumps(data, indent=2), encoding="utf-8")
        validate_bundle(path)
        assert _ids(path) == ("part_01", "part_01")
