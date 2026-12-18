"""`mnp-story validate` — re-checking a hand-edited bundle. PRD 11.2.

Editing the prose by hand is a supported operation: the whole boundary exists
so a story can be read and fixed before production spends fifty dollars
against it. What makes it supported rather than dangerous is that an edit
leaves three things stale at once — the gate verdict, the per-artifact hashes,
and `validated_at` — and `mnp-produce` refuses a bundle whose `script.json` is
newer than its last validation.

So the property that matters most here is the round trip: edit, validate,
and `load_bundle` accepts it again. Everything else is detail around that.

Offline throughout — validation costs nothing, which is the point.
"""

from __future__ import annotations

import json
import os
import time

import pytest
from tests.test_runner import full_provider, make_plan, outline_payload, runner
from typer.testing import CliRunner

from mnp_core.infra.errors import BundleError
from mnp_core.models.bundle import load_bundle
from mnp_story.bundle import write_bundle
from mnp_story.cli import app
from mnp_story.validate import load_sidecars, rederive_plan, validate_bundle

cli = CliRunner()

#: The stub prose is uniform enough to trip the soft gates every time, so a
#: fixture bundle is `pass_with_warnings` at best. What it must not be is
#: structurally broken, or every test here would be reading the same failure.
#: Closing the one registered thread is what makes it structurally clean.
CLOSES_THE_THREAD = {
    "protagonist_tier": "E",
    "threads": [
        {
            "label": "what it wants",
            "status": "closed",
            "resolved_by_scene_id": "0002",
        }
    ],
}


@pytest.fixture
def bundle(tmp_path):
    """A complete, structurally clean bundle on disk, as a run leaves it."""
    provider = full_provider(
        outline=[outline_payload(arcs=2)],
        # Second chapter adds nothing: re-closing a thread against a scene in
        # another chapter is a correction, not a second closure.
        ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
    )
    result = runner(provider).run("premise")
    path = tmp_path / "abundle"
    write_bundle(
        path,
        result,
        make_plan(2),
        premise="premise",
        generator="mnp-story test",
        models={"chapter": "m"},
    )
    return path


def edit_narration(path, *, chapter=0, scene=2, text=None) -> str:
    """Change one line the way an operator would, and return its scene id."""
    script_path = path / "script.json"
    data = json.loads(script_path.read_text(encoding="utf-8"))
    target = data["chapters"][chapter]["scenes"][scene]
    target["narration"] = text or (
        "She counted the tide against the rope and found the arithmetic had "
        "never once been in her favour."
    )
    script_path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    _age(script_path)
    return target["scene_id"]


def _age(path, seconds: int = 60) -> None:
    """Push an mtime clearly past the staleness check's slack.

    `_MTIME_SLACK` deliberately absorbs a second so that filesystem timestamp
    granularity cannot make a freshly written bundle look edited. A test that
    writes and checks in the same millisecond lands inside that window, which
    says nothing either way — a real edit-and-forget is minutes stale.
    """
    now = time.time() + seconds
    os.utime(path, (now, now))


class TestTheRoundTrip:
    """Edit, validate, and production accepts it again."""

    def test_an_edited_bundle_is_refused_until_validated(self, bundle) -> None:
        edit_narration(bundle)
        with pytest.raises(BundleError, match="modified"):
            load_bundle(bundle)

    def test_validating_makes_it_acceptable_again(self, bundle) -> None:
        edit_narration(bundle)
        validate_bundle(bundle)
        manifest, _ = load_bundle(bundle)
        assert manifest.validated_at is not None

    def test_the_stamp_postdates_the_script_it_stamps(self, bundle) -> None:
        """Taken before the write, every validation would look edited-since."""
        edit_narration(bundle)
        result = validate_bundle(bundle)
        mtime = (bundle / "script.json").stat().st_mtime
        assert result.manifest.validated_at.timestamp() >= mtime - 1

    def test_validating_twice_is_idempotent(self, bundle) -> None:
        edit_narration(bundle)
        validate_bundle(bundle)
        assert validate_bundle(bundle).unchanged


