"""One writer per story folder (`mnp_core.infra.lock`).

A terminal `generate`, a run mnp-web started and the Edit screen could all
write one story folder at once: two runs overwrote each other's
`.work/story_state.json` (paid chapters lost), each held its own `--max-cost`
against the same prior spend, and the spend recorded was whichever saved
last. Every writer now takes an OS lock in the story's root; a second is
refused before anything is read, written or spent, naming the holder.

The holder here is a real second Python process, so the lock is the
operating system's, not this process's bookkeeping.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from tests.conftest import write_story_bundle
from typer.testing import CliRunner

from mnp_core.infra.errors import ConfigError
from mnp_core.infra.lock import (
    LOCK_FILE,
    StoryLock,
    StoryLocked,
    hold_story,
    lock_root,
    probe,
)
from mnp_story.cli import app

cli = CliRunner()

PREMISE = "A lamplighter in a drowned city learns the lamps are keeping something asleep."

#: Takes the lock, says its pid, and holds it until its stdin closes or it dies.
HOLD = """
import os, sys
from mnp_core.infra.lock import StoryLock
StoryLock(sys.argv[1], command=sys.argv[2]).acquire()
print(os.getpid(), flush=True)
sys.stdin.read()
"""


@contextlib.contextmanager
def held_elsewhere(folder: Path, command: str = "mnp-story generate"):
    """The story's lock, held by another process for the block. Yields
    `(process, pid)`: the pid the holder itself reports, since a venv's
    `python.exe` on Windows can be a launcher with a pid of its own."""
    proc = subprocess.Popen(
        [sys.executable, "-c", HOLD, str(folder), command],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        line = proc.stdout.readline()
        assert line.strip().isdigit(), f"the holder did not start: {line!r}"
        yield proc, int(line)
    finally:
        with contextlib.suppress(OSError):
            proc.stdin.close()
        proc.kill()
        proc.wait(timeout=30)


def acquired_eventually(folder: Path, timeout: float = 20.0) -> StoryLock:
    """The lock, once the operating system has let a dead holder's go."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return StoryLock(folder, command="test").acquire()
        except StoryLocked:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.1)


def tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }


def content(root: Path) -> dict[str, bytes]:
    """`tree`, but for the lock file a killed holder leaves behind (unlocked)."""
    return {k: v for k, v in tree(root).items() if k != LOCK_FILE.as_posix()}


def folders(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir()}


def two_parts(root: Path) -> Path:
    """A story in two parts, each a validated bundle, and its `story.json`."""
    from tests.test_web_edit import saga

    return saga(root, "saga")


# -- the lock itself -------------------------------------------------------------------


