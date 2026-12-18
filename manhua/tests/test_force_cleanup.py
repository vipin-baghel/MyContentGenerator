"""`generate --force` removes what the previous story left and the new one
does not write over. PRD 11.2.

`--force` lifted the collision guard and nothing else. Re-rolled a part at a
time, or with fewer parts, a story kept the old one's `part_02/` — a whole,
validated bundle of a different story whose `story_id` is the folder's —
and `mnp-produce` renders a part folder without reading `story.json`. A
single bundle re-rolled as parts kept its root `script.json`, so `validate`
and production went on seeing the first story; the other way round kept
`story.json` and the part folders. The dry run mentioned none of it.

Only what mnp-story writes is removed, and the dry run lists all of it
(`removes`) before anything goes.
"""

from __future__ import annotations

import json

import pytest
from tests.test_parts import provider as parts_provider
from tests.test_resume_scope import STORY, generate, ran

from mnp_story.bundle import BUNDLE_FILES

#: One part of four one-chapter arcs.
SINGLE = (
    "--duration",
    "40m",
    "--chapter-length",
    "10m",
    "--parts",
    "1",
    "--arcs",
    "4-4",
    "--max-gate-rounds",
    "0",
)
NEW = "a ferryman who carries the drowned across a river that runs uphill"


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def written(monkeypatch, out, names, story=STORY, *flags):
    result = generate(monkeypatch, parts_provider(), out, names, "--yes", *flags, story=story)
    assert ran(result), result.output
    return out


def preflight(monkeypatch, out, names, *flags, story=STORY):
    provider = parts_provider()
    result = generate(
        monkeypatch,
        provider,
        out,
        names,
        "--dry-run",
        "--json",
        *flags,
        story=story,
        premise=NEW,
    )
    assert result.exit_code == 0, result.output
    assert provider.calls == []
    return json.loads(result.stdout)


def rel(out, paths) -> set[str]:
    from pathlib import Path

    return {Path(p).relative_to(out).as_posix() for p in paths}


def premise_of(folder) -> str:
    return json.loads((folder / "script.json").read_text(encoding="utf-8"))["premise"]


class TestAPartTheNewStoryDoesNotWrite:
    def test_the_dry_run_lists_it(self, tmp_path, names, monkeypatch) -> None:
        out = written(monkeypatch, tmp_path / "story", names)
        body = preflight(monkeypatch, out, names, "--force", "--through-part", "1")
        removes = rel(out, body["removes"])
        assert {f"part_02/{n}" for n in BUNDLE_FILES} <= removes
        assert "part_02/.work/ch_03.plan.json" in removes
        assert not any(
            p.startswith("part_01/") and p.split("/")[-1] in BUNDLE_FILES for p in removes
        ), "part one is written over, not removed"
        human = " ".join(
            generate(
                monkeypatch,
                parts_provider(),
                out,
                names,
                "--dry-run",
                "--force",
                "--through-part",
                "1",
                premise=NEW,
            ).output.split()
        )
        line = human.split("removes ", 1)[1].split("--force deletes them", 1)[0]
        assert "part_02/ (12 files)" in line, "its bundle files and its sidecars"

    def test_the_run_removes_it(self, tmp_path, names, monkeypatch) -> None:
        """The reproduction: part_02 was left, validated, the old story's."""
        out = written(monkeypatch, tmp_path / "story", names)
        result = generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--force",
            "--through-part",
            "1",
            "--yes",
            "--log-json",
            premise=NEW,
        )
        assert ran(result), result.output
        assert not (out / "part_02").exists()
        assert premise_of(out / "part_01") == NEW
        index = json.loads((out / "story.json").read_text(encoding="utf-8"))
        assert [p["status"] for p in index["parts"]] == ["written", "planned"]
        records = [json.loads(line) for line in result.stderr.splitlines() if line.strip()]
        [start] = [r for r in records if r.get("event") == "run.start"]
        [finish] = [r for r in records if r.get("event") == "run.finish"]
        # Announced at the start, removed once the new story is written.
        assert "part_02/script.json" in start["removes"]
        assert "part_02/script.json" in finish["removed"]

    def test_what_mnp_story_did_not_write_is_left(self, tmp_path, names, monkeypatch) -> None:
        out = written(monkeypatch, tmp_path / "story", names)
        (out / "part_02" / "notes.txt").write_text("mine", encoding="utf-8")
        (out / "part_07").mkdir()
        (out / "part_07" / "script.json").write_text("{}", encoding="utf-8")
        body = preflight(monkeypatch, out, names, "--force", "--through-part", "1")
        removes = rel(out, body["removes"])
        assert "part_02/notes.txt" not in removes
        assert not any(p.startswith("part_07/") for p in removes), "no bundle.json: not ours"
        assert ran(
            generate(
                monkeypatch,
                parts_provider(),
                out,
                names,
                "--force",
                "--through-part",
                "1",
                "--yes",
                premise=NEW,
            )
        )
        assert [p.name for p in (out / "part_02").iterdir()] == ["notes.txt"]
        assert (out / "part_07" / "script.json").is_file()


