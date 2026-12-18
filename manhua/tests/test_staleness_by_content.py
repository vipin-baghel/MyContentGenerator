"""A bundle is stale when its content changed, not when its clock moved.

`validation_problem` refused any bundle whose contract files' mtimes were past
`validated_at`, so an unedited bundle copied the way PRD 4.6 moves them —
`cp -r`, `scp` without `-p`, a git checkout — was refused on the machine
without `mnp-story` to re-validate it (story-bundle-13). And `generate` took
its stamp before writing the files it vouches for, so a write slowed past the
one-second slack left a fresh bundle looking edited (story-bundle-20).

Content decides now: `script.json` against the manifest's script hash,
`bundle.json` against its own seal. The mtime is only the fast path.
"""

from __future__ import annotations

import json
import os
import shutil
import time

import pytest
from tests.test_runner import full_provider, make_plan, outline_payload, runner
from tests.test_validate import CLOSES_THE_THREAD

from mnp_core.infra.errors import BundleError
from mnp_core.models.bundle import (
    BundleManifest,
    load_bundle,
    manifest_digest,
    validation_problem,
)
from mnp_story.bundle import write_bundle
from mnp_story.validate import validate_bundle


@pytest.fixture
def bundle(tmp_path):
    provider = full_provider(
        outline=[outline_payload(arcs=2)],
        ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
    )
    result = runner(provider).run("premise")
    path = tmp_path / "abundle"
    write_bundle(path, result, make_plan(2), premise="p", generator="g", models={})
    return path


def _later(path, seconds: int = 3600) -> None:
    moment = time.time() + seconds
    os.utime(path, (moment, moment))


class TestACopyIsNotAnEdit:
    def test_moved_mtimes_on_unchanged_files_are_trusted(self, bundle) -> None:
        for name in ("script.json", "bundle.json"):
            _later(bundle / name)
        manifest, _ = load_bundle(bundle)
        assert validation_problem(bundle, manifest) is None

    def test_a_copy_that_drops_timestamps_loads(self, bundle, tmp_path) -> None:
        copy = tmp_path / "gpu" / "abundle"
        shutil.copytree(bundle, copy, copy_function=shutil.copyfile)
        for name in ("script.json", "bundle.json"):
            _later(copy / name)
        load_bundle(copy)

    def test_a_validated_bundle_copies_too(self, bundle) -> None:
        validate_bundle(bundle)
        for name in ("script.json", "bundle.json"):
            _later(bundle / name)
        load_bundle(bundle)


class TestAnEditIsStillAnEdit:
    def test_an_edited_script_is_refused(self, bundle) -> None:
        data = json.loads((bundle / "script.json").read_text("utf-8"))
        data["chapters"][0]["scenes"][0]["narration"] = "An entirely new line, by hand."
        (bundle / "script.json").write_text(json.dumps(data), encoding="utf-8")
        _later(bundle / "script.json")
        with pytest.raises(BundleError, match="no longer what was validated"):
            load_bundle(bundle)

    def test_a_hand_edited_manifest_is_refused(self, bundle) -> None:
        """Flipping the verdict by hand is not a re-validation."""
        data = json.loads((bundle / "bundle.json").read_text("utf-8"))
        data["gates"]["quality"] = "pass"
        data["validator"] = "a text editor"
        (bundle / "bundle.json").write_text(json.dumps(data), encoding="utf-8")
        _later(bundle / "bundle.json")
        with pytest.raises(BundleError, match=r"bundle\.json was modified"):
            load_bundle(bundle)

    def test_a_manifest_sealed_before_seals_falls_back_to_its_mtime(self, bundle) -> None:
        data = json.loads((bundle / "bundle.json").read_text("utf-8"))
        data.pop("manifest_hash")
        (bundle / "bundle.json").write_text(json.dumps(data), encoding="utf-8")
        _later(bundle / "bundle.json")
        with pytest.raises(BundleError):
            load_bundle(bundle)

    def test_an_unmoved_clock_needs_no_reading(self, bundle) -> None:
        """The fast path: a script no newer than the stamp is not even parsed."""
        manifest, _ = load_bundle(bundle)
        (bundle / "script.json").write_text("{ not json", encoding="utf-8")
        stamp = manifest.validated_at.timestamp()
        os.utime(bundle / "script.json", (stamp, stamp))
        assert validation_problem(bundle, manifest) is None


class TestTheSeal:
    def test_every_writer_seals_the_manifest(self, bundle) -> None:
        manifest = BundleManifest.model_validate_json((bundle / "bundle.json").read_text())
        assert manifest.manifest_hash == manifest_digest(manifest)
        validate_bundle(bundle)
        manifest = BundleManifest.model_validate_json((bundle / "bundle.json").read_text())
        assert manifest.manifest_hash == manifest_digest(manifest)


class TestTheRunStampsAfterItWrites:
    def test_a_slow_write_does_not_make_a_fresh_bundle_stale(
        self, tmp_path, monkeypatch
    ) -> None:
        from mnp_core.infra import files

        real = files.replace

        def slow(tmp, target, **kw):
            if target.name == "continuity.json":
                time.sleep(1.3)  # a reader holding it open, or a virus scan
            return real(tmp, target, **kw)

        # Every bundle writer moves its file into place through this one.
        monkeypatch.setattr(files, "replace", slow)
        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
        )
        result = runner(provider).run("premise")
        path = tmp_path / "slow"
        write_bundle(path, result, make_plan(2), premise="p", generator="g", models={})

        manifest, _ = load_bundle(path)
        for name in ("script.json", "continuity.json"):
            assert manifest.validated_at.timestamp() >= (path / name).stat().st_mtime, name
        # One moment for both: "never re-stamped since the run" still reads so.
        assert manifest.validated_at == manifest.generated_at
