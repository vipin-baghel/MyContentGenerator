"""`validate`'s repair path forgives the script's plan counts, and nothing else.

Deleting a scene by hand puts `plan.total_scenes` out of step, a strict load
refuses the bundle, and `validate` is the tool that repairs exactly that. Its
fallback used to catch every load failure and parse the manifest itself, so it
skipped the manifest checks `load_bundle` makes: a renamed `bundle_id` or a
`bundle_version` from a newer validator was re-stamped `OK`, and a missing or
malformed `bundle.json` was a traceback with nothing on stdout under `--json`
(story-bundle-3).
"""

from __future__ import annotations

import json

import pytest
from tests.test_runner import full_provider, make_plan, outline_payload, prose, runner
from tests.test_validate import CLOSES_THE_THREAD
from typer.testing import CliRunner

from mnp_core.infra.errors import BundleError
from mnp_story.bundle import write_bundle
from mnp_story.cli import app
from mnp_story.validate import validate_bundle

cli = CliRunner()


@pytest.fixture
def roomy(tmp_path):
    """A bundle with scenes to spare, so one can be deleted."""
    provider = full_provider(
        outline=[outline_payload(arcs=2)],
        prose=[prose(14)],
        ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
    )
    result = runner(provider).run("premise")
    path = tmp_path / "roomy"
    write_bundle(path, result, make_plan(2), premise="p", generator="g", models={})
    return path


def _edit(path, name, change) -> None:
    data = json.loads((path / name).read_text(encoding="utf-8"))
    change(data)
    (path / name).write_text(json.dumps(data, indent=2), encoding="utf-8")


def _drop_scene(data) -> None:
    del data["chapters"][0]["scenes"][5]


class TestTheManifestIsStillVetted:
    def test_a_renamed_bundle_id_is_refused(self, roomy) -> None:
        _edit(roomy, "script.json", lambda d: d.update(bundle_id="renamed_story"))
        with pytest.raises(BundleError, match="bundle_id mismatch"):
            validate_bundle(roomy)

    def test_even_when_the_plan_counts_drifted_too(self, roomy) -> None:
        """The fallback path: it used to skip this check entirely."""

        def both(data) -> None:
            _drop_scene(data)
            data["bundle_id"] = "renamed_story"

        _edit(roomy, "script.json", both)
        before = (roomy / "bundle.json").read_bytes()
        with pytest.raises(BundleError, match="bundle_id mismatch"):
            validate_bundle(roomy)
        assert (roomy / "bundle.json").read_bytes() == before, "nothing re-stamped"

    def test_a_newer_bundle_version_is_refused(self, roomy) -> None:
        _edit(roomy, "script.json", _drop_scene)
        _edit(roomy, "bundle.json", lambda d: d.update(bundle_version=2))
        with pytest.raises(BundleError, match="newer than this reader"):
            validate_bundle(roomy)
        assert json.loads((roomy / "bundle.json").read_text("utf-8"))["bundle_version"] == 2

    def test_a_missing_manifest_is_a_bundle_error(self, roomy) -> None:
        _edit(roomy, "script.json", _drop_scene)
        (roomy / "bundle.json").unlink()
        with pytest.raises(BundleError, match=r"missing bundle\.json"):
            validate_bundle(roomy)

    def test_a_malformed_manifest_is_a_bundle_error(self, roomy) -> None:
        _edit(roomy, "script.json", _drop_scene)
        _edit(roomy, "bundle.json", lambda d: d["gates"].update(quality="passed"))
        with pytest.raises(BundleError, match="malformed manifest"):
            validate_bundle(roomy)

    def test_the_drift_it_exists_to_forgive_is_still_forgiven(self, roomy) -> None:
        _edit(roomy, "script.json", _drop_scene)
        result = validate_bundle(roomy, write=False)
        assert result.script.plan.total_scenes == 27


class TestUnderJsonAFailureIsAnAnswer:
    @pytest.mark.parametrize(
        "breakage",
        [
            lambda p: (p / "bundle.json").unlink(),
            lambda p: _edit(p, "bundle.json", lambda d: d["gates"].update(quality="passed")),
            lambda p: _edit(p, "script.json", lambda d: d.update(bundle_id="renamed")),
        ],
        ids=["missing", "malformed", "mismatched"],
    )
    def test_the_error_object_is_on_stdout(self, roomy, breakage) -> None:
        _edit(roomy, "script.json", _drop_scene)
        breakage(roomy)
        result = cli.invoke(app, ["validate", str(roomy), "--json"])
        assert result.exit_code == BundleError.exit_code
        payload = json.loads(result.stdout)
        assert payload["error"] == "BundleError"
        assert payload["exit_code"] == BundleError.exit_code