class TestTheLock:
    def test_a_second_process_is_refused_and_told_who_holds_it(self, tmp_path) -> None:
        story = tmp_path / "story"
        with held_elsewhere(story) as (_, pid):
            with pytest.raises(StoryLocked) as refused:
                StoryLock(story, command="mnp-story validate").acquire()
            assert refused.value.exit_code == 2
            assert refused.value.holder is not None
            assert refused.value.holder.pid == pid
            assert refused.value.holder.command == "mnp-story generate"
            assert f"pid {pid}" in str(refused.value)
            assert "mnp-story generate" in str(refused.value)
            facts = refused.value.as_json()
            assert facts["held"] is True and facts["pid"] == pid

    def test_released_when_the_holder_dies(self, tmp_path) -> None:
        story = tmp_path / "story"
        with held_elsewhere(story) as (proc, _):
            proc.kill()
            proc.wait(timeout=30)
            lock = acquired_eventually(story)
        try:
            assert probe(story)["this_process"] is True
        finally:
            lock.release()

    def test_released_when_the_holder_lets_go(self, tmp_path) -> None:
        story = tmp_path / "story"
        with held_elsewhere(story) as (proc, _):
            proc.stdin.close()
            proc.wait(timeout=30)
            acquired_eventually(story).release()

    def test_re_entry_in_one_thread_is_not_refused(self, tmp_path) -> None:
        story = tmp_path / "story"
        with hold_story(story, command="outer"):
            with hold_story(story, command="inner"):
                assert probe(story)["held"] is True
            # The inner release does not let the outer go.
            assert probe(story)["held"] is True
            assert probe(story)["command"] == "outer"
        assert probe(story)["held"] is False

    def test_another_thread_of_the_process_is_a_second_writer(self, tmp_path) -> None:
        story = tmp_path / "story"
        caught: list[BaseException] = []

        def second() -> None:
            try:
                StoryLock(story, command="second").acquire()
            except StoryLocked as exc:
                caught.append(exc)

        with hold_story(story, command="first"):
            worker = threading.Thread(target=second)
            worker.start()
            worker.join()
        assert len(caught) == 1
        assert caught[0].this_process is True
        assert "first" in str(caught[0])

    def test_a_part_locks_its_story_root(self, tmp_path) -> None:
        root = two_parts(tmp_path)
        assert lock_root(root / "part_02") == root.resolve()
        assert lock_root(root) == root
        with held_elsewhere(root) as (_, pid):
            with pytest.raises(StoryLocked) as refused:
                StoryLock(root / "part_01", command="mnp-web edit").acquire()
            assert refused.value.holder.pid == pid
            assert probe(root / "part_02")["held"] is True

    def test_a_single_bundle_is_its_own_root(self, tmp_path) -> None:
        bundle = write_story_bundle(tmp_path / "solo")
        assert lock_root(bundle) == bundle

    def test_a_new_folder_it_made_is_gone_when_let_go(self, tmp_path) -> None:
        story = tmp_path / "new" / "story"
        with hold_story(story, command="generate"):
            assert (story / LOCK_FILE).is_file()
        assert not (tmp_path / "new").exists(), "a declined prompt leaves no empty folder"

    def test_a_bundle_is_left_as_it_was(self, tmp_path) -> None:
        bundle = write_story_bundle(tmp_path / "solo")
        before, dirs = tree(bundle), folders(bundle)
        with hold_story(bundle, command="validate"):
            pass
        assert tree(bundle) == before and folders(bundle) == dirs

    def test_what_a_run_wrote_is_kept(self, tmp_path) -> None:
        story = tmp_path / "story"
        with hold_story(story, command="generate"):
            (story / ".work" / "story_state.json").write_text("{}", encoding="utf-8")
        assert (story / ".work" / "story_state.json").is_file()
        assert not (story / LOCK_FILE).exists()

    def test_the_record_holds_no_arguments(self, tmp_path) -> None:
        story = tmp_path / "story"
        with hold_story(story, command="mnp-story generate"):
            record = json.loads((story / LOCK_FILE).read_text(encoding="utf-8"))
        assert set(record) == {"lock_version", "pid", "command", "since"}
        assert record["pid"] == os.getpid()


class TestTheProbe:
    def test_creates_nothing(self, tmp_path) -> None:
        bundle = write_story_bundle(tmp_path / "solo")
        before, dirs = tree(bundle), folders(bundle)
        found = probe(bundle)
        assert found["held"] is False and found["pid"] is None
        assert tree(bundle) == before and folders(bundle) == dirs
        assert probe(tmp_path / "nowhere")["held"] is False
        assert not (tmp_path / "nowhere").exists()

    def test_names_another_process(self, tmp_path) -> None:
        story = tmp_path / "story"
        with held_elsewhere(story, "mnp-story outline") as (_, pid):
            found = probe(story)
            assert found["held"] is True and found["this_process"] is False
            assert found["pid"] == pid and found["command"] == "mnp-story outline"
            assert found["since"]
            # Looking does not take it from the holder.
            with pytest.raises(StoryLocked):
                StoryLock(story, command="x").acquire()

    def test_a_dead_holders_file_is_not_held(self, tmp_path) -> None:
        story = tmp_path / "story"
        with held_elsewhere(story) as (proc, _):
            proc.kill()
            proc.wait(timeout=30)
            deadline = time.monotonic() + 20
            while probe(story)["held"] and time.monotonic() < deadline:
                time.sleep(0.1)
            assert probe(story)["held"] is False


