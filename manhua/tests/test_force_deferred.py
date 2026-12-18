"""`--force` removes the previous story only once the new one exists, and only
files that are mnp-story's own (money-2, money-3).

It deleted them right after the confirmation, before the first paid call:
re-rolled as parts, a finished single bundle lost sixteen files, and a new
run that then failed, stopped at its ceiling or was interrupted left neither
story. On a non-interactive stdin a new run needs no `--yes`, so that went
unasked. The list now travels in the checkpoint
(`StoryState.force_cleanup`) and is removed when the story is written, by
the run or by the resume that finishes it; the prompt names it, and nobody
at the keyboard is not a yes to it.

And "mnp-story's own" went by file name alone: `--force` into a writer's
folder deleted their `outline.json`, `plan.json` and `transcript.txt`, and a
`part_01` linked to another story had that story's bundle deleted, outside
`-o`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from tests.test_failed_spend_checkpoint import FailsOn
from tests.test_force_cleanup import NEW, SINGLE, premise_of, written
from tests.test_parts import provider as parts_provider
from tests.test_resume_scope import STORY, generate, ran, state_of

from mnp_story.bundle import BUNDLE_FILES


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def files(folder: Path) -> set[str]:
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}


def removes(monkeypatch, out, names, *flags, story=STORY) -> set[str]:
    result = generate(
        monkeypatch,
        parts_provider(),
        out,
        names,
        "--dry-run",
        "--json",
        "--force",
        *flags,
        story=story,
        premise=NEW,
    )
    assert result.exit_code == 0, result.output
    return {Path(p).relative_to(out).as_posix() for p in json.loads(result.stdout)["removes"]}


class TestNothingGoesBeforeTheNewStoryExists:
    def test_a_run_that_fails_leaves_the_old_story_whole(self, tmp_path, names, monkeypatch):
        out = written(monkeypatch, tmp_path / "story", names, SINGLE)
        before = files(out)
        result = generate(
            monkeypatch, FailsOn(stage="bible"), out, names, "--force", "--yes", premise=NEW
        )
        assert result.exit_code == 4, result.output
        assert {f for f in before if not f.startswith(".work/")} <= files(out)
        assert premise_of(out) != NEW

    def test_the_resume_that_finishes_it_removes_them(self, tmp_path, names, monkeypatch):
        out = written(monkeypatch, tmp_path / "story", names, SINGLE)
        failed = generate(
            monkeypatch,
            FailsOn(stage="prose", nth=3),
            out,
            names,
            "--force",
            "--yes",
            premise=NEW,
        )
        assert failed.exit_code == 4
        assert (out / "script.json").is_file(), "still there while nothing replaces it"
        assert state_of(out).force_cleanup, "and still owed"
        finished = generate(monkeypatch, parts_provider(), out, names, "--resume", premise=NEW)
        assert ran(finished), finished.output
        for name in BUNDLE_FILES:
            assert not (out / name).exists(), name
        assert premise_of(out / "part_01") == NEW
        assert state_of(out).force_cleanup is None, "done, so a later resume removes nothing"

    def test_a_part_the_run_gated_is_not_the_old_storys(self, tmp_path, names, monkeypatch):
        """Part one gated, then the run stopped before any bundle was
        written: its resume kept the earlier story's `part_01/script.json`
        as this run's delivered part."""
        out = written(monkeypatch, tmp_path / "story", names)
        failed = generate(
            monkeypatch,
            FailsOn(stage="prose", nth=3),
            out,
            names,
            "--force",
            "--yes",
            premise=NEW,
        )
        assert failed.exit_code == 4
        assert 1 in state_of(out).parts_gated
        assert premise_of(out / "part_01") != NEW
        finished = generate(monkeypatch, parts_provider(), out, names, "--resume", premise=NEW)
        assert ran(finished), finished.output
        assert premise_of(out / "part_01") == NEW
        assert premise_of(out / "part_02") == NEW

    def test_unattended_it_needs_a_yes(self, tmp_path, names, monkeypatch):
        out = written(monkeypatch, tmp_path / "story", names, SINGLE)
        before = files(out)
        provider = parts_provider()
        result = generate(monkeypatch, provider, out, names, "--force", premise=NEW)
        assert result.exit_code == 2, result.output
        said = " ".join(result.output.split())
        assert "once the new story is written" in said and "--yes" in said
        assert provider.calls == []
        assert files(out) == before

    def test_run_finish_says_what_went(self, tmp_path, names, monkeypatch):
        out = written(monkeypatch, tmp_path / "story", names, SINGLE)
        result = generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--force",
            "--yes",
            "--log-json",
            premise=NEW,
        )
        assert ran(result), result.output
        records = [json.loads(line) for line in result.stderr.splitlines() if line.strip()]
        [start] = [r for r in records if r.get("event") == "run.start"]
        [finish] = [r for r in records if r.get("event") == "run.finish"]
        assert "script.json" in start["removes"]
        assert "script.json" in finish["removed"]