class TestChangeDetection:
    def test_an_untouched_bundle_reports_nothing_changed(self, bundle) -> None:
        assert validate_bundle(bundle, write=False).unchanged

    def test_one_edited_line_is_one_changed_scene(self, bundle) -> None:
        """The granularity the whole hashing scheme exists for."""
        scene_id = edit_narration(bundle)
        result = validate_bundle(bundle, write=False)
        assert result.changed_scenes == [scene_id]

    def test_an_edited_appearance_stales_only_that_character(self, bundle) -> None:
        data = json.loads((bundle / "script.json").read_text(encoding="utf-8"))
        data["characters"][0]["appearance"] = (
            "a narrow woman in a salt-bleached coat, hair cut short at the jaw"
        )
        (bundle / "script.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        result = validate_bundle(bundle, write=False)
        assert result.changed_variants == [f"{data['characters'][0]['character_id']}/v1"]
        assert not result.changed_scenes

    def test_an_edited_style_stales_everything(self, bundle) -> None:
        data = json.loads((bundle / "script.json").read_text(encoding="utf-8"))
        data["style"]["visual_identity"] = "ink wash, cold palette, heavy rain"
        (bundle / "script.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        assert validate_bundle(bundle, write=False).style_changed


class TestPlanRederivation:
    def test_word_counts_follow_the_prose(self, bundle) -> None:
        edit_narration(bundle, text="Three words only.")
        drifted = dict(
            (name, new) for name, _, new in validate_bundle(bundle, write=False).plan_drift
        )
        assert "total_words" in drifted

    def test_the_request_is_not_re_planned(self, bundle) -> None:
        """An edit says nothing about how long the operator wants the video."""
        before = json.loads((bundle / "script.json").read_text(encoding="utf-8"))
        edit_narration(bundle, text="Three words only.")
        validate_bundle(bundle)
        after = json.loads((bundle / "script.json").read_text(encoding="utf-8"))
        for field in ("target_duration_s", "words_per_minute", "assembly_overhead_s"):
            assert after["plan"][field] == before["plan"][field], field

    def test_rederive_is_a_no_op_on_an_untouched_script(self, bundle) -> None:
        _, script = load_bundle(bundle, require_validated=False)
        assert rederive_plan(script)[1] == []


class TestDryRun:
    def test_nothing_is_written(self, bundle) -> None:
        edit_narration(bundle)
        before = (bundle / "bundle.json").read_text(encoding="utf-8")
        result = validate_bundle(bundle, write=False)
        assert not result.written
        assert (bundle / "bundle.json").read_text(encoding="utf-8") == before

    def test_it_still_refuses_afterwards(self, bundle) -> None:
        edit_narration(bundle)
        validate_bundle(bundle, write=False)
        with pytest.raises(BundleError):
            load_bundle(bundle)


class TestRenumbering:
    """`--renumber` is destructive, opt-in, and the only sanctioned path.

    Scene ids are identities (PRD 5.3): every MP3, image and clip is keyed on
    them. Renumbering does not move those assets, it orphans them. It exists
    because the alternative — a hand-rolled script that renumbers the script
    and not the manifest — is worse.
    """

    @pytest.fixture
    def roomy(self, tmp_path):
        """A bundle with slack above the contract's 20-scene floor.

        The default fixture sits exactly on it, so deleting one scene puts
        the script below a minimum that has nothing to do with renumbering.
        """
        from tests.test_runner import prose

        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            prose=[prose(14)],
            ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
        )
        result = runner(provider).run("premise")
        path = tmp_path / "roomy"
        write_bundle(
            path,
            result,
            make_plan(2),
            premise="premise",
            generator="g",
            models={},
        )
        return path

    def _ids(self, path):
        data = json.loads((path / "script.json").read_text(encoding="utf-8"))
        return [s["scene_id"] for c in data["chapters"] for s in c["scenes"]]

    def _drop_a_scene(self, path, index: int = 1):
        data = json.loads((path / "script.json").read_text(encoding="utf-8"))
        del data["chapters"][0]["scenes"][index]
        (path / "script.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def test_nothing_is_renumbered_without_the_flag(self, bundle) -> None:
        before = self._ids(bundle)
        result = validate_bundle(bundle, write=True)
        assert result.renumbered == {}
        assert self._ids(bundle) == before

    def test_a_deletion_leaves_a_gap_that_validate_can_still_read(self, roomy) -> None:
        """The repair path: a hand edit must not lock the repair tool out.

        Deleting a scene desynchronises `plan.total_scenes`, which the
        contract cross-checks. A strict load refuses the bundle, and
        `validate` is the command whose job is to fix exactly that.
        """
        self._drop_a_scene(roomy)
        before = len(self._ids(roomy))

        result = validate_bundle(roomy, write=False)

        assert result.gates is not None, "it opened and gated the bundle"
        assert result.script.plan.total_scenes == before, "counts now match the prose"

    def test_a_gap_is_closed_when_asked(self, roomy) -> None:
        self._drop_a_scene(roomy)
        result = validate_bundle(roomy, renumber=True)

        ids = self._ids(roomy)
        assert ids == [f"{i:04d}" for i in range(1, len(ids) + 1)]
        assert result.renumbered, "the mapping records what moved"

    def test_it_reports_every_id_it_moved(self, roomy) -> None:
        """Each entry is a downstream artifact that will be paid for again."""
        # Dropping the very first scene shifts every one that follows, so
        # the whole script is orphaned — the worst case, and the one worth
        # stating in a number before an operator types the flag.
        self._drop_a_scene(roomy, index=0)
        result = validate_bundle(roomy, write=False, renumber=True)
        assert len(result.renumbered) == len(self._ids(roomy))

    def test_the_hashes_follow_the_new_ids(self, roomy) -> None:
        """Otherwise the manifest promises artifacts for ids that are gone."""
        self._drop_a_scene(roomy)
        validate_bundle(roomy, renumber=True)
        manifest, script = load_bundle(roomy)
        assert set(manifest.hashes.scenes) == {s.scene_id for s in script.scenes}

    def test_the_command_says_what_it_destroyed(self, roomy) -> None:
        self._drop_a_scene(roomy)
        out = cli.invoke(app, ["validate", str(roomy), "--renumber"]).output
        assert "renumbered" in out
        assert "orphaned" in out

    def test_real_corruption_is_still_refused(self, roomy) -> None:
        """Forgiving plan drift must not forgive a duplicate identity."""
        data = json.loads((roomy / "script.json").read_text(encoding="utf-8"))
        scenes = data["chapters"][0]["scenes"]
        scenes[1]["scene_id"] = scenes[0]["scene_id"]
        (roomy / "script.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        with pytest.raises(BundleError, match="contract validation"):
            validate_bundle(roomy, write=False, renumber=True)


class TestSidecars:
    def test_all_three_are_read(self, bundle) -> None:
        found = load_sidecars(bundle)
        assert found.bible and found.outline and found.ledger
        assert found.plans, "chapter plans carry the chapter-to-arc mapping"

    def test_a_bundle_copied_without_work_still_validates(self, bundle) -> None:
        for plan_file in (bundle / ".work").glob("*.plan.json"):
            plan_file.unlink()
        assert validate_bundle(bundle, write=False).gates is not None

    def test_a_story_missing_its_last_arc_does_not_validate_clean(self, tmp_path) -> None:
        """A single-part bundle answers to the whole outline, not to the arcs
        left in its script. Scoped by the script, deleting arc_3 deferred the
        question due there and moved the final tier to arc_2's — both passed."""
        result = runner(full_provider(outline=[outline_payload(arcs=3)]), arcs=3).run("p")
        path = tmp_path / "abundle"
        write_bundle(path, result, make_plan(3), premise="p", generator="g", models={})
        script_path = path / "script.json"
        data = json.loads(script_path.read_text(encoding="utf-8"))
        data["chapters"] = data["chapters"][:-1]
        script_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

        outcome = validate_bundle(path, write=False)
        assert "arc_3" in outcome.inputs.arcs_in_scope
        assert outcome.inputs.expected_end_tier == "C"
        failed = {g.name for g in outcome.gates.structural_failures}
        assert failed == {"escalation", "thread_closure"}

    def test_a_corrupt_sidecar_is_an_error_not_an_absence(self, bundle) -> None:
        """The two call for different fixes, so they must not look alike."""
        (bundle / "outline.json").write_text("{ not json", encoding="utf-8")
        with pytest.raises(BundleError, match="do not parse"):
            validate_bundle(bundle, write=False)

    def test_a_broken_contract_is_refused_rather_than_re_stamped(self, bundle) -> None:
        data = json.loads((bundle / "script.json").read_text(encoding="utf-8"))
        data["chapters"][0]["scenes"][0]["scene_id"] = data["chapters"][0]["scenes"][1][
            "scene_id"
        ]
        (bundle / "script.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        with pytest.raises(BundleError, match="contract validation"):
            validate_bundle(bundle, write=False)


class TestSkippedGatesAreNotPasses:
    """A structural gate that could not run must not read as one that passed."""

    def _strip(self, bundle, *names) -> None:
        for name in names:
            (bundle / name).unlink()

    def test_the_verdict_degrades_when_evidence_is_missing(self, bundle) -> None:
        self._strip(bundle, "continuity.json", "outline.json", "story_bible.json")
        result = validate_bundle(bundle, write=False)
        assert not result.structural_gates_ran
        assert result.verdict != "pass"

    def test_the_reasons_are_named(self, bundle) -> None:
        self._strip(bundle, "continuity.json")
        result = validate_bundle(bundle, write=False)
        assert any("escalation" in m for m in result.inputs.missing)

    def test_the_degrade_never_upgrades_a_failure(self, bundle) -> None:
        """It only ever softens `pass`. A structural failure stays a failure."""
        data = json.loads((bundle / "continuity.json").read_text(encoding="utf-8"))
        for thread in data["threads"].values():
            thread["status"] = "open"
            thread["resolved_by_scene_id"] = ""
        (bundle / "continuity.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        assert validate_bundle(bundle, write=False).verdict == "fail"


class TestCommand:
    def test_a_clean_bundle_exits_zero(self, bundle) -> None:
        result = cli.invoke(app, ["validate", str(bundle), "--dry-run"])
        assert result.exit_code == 0, result.output

    def test_a_structural_failure_exits_eleven(self, bundle) -> None:
        """Same contract as `generate`: CI must not ship an unshippable story."""
        data = json.loads((bundle / "continuity.json").read_text(encoding="utf-8"))
        for thread in data["threads"].values():
            thread["status"] = "open"
            thread["resolved_by_scene_id"] = ""
        (bundle / "continuity.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        result = cli.invoke(app, ["validate", str(bundle), "--dry-run"])
        assert result.exit_code == 11
        assert "thread_closure" in result.output

    def test_a_missing_bundle_is_reported_not_traced(self, tmp_path) -> None:
        result = cli.invoke(app, ["validate", str(tmp_path / "absent")])
        assert result.exit_code != 0
        assert "Traceback" not in result.output

    def test_the_changed_scene_is_named_in_the_output(self, bundle) -> None:
        scene_id = edit_narration(bundle)
        result = cli.invoke(app, ["validate", str(bundle), "--dry-run"])
        assert scene_id in result.output


class TestShortOutputNames:
    """`-o out/x` used to reach the Script constructor and come back as a
    pydantic traceback — after the run had been paid for, which is the least
    recoverable moment possible for a complaint about a directory name."""

    def _write(self, tmp_path, name):
        from tests.test_runner import full_provider

        result = runner(full_provider(outline=[outline_payload(arcs=2)])).run("p")
        path = tmp_path / name
        write_bundle(
            path,
            result,
            make_plan(2),
            premise="p",
            generator="g",
            models={},
        )
        return path

    @pytest.mark.parametrize("name", ["x", "ab"])
    def test_a_short_directory_name_still_writes(self, tmp_path, name) -> None:
        path = self._write(tmp_path, name)
        assert (path / "script.json").is_file()

    def test_the_padded_id_is_recorded_consistently(self, tmp_path) -> None:
        """bundle.json and script.json must agree, or the manifest is a lie."""
        path = self._write(tmp_path, "x")
        script = json.loads((path / "script.json").read_text(encoding="utf-8"))
        manifest = json.loads((path / "bundle.json").read_text(encoding="utf-8"))
        assert script["bundle_id"] == "x_story"
        assert manifest["part"]["story_id"] == "x_story"

    def test_an_ordinary_name_is_untouched(self, tmp_path) -> None:
        path = self._write(tmp_path, "tidecaller")
        script = json.loads((path / "script.json").read_text(encoding="utf-8"))
        assert script["bundle_id"] == "tidecaller"
