"""`show` reads a bundle through the checks `validate` and `audit` make.

PRD 11.2: a missing or malformed `bundle.json`, a `bundle_id` that does not
match, or a newer `bundle_version` is a `BundleError` (exit 12) from
`validate`, `audit` and `show` alike. `show` checked only for `--what gates`,
so every other view printed such a bundle and exited 0. Its other failures
were raw too: a story root's blueprint was an "[Errno 2]", an unreadable
`story_bible.json` "unexpected PermissionError" (exit 1), and `--what chapter`
with no `script.json` another errno.

An outline written for review has no `bundle.json` and is still shown, and a
story root's blueprint is its first part's: every part holds the whole
story's.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from tests.test_parts import make_plan as part_plan
from tests.test_parts import run as run_parts
from typer.testing import CliRunner

from mnp_story.bundle import write_story
from mnp_story.cli import SHOW_WHAT, app

cli = CliRunner()

#: Each view that reads a bundle, with what it needs to be asked. Not
#: `checkpoint`, which reads the story's checkpoint and reports a bundle it
#: cannot read rather than refusing (`tests/test_show_checkpoint.py`).
VIEWS = [["--what", w] for w in SHOW_WHAT if w not in ("chapter", "checkpoint")] + [
    ["--what", "chapter", "--chapter", "ch_01"]
]


def _show(path, *args):
    return cli.invoke(app, ["show", str(path), *args, "--json"])


def _error(result, code: int = 12) -> dict:
    assert result.exit_code == code, result.output
    body = json.loads(result.stdout)
    assert body["exit_code"] == code
    assert "Traceback" not in result.output
    return body


def _manifest(bundle: Path) -> dict:
    return json.loads((bundle / "bundle.json").read_text("utf-8"))


def _write_manifest(bundle: Path, data: dict) -> None:
    (bundle / "bundle.json").write_text(json.dumps(data), encoding="utf-8")


class TestEveryViewRefusesWhatValidateRefuses:
    @pytest.mark.parametrize("view", VIEWS)
    def test_a_newer_bundle_version(self, story_bundle, view) -> None:
        data = _manifest(story_bundle)
        data["bundle_version"] += 1
        _write_manifest(story_bundle, data)
        body = _error(_show(story_bundle, *view))
        assert body["error"] == "BundleError" and "bundle_version" in body["detail"]

    @pytest.mark.parametrize("view", VIEWS)
    def test_a_missing_manifest(self, story_bundle, view) -> None:
        (story_bundle / "bundle.json").unlink()
        body = _error(_show(story_bundle, *view))
        assert body["error"] == "BundleError" and "bundle.json" in body["detail"]

    @pytest.mark.parametrize("view", VIEWS)
    def test_a_malformed_manifest(self, story_bundle, view) -> None:
        (story_bundle / "bundle.json").write_text("{not json", encoding="utf-8")
        body = _error(_show(story_bundle, *view))
        assert body["error"] == "BundleError" and "malformed" in body["detail"]

    @pytest.mark.parametrize("view", VIEWS)
    def test_a_bundle_id_the_script_disagrees_with(self, story_bundle, view) -> None:
        data = _manifest(story_bundle)
        data["bundle_id"] = "someone_elses_bundle"
        _write_manifest(story_bundle, data)
        body = _error(_show(story_bundle, *view))
        assert body["error"] == "BundleError" and "bundle_id" in body["detail"]

    def test_the_plain_rendering_says_so_too(self, story_bundle) -> None:
        (story_bundle / "bundle.json").unlink()
        result = cli.invoke(app, ["show", str(story_bundle), "--what", "cast"])
        assert result.exit_code == 12
        assert "BundleError" in result.output and "Traceback" not in result.output

    def test_an_untouched_bundle_still_shows(self, story_bundle) -> None:
        for view in VIEWS:
            result = _show(story_bundle, *view)
            assert result.exit_code == 0, (view, result.output)


class TestClearErrors:
    def test_a_chapter_with_no_script(self, story_bundle) -> None:
        (story_bundle / "script.json").unlink()
        body = _error(_show(story_bundle, "--what", "chapter", "--chapter", "ch_01"))
        assert body["error"] == "BundleError"
        assert "missing script.json" in body["detail"]
        assert "Errno" not in body["detail"]

    def test_an_unreadable_bible_is_a_bundle_error(self, story_bundle, monkeypatch) -> None:
        target = story_bundle / "story_bible.json"
        original = Path.read_text

        def denied(self, *args, **kwargs):
            if self == target:
                raise PermissionError(13, "Permission denied", str(self))
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", denied)
        body = _error(_show(story_bundle, "--what", "bible"))
        assert body["error"] == "BundleError"
        assert "cannot be read" in body["detail"] and "unexpected" not in body["detail"]

    def test_a_bundle_without_its_blueprint_names_the_file(self, story_bundle) -> None:
        (story_bundle / "story_bible.json").unlink()
        body = _error(_show(story_bundle, "--what", "cast"), code=2)
        assert "story_bible.json" in body["detail"] and "Errno" not in body["detail"]

    def test_no_folder_at_all_is_a_usage_error(self, tmp_path) -> None:
        for view in VIEWS:
            body = _error(_show(tmp_path / "absent", *view), code=2)
            assert body["error"] == "UsageError"


class TestWhereTheBlueprintIsRead:
    @pytest.fixture
    def saga(self, tmp_path) -> Path:
        root = tmp_path / "saga"
        write_story(root, run_parts(), part_plan(), premise="p", generator="g", models={})
        return root

    @pytest.mark.parametrize("what", ["bible", "cast", "outline", "threads"])
    def test_a_story_root_shows_the_whole_storys(self, saga, what) -> None:
        result = _show(saga, "--what", what)
        assert result.exit_code == 0, result.output
        from_root = json.loads(result.stdout)[what]
        from_part = json.loads(_show(saga / "part_01", "--what", what).stdout)[what]
        assert from_root == from_part

    def test_a_story_root_with_a_broken_part_is_refused(self, saga) -> None:
        data = _manifest(saga / "part_02")
        data["bundle_version"] += 1
        _write_manifest(saga / "part_02", data)
        body = _error(_show(saga, "--what", "bible"))
        assert "bundle_version" in body["detail"]

    def test_an_outline_for_review_needs_no_manifest(self, story_bundle, tmp_path) -> None:
        review = tmp_path / "review"
        review.mkdir()
        for name in ("story_bible.json", "outline.json"):
            shutil.copy(story_bundle / name, review / name)
        for what in ("bible", "cast", "outline", "threads"):
            assert _show(review, "--what", what).exit_code == 0, what
        # The views that read a bundle still need one.
        assert _error(_show(review, "--what", "gates"))["error"] == "BundleError"


class TestAMissingScriptIsStale:
    """B17: `validation_problem` skipped a missing contract file, so `show
    --what gates` called a bundle with no `script.json` a trustworthy pass."""

    def test_gates_names_the_missing_script(self, story_bundle) -> None:
        (story_bundle / "script.json").unlink()
        result = _show(story_bundle, "--what", "gates")
        assert result.exit_code == 0, result.output
        stamp = json.loads(result.stdout)["gates"][0]
        assert stamp["stale"] and "script.json is missing" in stamp["stale"]

    def test_the_plain_rendering_marks_it_stale(self, story_bundle) -> None:
        (story_bundle / "script.json").unlink()
        out = cli.invoke(
            app, ["show", str(story_bundle), "--what", "gates"], env={"COLUMNS": "300"}
        ).output
        assert "stale" in out and "script.json is missing" in out