class TestNeverThroughALink:
    def test_a_lock_file_with_a_second_hard_link_is_refused(self, tmp_path) -> None:
        story = tmp_path / "story"
        (story / ".work").mkdir(parents=True)
        outside = tmp_path / "outside.txt"
        outside.write_text("keep", encoding="utf-8")
        try:
            os.link(outside, story / LOCK_FILE)
        except OSError:
            pytest.skip("this filesystem makes no hard links")
        with pytest.raises(ConfigError):
            StoryLock(story, command="x").acquire()
        assert outside.read_text(encoding="utf-8") == "keep"

    def test_a_work_folder_linked_out_is_refused(self, tmp_path) -> None:
        story = tmp_path / "story"
        story.mkdir()
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        try:
            os.symlink(elsewhere, story / ".work", target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("no symlinks here")
        with pytest.raises(ConfigError):
            StoryLock(story, command="x").acquire()
        assert not any(elsewhere.iterdir())


# -- mnp-story: every writer takes it ----------------------------------------------------


def _refused(result, pid: int) -> dict:
    assert result.exit_code == 2, result.output
    body = json.loads(result.stdout)
    assert body["error"] == "StoryLocked"
    assert body["lock"]["pid"] == pid
    assert f"pid {pid}" in body["detail"]
    return body


class TestMnpStoryWriters:
    def test_validate_is_refused_and_writes_nothing(self, tmp_path) -> None:
        bundle = write_story_bundle(tmp_path / "solo")
        before = content(bundle)
        with held_elsewhere(bundle) as (_, pid):
            _refused(cli.invoke(app, ["validate", str(bundle), "--json"]), pid)
        assert content(bundle) == before

    def test_validate_of_a_part_is_refused_on_its_story_root(self, tmp_path) -> None:
        root = two_parts(tmp_path)
        with held_elsewhere(root) as (_, pid):
            _refused(cli.invoke(app, ["validate", str(root / "part_02"), "--json"]), pid)

    def test_validate_dry_run_is_not_refused(self, tmp_path) -> None:
        bundle = write_story_bundle(tmp_path / "solo")
        with held_elsewhere(bundle):
            result = cli.invoke(app, ["validate", str(bundle), "--dry-run", "--json"])
        body = json.loads(result.stdout)
        assert body.get("error") != "StoryLocked", result.output

    def test_validate_inside_a_hold_of_the_same_process_is_not_refused(self, tmp_path) -> None:
        bundle = write_story_bundle(tmp_path / "solo")
        with hold_story(bundle, command="outer"):
            result = cli.invoke(app, ["validate", str(bundle), "--json"])
            assert json.loads(result.stdout).get("error") != "StoryLocked", result.output
            # The command's end let go of its own hold only.
            assert probe(bundle)["command"] == "outer"
        assert probe(bundle)["held"] is False

    def test_validate_lets_go_when_it_ends(self, tmp_path) -> None:
        bundle = write_story_bundle(tmp_path / "solo")
        cli.invoke(app, ["validate", str(bundle), "--json"])
        assert probe(bundle)["held"] is False
        assert not (bundle / LOCK_FILE).exists()

    def test_generate_is_refused_before_anything(self, tmp_path) -> None:
        out = tmp_path / "story"
        with held_elsewhere(out) as (_, pid):
            result = cli.invoke(
                app,
                [
                    "generate",
                    "--premise",
                    PREMISE,
                    "-o",
                    str(out),
                    "--no-name-gate",
                    "--yes",
                    "--log-json",
                ],
            )
            assert result.exit_code == 2, result.output
            events = [json.loads(line) for line in result.stderr.splitlines() if line]
            error = next(e for e in events if e.get("event") == "run.error")
            assert error["error"] == "StoryLocked" and error["lock"]["pid"] == pid
            assert not any(e.get("event") == "run.start" for e in events)
            assert not (out / ".work" / "story_state.json").exists()

    def test_a_resume_is_refused(self, tmp_path) -> None:
        out = tmp_path / "story"
        (out / ".work").mkdir(parents=True)
        state = out / ".work" / "story_state.json"
        state.write_text('{"held": "by the other run"}', encoding="utf-8")
        with held_elsewhere(out) as (_, pid):
            result = cli.invoke(
                app,
                [
                    "generate",
                    "--premise",
                    PREMISE,
                    "-o",
                    str(out),
                    "--resume",
                    "--no-name-gate",
                    "--yes",
                    "--log-json",
                ],
            )
            assert result.exit_code == 2, result.output
            assert "StoryLocked" in result.stderr and f"pid {pid}" in result.stderr
        assert state.read_text(encoding="utf-8") == '{"held": "by the other run"}'

    def test_generate_dry_run_says_who_holds_it(self, tmp_path) -> None:
        out = tmp_path / "story"
        with held_elsewhere(out, "mnp-story regen-chapter") as (_, pid):
            result = cli.invoke(
                app,
                [
                    "generate",
                    "--premise",
                    PREMISE,
                    "-o",
                    str(out),
                    "--no-name-gate",
                    "--dry-run",
                    "--json",
                ],
            )
            assert result.exit_code == 0, result.output
            lock = json.loads(result.stdout)["lock"]
            assert lock["held"] is True and lock["pid"] == pid
            assert lock["command"] == "mnp-story regen-chapter"
            human = cli.invoke(
                app,
                [
                    "generate",
                    "--premise",
                    PREMISE,
                    "-o",
                    str(out),
                    "--no-name-gate",
                    "--dry-run",
                ],
            )
            assert human.exit_code == 0, human.output
            assert f"(pid {pid}) is writing this story now" in " ".join(human.output.split())

    def test_generate_dry_run_on_a_free_folder(self, tmp_path) -> None:
        out = tmp_path / "story"
        result = cli.invoke(
            app,
            [
                "generate",
                "--premise",
                PREMISE,
                "-o",
                str(out),
                "--no-name-gate",
                "--dry-run",
                "--json",
            ],
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["lock"]["held"] is False
        assert not out.exists(), "a dry run takes no lock and makes no folder"

    def test_outline_is_refused(self, tmp_path) -> None:
        out = tmp_path / "story"
        with held_elsewhere(out) as (_, pid):
            result = cli.invoke(
                app,
                [
                    "outline",
                    "--premise",
                    PREMISE,
                    "-o",
                    str(out),
                    "--no-name-gate",
                    "--yes",
                    "--log-json",
                ],
            )
            assert result.exit_code == 2, result.output
            assert "StoryLocked" in result.stderr and f"pid {pid}" in result.stderr

    def test_outline_dry_run_is_not_refused(self, tmp_path) -> None:
        out = tmp_path / "story"
        with held_elsewhere(out) as (_, pid):
            result = cli.invoke(
                app,
                [
                    "outline",
                    "--premise",
                    PREMISE,
                    "-o",
                    str(out),
                    "--no-name-gate",
                    "--dry-run",
                    "--json",
                ],
            )
            assert result.exit_code == 0, result.output
            assert json.loads(result.stdout)["lock"]["pid"] == pid

    def test_regen_chapter_is_refused(self, tmp_path) -> None:
        bundle = write_story_bundle(tmp_path / "solo")
        with held_elsewhere(bundle) as (_, pid):
            result = cli.invoke(
                app,
                [
                    "regen-chapter",
                    str(bundle),
                    "--chapter",
                    "ch_01",
                    "--yes",
                    "--no-name-gate",
                    "--log-json",
                ],
            )
            assert result.exit_code == 2, result.output
            assert "StoryLocked" in result.stderr and f"pid {pid}" in result.stderr

    def test_regen_chapter_dry_run_is_not_refused(self, tmp_path) -> None:
        bundle = write_story_bundle(tmp_path / "solo")
        with held_elsewhere(bundle):
            result = cli.invoke(
                app,
                [
                    "regen-chapter",
                    str(bundle),
                    "--chapter",
                    "ch_01",
                    "--no-name-gate",
                    "--dry-run",
                    "--json",
                ],
            )
        assert json.loads(result.stdout).get("error") != "StoryLocked", result.output

    def test_audit_takes_no_lock(self, tmp_path) -> None:
        bundle = write_story_bundle(tmp_path / "solo")
        with held_elsewhere(bundle):
            result = cli.invoke(app, ["audit", str(bundle), "--dry-run", "--json"])
        assert json.loads(result.stdout).get("error") != "StoryLocked", result.output


class TestShowCheckpoint:
    def test_says_who_is_writing_in_both_renderings(self, tmp_path) -> None:
        bundle = write_story_bundle(tmp_path / "solo")
        before = content(bundle)
        with held_elsewhere(bundle, "mnp-story validate") as (_, pid):
            result = cli.invoke(app, ["show", str(bundle), "--what", "checkpoint", "--json"])
            assert result.exit_code == 0, result.output
            lock = json.loads(result.stdout)["checkpoint"]["lock"]
            assert lock["held"] is True and lock["pid"] == pid
            assert lock["command"] == "mnp-story validate" and lock["since"]
            human = cli.invoke(app, ["show", str(bundle), "--what", "checkpoint"])
            assert human.exit_code == 0, human.output
            said = " ".join(human.output.split())
            assert f"mnp-story validate (pid {pid})" in said and "writing" in said
        assert content(bundle) == before, "show reads only"

    def test_a_free_folder_is_said_free(self, tmp_path) -> None:
        bundle = write_story_bundle(tmp_path / "solo")
        result = cli.invoke(app, ["show", str(bundle), "--what", "checkpoint", "--json"])
        lock = json.loads(result.stdout)["checkpoint"]["lock"]
        assert lock["held"] is False and lock["pid"] is None
        human = cli.invoke(app, ["show", str(bundle), "--what", "checkpoint"])
        assert "writing" not in human.output

    def test_a_part_reports_its_story_roots_lock(self, tmp_path) -> None:
        root = two_parts(tmp_path)
        with held_elsewhere(root) as (_, pid):
            result = cli.invoke(
                app, ["show", str(root / "part_01"), "--what", "checkpoint", "--json"]
            )
            assert json.loads(result.stdout)["checkpoint"]["lock"]["pid"] == pid
