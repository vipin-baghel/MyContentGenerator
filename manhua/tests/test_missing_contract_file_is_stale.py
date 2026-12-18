"""A stamp beside a missing contract file vouches for nothing.

`validation_problem` skipped a contract file that was not there, so a bundle
whose `script.json` had gone read as validated and trustworthy — to `show
--what gates` (`stale: null`) and to every web screen that asks it. It is a
problem now, and the web says so in its own words (`library.stale_reason`,
kind `missing`) rather than calling the script edited.
"""

from __future__ import annotations

from mnp_core.models.bundle import load_bundle, validation_problem
from mnp_web.library import read_bundle, stale_reason


def test_a_missing_script_is_a_problem(story_bundle) -> None:
    manifest, _ = load_bundle(story_bundle)
    assert validation_problem(story_bundle, manifest) is None
    (story_bundle / "script.json").unlink()
    problem = validation_problem(story_bundle, manifest)
    assert problem is not None and "script.json is missing" in problem


def test_a_missing_manifest_file_is_a_problem(story_bundle) -> None:
    """The manifest in hand, the file gone: nothing on disk is vouched for."""
    manifest, _ = load_bundle(story_bundle)
    (story_bundle / "bundle.json").unlink()
    problem = validation_problem(story_bundle, manifest)
    assert problem is not None and "bundle.json is missing" in problem


def test_the_web_calls_it_missing_not_edited(story_bundle) -> None:
    (story_bundle / "script.json").unlink()
    info = read_bundle(story_bundle.parent, story_bundle)
    assert info.stale
    reason = stale_reason(info)
    assert reason is not None and reason.kind == "missing"
    assert "script.json is missing" in reason.sentence
    assert "edited" not in reason.sentence
