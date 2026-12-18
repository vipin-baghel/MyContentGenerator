"""A bundle carries no machine's path, and no phrase table nobody reads.

**NFR12: no absolute paths inside a bundle.** `gate_settings_for` recorded a
custom banned-phrases list as its resolved path, into `bundle.json`,
`quality_report.json` and `validation_report.json`, and `validate` re-used
that path. A bundle moved to another machine named the first machine's
folders and lost the list. It is recorded now as its file name and the hash
of its phrases; `validate` re-uses a list with that content when one is at
hand — the path given again, or the name from the working directory, beside
the bundle or at its story root — and otherwise says the setting was not
honoured here (`not_checked`). A bundle written with the old absolute path
still validates as it did.

**§13.1: a bundle is text, under 2 MB.** Each part's `continuity.json` held
the record's whole `phrase_usage`, every five-word run since chapter one —
some 16,000 entries after ten chapters, nearly all seen once, 85-92% of the
file. Only a count of 2 or more is ever read, and only from the live record
in the checkpoint; the bundle keeps the repeats alone.
"""

from __future__ import annotations

import json
import shutil

from tests.test_runner import full_provider, make_plan, outline_payload, runner
from tests.test_validate import CLOSES_THE_THREAD
from typer.testing import CliRunner

from mnp_core.models.bundle import BundleManifest, GateSettings
from mnp_story.bundle import (
    REPEATED,
    continuity_document,
    file_name,
    gate_settings_for,
    phrases_digest,
    write_story,
)
from mnp_story.cli import app
from mnp_story.gates import GateConfig
from mnp_story.ledger import PHRASE_BAN_THRESHOLD, Ledger
from mnp_story.validate import GateOverrides, recorded_phrases, validate_bundle

cli = CliRunner()

PHRASES = "the tide remembered\nthe silence was deafening\n"
LOADED = ("the tide remembered", "the silence was deafening")
ONCE_AND_TWICE = {"seen only this once here": 1, "said it twice in all": 2}


def _result():
    provider = full_provider(
        outline=[outline_payload(arcs=2)],
        ledger=[CLOSES_THE_THREAD, {"protagonist_tier": "D"}],
    )
    return runner(provider).run("premise")


def _write(folder, *, settings=None, result=None):
    result = result or _result()
    write_story(
        folder,
        result,
        make_plan(2),
        premise="p",
        generator="g",
        models={},
        gate_settings=settings,
    )
    return folder


def _manifest(path) -> BundleManifest:
    return BundleManifest.model_validate_json((path / "bundle.json").read_text("utf-8"))


def _custom(tmp_path, monkeypatch):
    """A bundle gated under `mine.txt`, written from the list's folder."""
    home = tmp_path / "machine_one"
    home.mkdir()
    (home / "mine.txt").write_text(PHRASES, encoding="utf-8")
    monkeypatch.chdir(home)
    settings = gate_settings_for(
        GateConfig(banned_phrases=LOADED),
        policy="regenerate",
        banned_phrases_file=home / "mine.txt",
    )
    return home, _write(home / "stories" / "solo", settings=settings)


def _phrase_notes(result) -> list[str]:
    return [n for n in result.not_checked if n.startswith("banned_phrases")]


class TestNoAbsolutePathInTheBundle:
    def test_the_list_is_recorded_by_name_and_content(self, tmp_path, monkeypatch) -> None:
        _, path = _custom(tmp_path, monkeypatch)
        recorded = _manifest(path).gate_settings
        assert recorded.banned_phrases_file == "mine.txt"
        assert recorded.banned_phrases_sha256 == phrases_digest(LOADED)
        assert recorded.banned_phrases == 2
        report = json.loads((path / "quality_report.json").read_text("utf-8"))
        assert report["gate_settings"]["banned_phrases_file"] == "mine.txt"

    def test_no_file_the_bundle_writes_names_the_machine(self, tmp_path, monkeypatch) -> None:
        _, path = _custom(tmp_path, monkeypatch)
        validate_bundle(path)  # writes validation_report.json too
        roots = {str(tmp_path), str(tmp_path.resolve())}
        roots |= {r.replace("\\", "\\\\") for r in roots}  # as JSON escapes it
        for name in ("bundle.json", "quality_report.json", "validation_report.json"):
            text = (path / name).read_text("utf-8")
            assert not any(r in text for r in roots), f"{name} names {tmp_path}"

    def test_the_command_reports_the_name_not_the_path(self, tmp_path, monkeypatch) -> None:
        home, path = _custom(tmp_path, monkeypatch)
        payload = json.loads(
            cli.invoke(
                app,
                [
                    "validate",
                    str(path),
                    "--dry-run",
                    "--json",
                    "--banned-phrases",
                    str(home / "mine.txt"),
                ],
            ).stdout
        )["bundles"][0]
        assert payload["gate_settings"]["banned_phrases_file"] == "mine.txt"
        assert payload["gate_settings"]["banned_phrases_sha256"] == phrases_digest(LOADED)


