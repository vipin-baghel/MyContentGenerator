"""Whether a bundle is a part, and which bundles are its siblings, is read
from the manifests — never from a folder name or the working directory.

`validate .` inside a part saw no siblings (the name of `.` is empty), and a
part copied away from its siblings to produce it elsewhere (PRD 4.6) had
nothing to check its earlier closures against: both stamped a clean part
`fail` (story-bundle-12). And a single-part story whose folder happened to
start with `part_` pulled an unrelated story's scenes into its closure gate
(story-bundle-M1).
"""

from __future__ import annotations

import json
import shutil

from tests.test_runner import full_provider, make_plan, outline_payload, runner
from tests.test_validate import CLOSES_THE_THREAD
from typer.testing import CliRunner

from mnp_core.models.bundle import compress_scene_ids, expand_scene_ids, load_bundle
from mnp_story.bundle import write_bundle
from mnp_story.cli import app
from mnp_story.validate import sibling_bundles, sibling_scene_ids, validate_bundle

cli = CliRunner()


def _story(root):
    """A two-part story whose part one answers its question in part one's
    prose, and part two its own — so part two's record cites part one."""
    from tests.test_renumber_citations import _story as closing_story

    made = closing_story(root.parent)
    if made != root:
        made.rename(root)
    return root


def _closure(result):
    return next(g for g in result.gates.results if g.name == "thread_closure")


def _cites_part_one(path) -> bool:
    """Whether part two's record holds a closure proven in part one."""
    part_one = {
        s["scene_id"]
        for c in json.loads((path.parent / "part_01" / "script.json").read_text("utf-8"))[
            "chapters"
        ]
        for s in c["scenes"]
    }
    ledger = json.loads((path / "continuity.json").read_text("utf-8"))
    return any(t.get("resolved_by_scene_id") in part_one for t in ledger["threads"].values())


class TestAPartKnowsItsStory:
    def test_the_earlier_parts_scenes_are_recorded_in_it(self, tmp_path) -> None:
        root = _story(tmp_path / "saga")
        first, _ = load_bundle(root / "part_01")
        second, _ = load_bundle(root / "part_02")
        ids = [s.scene_id for s in load_bundle(root / "part_01")[1].scenes]
        assert first.part.prior_scene_ids == []
        assert expand_scene_ids(second.part.prior_scene_ids) == ids
        assert second.part.prior_scene_ids == compress_scene_ids(ids)

    def test_validate_dot_inside_a_part(self, tmp_path, monkeypatch) -> None:
        root = _story(tmp_path / "saga")
        monkeypatch.chdir(root / "part_02")
        result = validate_bundle(root / "part_02" / ".." / "part_02", write=False)
        assert _closure(result).passed
        dot = cli.invoke(app, ["validate", ".", "--dry-run"])
        assert "failed in  (" not in dot.output
        assert "thread_closure" not in dot.output

    def test_a_part_copied_alone_still_validates(self, tmp_path) -> None:
        root = _story(tmp_path / "saga")
        assert _cites_part_one(root / "part_02"), "the fixture must cite part one"
        moved = tmp_path / "gpu_box" / "saga_part2"
        shutil.copytree(root / "part_02", moved)
        result = validate_bundle(moved, write=False)
        assert _closure(result).passed, _closure(result).findings

    def test_a_copied_part_still_fails_a_citation_that_is_really_gone(self, tmp_path) -> None:
        root = _story(tmp_path / "saga")
        moved = tmp_path / "elsewhere" / "p2"
        shutil.copytree(root / "part_02", moved)
        data = json.loads((moved / "continuity.json").read_text("utf-8"))
        thread = next(iter(data["threads"].values()))
        thread.update(status="closed", resolved_by_scene_id="0999")
        (moved / "continuity.json").write_text(json.dumps(data), encoding="utf-8")
        assert not _closure(validate_bundle(moved, write=False)).passed

    def test_siblings_are_found_by_story_id(self, tmp_path) -> None:
        root = _story(tmp_path / "saga")
        renamed = root / "the_second_video"
        (root / "part_02").rename(renamed)
        assert sibling_bundles(root / "part_01") == {2: renamed.resolve()}


class TestAFolderNameIsNotAPart:
    def test_an_unrelated_story_beside_it_is_not_its_sibling(self, tmp_path) -> None:
        """M1: `part_time_hero` passed a dangling closure on another story's 0300."""
        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
        )
        result = runner(provider).run("premise")
        hero = tmp_path / "part_time_hero"
        other = tmp_path / "part_zzz_other_story"
        for path in (hero, other):
            write_bundle(path, result, make_plan(2), premise="p", generator="g", models={})
        # The other story holds a 0300; this one's closure cites it.
        data = json.loads((other / "script.json").read_text("utf-8"))
        data["chapters"][0]["scenes"][0]["scene_id"] = "0300"
        (other / "script.json").write_text(json.dumps(data), encoding="utf-8")
        ledger = json.loads((hero / "continuity.json").read_text("utf-8"))
        next(iter(ledger["threads"].values()))["resolved_by_scene_id"] = "0300"
        (hero / "continuity.json").write_text(json.dumps(ledger), encoding="utf-8")

        assert sibling_scene_ids(hero) == []
        assert not _closure(validate_bundle(hero, write=False)).passed