class TestOnlyMnpStorysOwn:
    def test_a_folder_that_was_never_a_story_loses_nothing(self, tmp_path, names, monkeypatch):
        out = tmp_path / "saga"
        out.mkdir()
        for name in ("outline.json", "plan.json", "transcript.txt", "notes.md"):
            (out / name).write_text("mine", encoding="utf-8")
        assert removes(monkeypatch, out, names) == set()
        result = generate(
            monkeypatch, parts_provider(), out, names, "--force", "--yes", premise=NEW
        )
        assert ran(result), result.output
        for name in ("outline.json", "plan.json", "transcript.txt", "notes.md"):
            assert (out / name).read_text(encoding="utf-8") == "mine", name

    def test_a_part_of_another_story_is_left(self, tmp_path, names, monkeypatch):
        out = written(monkeypatch, tmp_path / "story", names)
        manifest = json.loads((out / "part_02" / "bundle.json").read_text(encoding="utf-8"))
        manifest["part"]["story_id"] = "somebody_else"
        (out / "part_02" / "bundle.json").write_text(json.dumps(manifest), encoding="utf-8")
        listed = removes(monkeypatch, out, names, "--through-part", "1")
        assert not any(p.startswith("part_02/") for p in listed)

    def test_a_linked_part_folder_is_never_followed(self, tmp_path, names, monkeypatch):
        other = written(monkeypatch, tmp_path / "other", names, SINGLE)
        kept = files(other)
        out = written(monkeypatch, tmp_path / "story", names, SINGLE)
        link = out / "part_01"
        if not _link_folder(link, other):
            pytest.skip("this system can make neither a symlink nor a junction")
        listed = removes(monkeypatch, out, names)
        assert not any(p.startswith("part_01/") for p in listed)
        result = generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--force",
            "--yes",
            premise=NEW,
            story=SINGLE,
        )
        assert ran(result), result.output
        assert files(other) >= {f for f in kept if not f.startswith(".work/story_state")}


def _link_folder(link: Path, target: Path) -> bool:
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    try:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        return True
    except (ImportError, OSError):
        return False


class TestTheStoryKeepsOneId:
    """regressions-7: a renamed folder, or `-o .` from an earlier build."""

    def test_a_folder_renamed_between_parts(self, tmp_path, names, monkeypatch):
        from typer.testing import CliRunner

        from mnp_story.cli import app

        first = tmp_path / "alpha"
        assert ran(
            generate(
                monkeypatch, parts_provider(), first, names, "--through-part", "1", "--yes"
            )
        )
        second = tmp_path / "beta"
        first.rename(second)
        result = generate(
            monkeypatch,
            parts_provider(),
            second,
            names,
            "--resume",
            "--through-part",
            "2",
            "--yes",
        )
        assert ran(result), result.output

        def manifest(n):
            path = second / f"part_{n:02d}" / "bundle.json"
            return json.loads(path.read_text(encoding="utf-8"))

        index = json.loads((second / "story.json").read_text(encoding="utf-8"))
        assert manifest(1)["part"]["story_id"] == "alpha"
        assert manifest(2)["part"]["story_id"] == "alpha"
        assert manifest(2)["bundle_id"] == "alpha_part_02"
        assert index["story_id"] == "alpha"
        renumbered = CliRunner().invoke(
            app, ["validate", str(second), "--renumber", "--dry-run", "--json"]
        )
        assert renumbered.exit_code in (0, 11), renumbered.output