class TestValidateHonoursTheListWhereItIs:
    def test_from_the_folder_the_run_was_started_in(self, tmp_path, monkeypatch) -> None:
        _, path = _custom(tmp_path, monkeypatch)
        again = validate_bundle(path, write=False)
        assert again.gate_settings.banned_phrases == 2, "the run's list, not the packaged"
        assert not _phrase_notes(again)

    def test_moved_with_its_list_beside_it(self, tmp_path, monkeypatch) -> None:
        home, path = _custom(tmp_path, monkeypatch)
        elsewhere = tmp_path / "machine_two"
        moved = shutil.copytree(path, elsewhere / "solo")
        shutil.copy(home / "mine.txt", moved / "mine.txt")
        monkeypatch.chdir(tmp_path)
        shutil.rmtree(home)
        again = validate_bundle(moved, write=False)
        assert again.gate_settings.banned_phrases == 2
        assert again.gate_settings.banned_phrases_file == "mine.txt"
        assert not _phrase_notes(again)

    def test_moved_without_it_is_said_not_passed(self, tmp_path, monkeypatch) -> None:
        home, path = _custom(tmp_path, monkeypatch)
        moved = shutil.copytree(path, tmp_path / "machine_two" / "solo")
        monkeypatch.chdir(tmp_path)
        shutil.rmtree(home)
        again = validate_bundle(moved, write=False)
        notes = _phrase_notes(again)
        assert notes and "mine.txt" in notes[0] and "not on this machine" in notes[0]
        assert again.gate_settings.banned_phrases_file is None, "the packaged list ran"
        assert again.verdict != "pass"

    def test_a_different_list_of_the_same_name_does_not_stand_in(
        self, tmp_path, monkeypatch
    ) -> None:
        home, path = _custom(tmp_path, monkeypatch)
        (home / "mine.txt").write_text("another phrase entirely\n", encoding="utf-8")
        again = validate_bundle(path, write=False)
        notes = _phrase_notes(again)
        assert notes and "different list" in notes[0]
        assert again.gate_settings.banned_phrases_file is None
        assert again.verdict != "pass"

    def test_the_path_given_again_with_the_flag(self, tmp_path, monkeypatch) -> None:
        home, path = _custom(tmp_path, monkeypatch)
        moved_list = tmp_path / "kept" / "mine.txt"
        moved_list.parent.mkdir()
        shutil.move(home / "mine.txt", moved_list)
        again = validate_bundle(
            path, write=False, overrides=GateOverrides(banned_phrases=moved_list)
        )
        assert again.gate_settings.banned_phrases == 2
        assert again.gate_settings.banned_phrases_sha256 == phrases_digest(LOADED)
        assert not _phrase_notes(again)

    def test_line_endings_do_not_change_the_list(self, tmp_path) -> None:
        (tmp_path / "mine.txt").write_bytes(PHRASES.replace("\n", "\r\n").encode())
        recorded = GateSettings(
            banned_phrases_file="mine.txt",
            banned_phrases_sha256=phrases_digest(LOADED),
            banned_phrases=2,
        )
        found, phrases, note = recorded_phrases(recorded, folder=tmp_path)
        assert found == tmp_path / "mine.txt" and phrases == LOADED and note is None


