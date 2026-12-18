"""A story root's parts are the bundles whose manifests say so, and nothing else.

`validate <story>` globbed `part_*/script.json`, so Windows Explorer's
"part_01 - Copy" was validated as a third part — and under `--renumber` its
scene-id map, keyed by the same old ids, overwrote the real part one's, which
came out numbered from 0242. A backup that sorted first stood in for part one
in part two's closure check. A scene id shared by two parts passed, and
`--renumber` carried it through. And a story root was re-stamped part by part,
so a failure in part two came after part one had been rewritten, with nothing
saying so. Parts are now found by manifest (`mnp_core.models.parts`), a part
claimed twice is refused, a stranger is left alone and said so, and every part
is checked before any is written.
"""

from __future__ import annotations

import json
import shutil

import pytest
from tests.test_renumber_citations import _script, _story
from typer.testing import CliRunner

from mnp_core.infra.errors import BundleError
from mnp_core.models.bundle import BundleManifest, seal_manifest
from mnp_core.models.parts import find_parts
from mnp_story.cli import app
from mnp_story.validate import part_bundles, validate_bundle, validate_story

cli = CliRunner()


def _bytes(root) -> dict[str, bytes]:
    """Every contract file of every part, to prove nothing was written."""
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*.json"))
        if ".work" not in p.parts
    } | {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*.txt"))}


def _restamp_part(folder, **changes) -> None:
    """Change the manifest's `part` and seal it again, as a writer would."""
    path = folder / "bundle.json"
    manifest = BundleManifest.model_validate_json(path.read_text(encoding="utf-8"))
    manifest = manifest.model_copy(update={"part": manifest.part.model_copy(update=changes)})
    path.write_text(
        json.dumps(seal_manifest(manifest).model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )


def _ids(folder) -> list[str]:
    return [s["scene_id"] for c in _script(folder)["chapters"] for s in c["scenes"]]


class TestABackupCopyOfAPart:
    """B1: Explorer's "part_01 - Copy" beside the parts."""

    def test_it_is_refused_as_a_second_part_one(self, tmp_path) -> None:
        root = _story(tmp_path)
        shutil.copytree(root / "part_01", root / "part_01 - Copy")
        with pytest.raises(BundleError, match="claimed by more than one folder") as caught:
            validate_story(root)
        assert "part_01 - Copy/" in str(caught.value) and "part_01/" in str(caught.value)

    def test_renumber_is_refused_and_nothing_is_scrambled(self, tmp_path) -> None:
        root = _story(tmp_path)
        shutil.copytree(root / "part_01", root / "part_01 - Copy")
        before = _bytes(root)
        with pytest.raises(BundleError, match="claimed by more than one folder"):
            validate_story(root, renumber=True)
        assert _bytes(root) == before, "not one file of any part was rewritten"
        assert _ids(root / "part_01")[0] == "0001"

    def test_the_command_says_so_in_both_renderings(self, tmp_path) -> None:
        root = _story(tmp_path)
        shutil.copytree(root / "part_01", root / "part_01 - Copy")
        as_json = cli.invoke(app, ["validate", str(root), "--renumber", "--json"])
        assert as_json.exit_code == 12
        payload = json.loads(as_json.stdout)
        assert payload["error"] == "BundleError"
        assert "part_01 - Copy/" in payload["detail"]
        plain = cli.invoke(app, ["validate", str(root)])
        assert plain.exit_code == 12
        assert "claimed by more than one folder" in " ".join(plain.output.split())

    def test_once_it_is_moved_out_the_story_validates(self, tmp_path) -> None:
        root = _story(tmp_path)
        shutil.copytree(root / "part_01", root / "part_01 - Copy")
        (root / "part_01 - Copy").rename(tmp_path / "part_01 - Copy")
        assert [p.name for p in part_bundles(root)] == ["part_01", "part_02"]


class TestABackupCannotStandInForAnEarlierPart:
    """B2: `backup_part_01` sorts before `part_01`."""

    def test_part_two_alone_is_refused_rather_than_checked_against_either(
        self, tmp_path
    ) -> None:
        root = _story(tmp_path)
        backup = root / "backup_part_01"
        shutil.copytree(root / "part_01", backup)
        # The backup lacks the scene that closes part one's question: had it
        # stood in for part one, the closure would have been called dangling.
        data = _script(backup)
        data["chapters"][-1]["scenes"] = data["chapters"][-1]["scenes"][:-1]
        (backup / "script.json").write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(BundleError, match="backup_part_01/"):
            validate_bundle(root / "part_02", write=False)


class TestStrangersAreLeftAloneAndSaid:
    def test_a_bundle_of_another_story_is_not_a_part(self, tmp_path) -> None:
        root = _story(tmp_path)
        stranger = root / "part_03"
        shutil.copytree(root / "part_02", stranger)
        _restamp_part(stranger, story_id="another_story", number=3, of=3)
        found = find_parts(root)
        assert sorted(found.parts) == [1, 2]
        assert [i.folder.name for i in found.ignored] == ["part_03"]
        assert "another story (another_story)" in found.ignored[0].reason
        assert [p.name for p, _ in validate_story(root, write=False)] == [
            "part_01",
            "part_02",
        ]

    def test_the_command_lists_what_it_left_alone(self, tmp_path) -> None:
        root = _story(tmp_path)
        stranger = root / "part_01 - notes"
        shutil.copytree(root / "part_02", stranger)
        _restamp_part(stranger, story_id="", number=1, of=1)
        payload = json.loads(
            cli.invoke(app, ["validate", str(root), "--dry-run", "--json"]).stdout
        )
        assert [b["path"].rsplit("part_", 1)[-1] for b in payload["bundles"]] == ["01", "02"]
        assert payload["ignored"][0]["path"].endswith("part_01 - notes")
        assert "single-video bundle" in payload["ignored"][0]["reason"]
        plain = cli.invoke(app, ["validate", str(root), "--dry-run"]).output
        assert "part_01 - notes/ is not a part of this story" in " ".join(plain.split())

    def test_a_part_in_a_renamed_folder_is_still_found(self, tmp_path) -> None:
        root = _story(tmp_path)
        (root / "part_02").rename(root / "the_second_video")
        assert [p.name for p in part_bundles(root)] == ["part_01", "the_second_video"]

    def test_a_written_part_no_bundle_claims_is_said(self, tmp_path) -> None:
        root = _story(tmp_path)
        _restamp_part(root / "part_02", story_id="someone_else")
        payload = json.loads(
            cli.invoke(app, ["validate", str(root), "--dry-run", "--json"]).stdout
        )
        assert payload["missing_parts"] == [2]
        assert payload["verdict"] != "pass", "a part that was not checked is no pass"


class TestOneSceneIdSequence:
    """B3: a scene id in two parts is a duplicate, as within one."""

    def _share(self, root) -> str:
        shared = _ids(root / "part_01")[0]
        data = _script(root / "part_02")
        data["chapters"][0]["scenes"][0]["scene_id"] = shared
        (root / "part_02" / "script.json").write_text(json.dumps(data), encoding="utf-8")
        return shared

    def test_the_story_root_is_refused(self, tmp_path) -> None:
        root = _story(tmp_path)
        shared = self._share(root)
        with pytest.raises(BundleError, match="more than one part") as caught:
            validate_story(root)
        assert shared in str(caught.value)

    def test_renumber_does_not_carry_it_through(self, tmp_path) -> None:
        root = _story(tmp_path)
        self._share(root)
        before = _bytes(root)
        with pytest.raises(BundleError, match="more than one part"):
            validate_story(root, renumber=True)
        assert _bytes(root) == before

    def test_one_part_validated_alone_is_refused(self, tmp_path) -> None:
        root = _story(tmp_path)
        shared = self._share(root)
        with pytest.raises(BundleError, match=shared):
            validate_bundle(root / "part_02", write=False)


class TestEveryPartIsCheckedBeforeAnyIsWritten:
    """B7: part one re-stamped, then part two failed, and only the error shown."""

    def test_a_later_part_that_fails_leaves_the_earlier_untouched(self, tmp_path) -> None:
        root = _story(tmp_path)
        (root / "part_02" / "continuity.json").write_text("{broken", encoding="utf-8")
        before = (root / "part_01" / "bundle.json").read_bytes()
        result = cli.invoke(app, ["validate", str(root), "--json"])
        assert result.exit_code == 12
        assert "part_02" in json.loads(result.stdout)["detail"]
        assert (root / "part_01" / "bundle.json").read_bytes() == before

    def test_a_write_that_fails_says_what_was_written(self, tmp_path, monkeypatch) -> None:
        import mnp_story.validate as validate

        root = _story(tmp_path)
        real = validate._restamp
        calls = []

        def second_fails(path, *args, **kwargs):
            calls.append(path)
            if len(calls) == 2:
                raise OSError("disk full")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(validate, "_restamp", second_fails)
        with pytest.raises(BundleError, match="re-stamped before this one: part_01/"):
            validate_story(root)