class TestTheShapeChanges:
    def test_one_bundle_becoming_parts_loses_its_root_bundle(
        self,
        tmp_path,
        names,
        monkeypatch,
    ) -> None:
        from mnp_story.validate import part_bundles

        out = written(monkeypatch, tmp_path / "story", names, SINGLE)
        body = preflight(monkeypatch, out, names, "--force")
        assert {n for n in BUNDLE_FILES} <= rel(out, body["removes"])
        assert ran(
            generate(
                monkeypatch,
                parts_provider(),
                out,
                names,
                "--force",
                "--yes",
                premise=NEW,
            )
        )
        assert not (out / "script.json").exists()
        assert [p.name for p in part_bundles(out)] == ["part_01", "part_02"]

    def test_parts_becoming_one_bundle_lose_the_index_and_the_parts(
        self,
        tmp_path,
        names,
        monkeypatch,
    ) -> None:
        out = written(monkeypatch, tmp_path / "story", names)
        body = preflight(monkeypatch, out, names, "--force", story=SINGLE)
        removes = rel(out, body["removes"])
        assert "story.json" in removes
        assert {f"part_01/{n}" for n in BUNDLE_FILES} <= removes
        assert ran(
            generate(
                monkeypatch,
                parts_provider(),
                out,
                names,
                "--force",
                "--yes",
                story=SINGLE,
                premise=NEW,
            )
        )
        assert not (out / "story.json").exists()
        assert not (out / "part_01").exists() and not (out / "part_02").exists()
        assert premise_of(out) == NEW


class TestTheSameShape:
    def test_the_old_validation_report_and_sidecars_go(
        self,
        tmp_path,
        names,
        monkeypatch,
    ) -> None:
        out = written(monkeypatch, tmp_path / "story", names)
        (out / "part_01" / "validation_report.json").write_text("{}", encoding="utf-8")
        body = preflight(monkeypatch, out, names, "--force")
        removes = rel(out, body["removes"])
        assert "part_01/validation_report.json" in removes
        assert "part_01/.work/ch_01.plan.json" in removes, "rewritten for the new story"
        assert ran(
            generate(
                monkeypatch,
                parts_provider(),
                out,
                names,
                "--force",
                "--yes",
                premise=NEW,
            )
        )
        assert not (out / "part_01" / "validation_report.json").exists()
        assert (out / "part_01" / ".work" / "ch_01.plan.json").is_file()


class TestOnlyUnderForce:
    def test_a_resume_removes_nothing(self, tmp_path, names, monkeypatch) -> None:
        out = written(monkeypatch, tmp_path / "story", names, STORY, "--through-part", "1")
        provider = parts_provider()
        result = generate(
            monkeypatch,
            provider,
            out,
            names,
            "--resume",
            "--force",
            "--dry-run",
            "--json",
            "--through-part",
            "1",
        )
        assert json.loads(result.stdout)["removes"] == []

    def test_without_it_nothing_is_listed(self, tmp_path, names, monkeypatch) -> None:
        out = tmp_path / "story"
        (out / "part_03").mkdir(parents=True)
        (out / "part_03" / "bundle.json").write_text("{}", encoding="utf-8")
        assert preflight(monkeypatch, out, names)["removes"] == []
