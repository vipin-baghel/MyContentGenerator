"""A relative banned-phrases path is recorded as typed, and found again. NFR12.

The run recorded a custom list by its file name and content hash alone, and
`validate` looked for that name in the working directory, beside the bundle
and at its story root. So `generate --banned-phrases config/lists/house.txt
-o stories/x` and then a plain `validate stories/x` from the same directory —
or the web's Validate, or `regen-chapter`'s `resolve_gates` — lost the list
and degraded the verdict. A relative path is now recorded as typed
(`bundle.recorded_list_path`, `/`-separated), an absolute one still by name
alone, and `validate.recorded_phrases` tries `cwd/<recorded path>` before the
bare-name places; the hash still decides.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.test_fix_bundle_portability import LOADED, PHRASES, _manifest, _phrase_notes, _write

from mnp_core.models.bundle import GateSettings
from mnp_story.bundle import gate_settings_for, phrases_digest, recorded_list_path
from mnp_story.gates import GateConfig
from mnp_story.validate import recorded_phrases, resolve_gates, validate_bundle

TYPED = "config/lists/house.txt"


def _run_with_relative_list(tmp_path, monkeypatch, typed: str = TYPED):
    """A run started in `repo`, its list given as a relative path."""
    repo = tmp_path / "repo"
    listed = repo / Path(typed.replace("\\", "/"))
    listed.parent.mkdir(parents=True)
    listed.write_text(PHRASES, encoding="utf-8")
    monkeypatch.chdir(repo)
    settings = gate_settings_for(
        GateConfig(banned_phrases=LOADED), policy="regenerate", banned_phrases_file=Path(typed)
    )
    return repo, _write(repo / "stories" / "x", settings=settings)


class TestRecordedAsTyped:
    @pytest.mark.parametrize(
        ("given", "recorded"),
        [
            ("config/lists/house.txt", "config/lists/house.txt"),
            ("config\\lists\\house.txt", "config/lists/house.txt"),
            ("./config/lists/house.txt", "config/lists/house.txt"),
            ("house.txt", "house.txt"),
            ("../shared/house.txt", "../shared/house.txt"),
            # Never a machine's path (NFR12): anchored anywhere, the name alone.
            ("/home/someone/lists/house.txt", "house.txt"),
            ("C:\\Users\\someone\\lists\\house.txt", "house.txt"),
            ("C:lists\\house.txt", "house.txt"),
            ("\\\\server\\share\\house.txt", "house.txt"),
        ],
    )
    def test_the_recorded_form(self, given: str, recorded: str) -> None:
        assert recorded_list_path(given) == recorded

    def test_the_bundle_records_the_relative_path(self, tmp_path, monkeypatch) -> None:
        _, path = _run_with_relative_list(tmp_path, monkeypatch)
        stamped = _manifest(path).gate_settings
        assert stamped.banned_phrases_file == TYPED
        assert stamped.banned_phrases_sha256 == phrases_digest(LOADED)
        for name in ("bundle.json", "quality_report.json"):
            text = (path / name).read_text("utf-8")
            assert str(tmp_path) not in text and str(tmp_path).replace("\\", "\\\\") not in text

    def test_an_absolute_path_is_still_recorded_by_name(self, tmp_path) -> None:
        settings = gate_settings_for(
            GateConfig(banned_phrases=LOADED),
            policy="regenerate",
            banned_phrases_file=(tmp_path / "lists" / "house.txt").resolve(),
        )
        assert settings.banned_phrases_file == "house.txt"


class TestValidateFindsItAgain:
    def test_a_plain_validate_from_where_the_run_started(self, tmp_path, monkeypatch) -> None:
        _, path = _run_with_relative_list(tmp_path, monkeypatch)
        again = validate_bundle(path, write=False)
        assert again.gate_settings.banned_phrases == 2, "the run's list, not the packaged"
        assert not _phrase_notes(again)
        assert again.gate_settings.banned_phrases_file == TYPED

    def test_the_restamp_keeps_the_relative_path(self, tmp_path, monkeypatch) -> None:
        _, path = _run_with_relative_list(tmp_path, monkeypatch)
        validate_bundle(path)
        stamped = _manifest(path).gate_settings
        assert stamped.banned_phrases_file == TYPED
        report = json.loads((path / "validation_report.json").read_text("utf-8"))
        assert str(tmp_path).replace("\\", "\\\\") not in json.dumps(report)
        # ...and the validation after it finds the list again.
        again = validate_bundle(path, write=False)
        assert not _phrase_notes(again)

    def test_resolve_gates_as_regen_chapter_calls_it(self, tmp_path, monkeypatch) -> None:
        _, path = _run_with_relative_list(tmp_path, monkeypatch)
        manifest = _manifest(path)
        config, _, settings, notes = resolve_gates(manifest, folder=path)
        assert config.banned_phrases == LOADED
        assert not notes
        assert settings.banned_phrases_file == TYPED

    def test_from_another_directory_the_name_beside_the_bundle_still_works(
        self, tmp_path, monkeypatch
    ) -> None:
        _, path = _run_with_relative_list(tmp_path, monkeypatch)
        (path / "house.txt").write_text(PHRASES, encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        again = validate_bundle(path, write=False)
        assert not _phrase_notes(again)

    def test_a_different_list_at_the_recorded_path_does_not_stand_in(
        self, tmp_path, monkeypatch
    ) -> None:
        repo, path = _run_with_relative_list(tmp_path, monkeypatch)
        (repo / TYPED).write_text("another phrase entirely\n", encoding="utf-8")
        again = validate_bundle(path, write=False)
        notes = _phrase_notes(again)
        assert notes and "different list" in notes[0] and TYPED in notes[0]
        assert again.verdict != "pass"

    def test_an_anchored_recorded_path_is_never_joined_to_the_cwd(self, tmp_path) -> None:
        """A recorded value is read from a bundle; only a relative one is
        looked for under the working directory."""
        listed = tmp_path / "house.txt"
        listed.write_text(PHRASES, encoding="utf-8")
        recorded = GateSettings(
            banned_phrases_file=str(tmp_path / "elsewhere" / "house.txt"),
            banned_phrases_sha256=phrases_digest(LOADED),
            banned_phrases=2,
        )
        found, phrases, note = recorded_phrases(recorded, folder=tmp_path)
        assert found == tmp_path / "house.txt" and phrases == LOADED and note is None