class TestABundleInTheOldFormatStillValidates:
    def _old(self, tmp_path, monkeypatch, *, present: bool):
        listed = tmp_path / "old_lists" / "mine.txt"
        listed.parent.mkdir()
        listed.write_text(PHRASES, encoding="utf-8")
        settings = GateSettings(banned_phrases_file=str(listed.resolve()), banned_phrases=2)
        path = _write(tmp_path / "solo", settings=settings)
        if not present:
            listed.unlink()
        monkeypatch.chdir(tmp_path / "solo")
        return path, listed

    def test_its_absolute_path_is_used_while_it_is_there(self, tmp_path, monkeypatch) -> None:
        path, _ = self._old(tmp_path, monkeypatch, present=True)
        again = validate_bundle(path)
        assert again.gate_settings.banned_phrases == 2
        assert not _phrase_notes(again)
        # ...and the stamp it writes is in the new form.
        stamped = _manifest(path).gate_settings
        assert stamped.banned_phrases_file == "mine.txt"
        assert stamped.banned_phrases_sha256 == phrases_digest(LOADED)

    def test_a_path_that_is_gone_is_said(self, tmp_path, monkeypatch) -> None:
        path, _ = self._old(tmp_path, monkeypatch, present=False)
        again = validate_bundle(path, write=False)
        notes = _phrase_notes(again)
        assert notes and "mine.txt" in notes[0]
        assert again.verdict != "pass"

    def test_a_windows_path_is_named_on_any_system(self) -> None:
        assert file_name("C:\\Users\\someone\\lists\\mine.txt") == "mine.txt"
        assert file_name("/home/someone/lists/mine.txt") == "mine.txt"
        assert file_name("mine.txt") == "mine.txt"


class TestContinuityKeepsOnlyTheRepeats:
    def test_nothing_reads_a_phrase_seen_once(self) -> None:
        # The ban list is the only reader of the counts; if its threshold
        # ever fell to 1, the bundle would have to keep the singletons.
        assert REPEATED <= PHRASE_BAN_THRESHOLD
        assert REPEATED == 2

    def test_the_document_drops_the_singletons_only(self) -> None:
        ledger = Ledger(
            phrase_usage={"one two three four five": 1, "a b c d e": 3, "f g h i j": 2}
        )
        document = continuity_document(ledger)
        assert document["phrase_usage"] == {"a b c d e": 3, "f g h i j": 2}
        assert ledger.phrase_usage["one two three four five"] == 1, "the live record is kept"
        parsed = Ledger.model_validate(document)
        assert parsed.overused_phrases() == ledger.overused_phrases()
        rest = {k: v for k, v in ledger.model_dump(mode="json").items() if k != "phrase_usage"}
        assert {k: v for k, v in document.items() if k != "phrase_usage"} == rest

    def test_the_written_file_omits_them(self, tmp_path) -> None:
        result = _result()
        result.ledger.phrase_usage.update(ONCE_AND_TWICE)
        assert any(c == 1 for c in result.ledger.phrase_usage.values())
        path = _write(tmp_path / "solo", result=result)
        written = json.loads((path / "continuity.json").read_text("utf-8"))["phrase_usage"]
        assert written, "the repeats are kept"
        assert all(count >= 2 for count in written.values())
        assert written == {p: c for p, c in result.ledger.phrase_usage.items() if c >= 2}

    def test_a_bundle_validates_to_the_same_verdict_either_way(self, tmp_path) -> None:
        result = _result()
        result.ledger.phrase_usage.update(ONCE_AND_TWICE)
        path = _write(tmp_path / "solo", result=result)
        stamped = _manifest(path).gates.quality
        slim = validate_bundle(path, write=False)
        (path / "continuity.json").write_text(
            json.dumps(result.ledger.model_dump(mode="json"), indent=2), encoding="utf-8"
        )
        full = validate_bundle(path, write=False)
        assert slim.verdict == full.verdict == stamped
        assert [(g.name, g.passed) for g in slim.gates.results] == [
            (g.name, g.passed) for g in full.gates.results
        ]
        assert slim.not_checked == full.not_checked

    def test_a_renumbered_old_bundle_sheds_them_too(self, tmp_path) -> None:
        result = _result()
        result.ledger.phrase_usage.update({"seen only this once here": 1})
        path = _write(tmp_path / "solo", result=result)
        # An old bundle, written with the whole table.
        (path / "continuity.json").write_text(
            json.dumps(result.ledger.model_dump(mode="json"), indent=2), encoding="utf-8"
        )
        validate_bundle(path, renumber=True)
        written = json.loads((path / "continuity.json").read_text("utf-8"))["phrase_usage"]
        assert all(count >= 2 for count in written.values())
