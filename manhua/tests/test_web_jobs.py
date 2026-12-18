"""The job index, the event file, and how a run's end is read. PRD 5.5, 12.4.

Units under the supervisor: each rule here is one the supervisor tests rely on
without being able to isolate — "exactly once", a torn last line, a crash
told from a kill.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading

import pytest

from mnp_core.infra.redaction import MARKER, Redactor
from mnp_web import jobs
from mnp_web.events import EventTail, error_text, summarize, to_record
from mnp_web.jobs import Job, JobIndex, new_run_id, utc_now
from mnp_web.programs import CHILD_ENV, child_env
from mnp_web.runs import classify, command_line


def make_job(tmp_path, run_id: str = "r_20260926_1200_aaaa", **kw) -> Job:
    run_dir = tmp_path / "runs" / run_id
    fields = dict(
        run_id=run_id,
        command="generate",
        argv=["mnp-story", "generate", "--premise=p"],
        cwd=str(tmp_path),
        bundle=str(tmp_path / "stories" / "x"),
        status=jobs.QUEUED,
        run_dir=str(run_dir),
        argv_path=str(run_dir / "argv.json"),
        events_path=str(run_dir / "events.jsonl"),
        stdout_path=str(run_dir / "stdout.log"),
        created_at=utc_now(),
    )
    fields.update(kw)
    return Job(**fields)


class TestJobIndex:
    def test_run_ids_are_sortable_and_short(self) -> None:
        assert re.fullmatch(r"r_\d{8}_\d{4}_[0-9a-f]{4}", new_run_id())

    def test_a_job_round_trips(self, tmp_path) -> None:
        index = JobIndex(tmp_path / "jobs.db")
        job = make_job(tmp_path, argv=["mnp-story", "generate", "--premise=ünïcode — dash"])
        index.create(job)
        assert index.get(job.run_id) == job

    def test_a_claim_is_won_once(self, tmp_path) -> None:
        index = JobIndex(tmp_path / "jobs.db")
        index.create(make_job(tmp_path))
        wins = []
        threads = [
            threading.Thread(target=lambda: wins.append(index.claim("r_20260926_1200_aaaa")))
            for _ in range(8)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert wins.count(True) == 1
        assert index.get("r_20260926_1200_aaaa").status == jobs.RUNNING

    def test_an_outcome_is_recorded_once(self, tmp_path) -> None:
        index = JobIndex(tmp_path / "jobs.db")
        index.create(make_job(tmp_path, status=jobs.RUNNING))
        assert index.finish("r_20260926_1200_aaaa", status=jobs.STOPPED)
        assert not index.finish("r_20260926_1200_aaaa", status=jobs.FAILED, exit_code=1)
        assert index.get("r_20260926_1200_aaaa").status == jobs.STOPPED

    def test_only_from_narrows_the_transition(self, tmp_path) -> None:
        """Stopping a queued job must not stop one claimed in the meantime."""
        index = JobIndex(tmp_path / "jobs.db")
        index.create(make_job(tmp_path))
        index.claim("r_20260926_1200_aaaa")
        assert not index.finish(
            "r_20260926_1200_aaaa", status=jobs.STOPPED, only_from=(jobs.QUEUED,)
        )
        assert index.get("r_20260926_1200_aaaa").status == jobs.RUNNING

    def test_an_index_deleted_under_a_running_server_comes_back(self, tmp_path) -> None:
        """Nothing holds jobs.db open between operations, so it can be
        deleted; the next connect then made an empty file with no table, and
        every route and every monitor failed from then on."""
        index = JobIndex(tmp_path / "ws" / "jobs.db")
        index.create(make_job(tmp_path))
        shutil.rmtree(tmp_path / "ws")
        assert index.list() == []
        index.create(make_job(tmp_path, run_id="r_20260926_1200_bbbb"))
        assert [j.run_id for j in index.active()] == ["r_20260926_1200_bbbb"]

    def test_a_status_must_be_terminal(self, tmp_path) -> None:
        with pytest.raises(ValueError):
            JobIndex(tmp_path / "jobs.db").finish("x", status=jobs.RUNNING)

    def test_lists_are_newest_first_and_the_queue_oldest_first(self, tmp_path) -> None:
        index = JobIndex(tmp_path / "jobs.db")
        for n in range(3):
            index.create(make_job(tmp_path, run_id=f"r_20260926_1200_000{n}"))
        assert [j.run_id[-1] for j in index.list()] == ["2", "1", "0"]
        assert [j.run_id[-1] for j in index.active()] == ["0", "1", "2"]

    def test_no_story_state_is_kept(self) -> None:
        """PRD 12.4: the index never mirrors what the bundle already says."""
        names = set(Job.__dataclass_fields__)
        assert not names & {"chapters", "spent_usd", "cost", "gates", "words", "title"}


class TestEventTail:
    def test_only_complete_lines_until_the_end(self, tmp_path) -> None:
        path = tmp_path / "events.jsonl"
        path.write_bytes(b'{"a": 1}\n{"b": ')
        tail = EventTail(path)
        assert tail.poll() == [(1, '{"a": 1}')]
        with path.open("ab") as fh:
            fh.write(b"2}\n")
        assert tail.poll() == [(2, '{"b": 2}')]
        assert tail.poll() == []

    def test_a_trailing_fragment_is_read_at_the_end(self, tmp_path) -> None:
        path = tmp_path / "events.jsonl"
        path.write_bytes(b"one\ntwo, cut off")
        tail = EventTail(path)
        assert tail.poll() == [(1, "one")]
        assert tail.poll(final=True) == [(2, "two, cut off")]

    def test_blank_lines_are_counted_but_not_sent(self, tmp_path) -> None:
        path = tmp_path / "events.jsonl"
        path.write_bytes(b"a\r\n\nb\n")
        assert EventTail(path).poll() == [(1, "a"), (3, "b")]

    def test_after_skips_what_was_seen(self, tmp_path) -> None:
        path = tmp_path / "events.jsonl"
        path.write_text("a\nb\nc\n", encoding="utf-8")
        assert EventTail(path, after=2).poll() == [(3, "c")]

    def test_a_missing_file_is_empty(self, tmp_path) -> None:
        assert EventTail(tmp_path / "nope").poll(final=True) == []

    def test_non_json_is_wrapped(self) -> None:
        assert to_record("Traceback (most recent call last):", Redactor()) == {
            "event": "output",
            "message": "Traceback (most recent call last):",
        }
        assert to_record("[1, 2]", Redactor())["event"] == "output"

    def test_lines_are_redacted_before_they_are_read(self) -> None:
        record = to_record(json.dumps({"message": "key hunter22"}), Redactor(["hunter22"]))
        assert record["message"] == f"key {MARKER}"


def summary_of(tmp_path, *lines: str):
    path = tmp_path / "events.jsonl"
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return summarize(path, Redactor())


FINISH = json.dumps({"event": "run.finish", "verdict": "pass", "exit_code": 0})
PROGRESS = json.dumps({"event": "progress", "stage": "chapter", "detail": "ch_01"})


class TestClassify:
    def test_a_finish_is_success_by_its_exit_code(self, tmp_path) -> None:
        s = summary_of(tmp_path, PROGRESS, FINISH)
        assert classify(s, 0, stopped=False) == (jobs.SUCCEEDED, 0, "pass", None)

    def test_a_finish_read_after_a_restart_takes_the_events_exit_code(self, tmp_path) -> None:
        s = summary_of(tmp_path, FINISH)
        assert classify(s, None, stopped=False)[:2] == (jobs.SUCCEEDED, 0)

    def test_a_failing_verdict_carries_its_explanation(self, tmp_path) -> None:
        s = summary_of(
            tmp_path,
            json.dumps({"event": "run.finish", "verdict": "fail", "exit_code": 11}),
            json.dumps({"level": "ERROR", "message": "StoryStructureError: gates failed"}),
        )
        status, code, verdict, error = classify(s, 11, stopped=False)
        assert (status, code, verdict) == (jobs.FAILED, 11, "fail")
        assert error == "StoryStructureError: gates failed"

    def test_a_stop_is_a_stop_whatever_the_child_said(self, tmp_path) -> None:
        s = summary_of(
            tmp_path, PROGRESS, json.dumps({"event": "run.error", "error": "KeyboardInterrupt"})
        )
        assert classify(s, 1, stopped=True)[0] == jobs.STOPPED

    def test_a_run_stopped_after_it_finished_ended_as_it_said(self, tmp_path) -> None:
        """The process code after a stop is the kill's — TerminateProcess's
        on Windows — not the CLI's. The work was done and reported."""
        s = summary_of(tmp_path, FINISH)
        assert classify(s, 15, stopped=True)[:2] == (jobs.SUCCEEDED, 0)
        failing = summary_of(
            tmp_path, json.dumps({"event": "run.finish", "verdict": "fail", "exit_code": 11})
        )
        assert classify(failing, 0, stopped=True)[:3] == (jobs.FAILED, 11, "fail")

    def test_without_a_stop_the_process_code_wins(self, tmp_path) -> None:
        """A crash after `run.finish` is still a crash."""
        assert classify(summary_of(tmp_path, FINISH), 3, stopped=False)[:2] == (jobs.FAILED, 3)

    def test_a_reported_error(self, tmp_path) -> None:
        s = summary_of(
            tmp_path,
            json.dumps(
                {"event": "run.error", "error": "UsageError", "detail": "bad", "exit_code": 2}
            ),
        )
        assert classify(s, 2, stopped=False) == (jobs.FAILED, 2, None, "UsageError: bad")

    def test_a_crash_that_said_why_is_a_failure_with_the_words(self, tmp_path) -> None:
        s = summary_of(tmp_path, PROGRESS, "Traceback (most recent call last):", "OSError: x")
        status, _, _, error = classify(s, 1, stopped=False)
        assert status == jobs.FAILED
        assert error.endswith("OSError: x")

    def test_a_stream_that_just_stops_is_interrupted(self, tmp_path) -> None:
        s = summary_of(tmp_path, PROGRESS)
        status, code, _, error = classify(s, 15, stopped=False)
        assert (status, code) == (jobs.INTERRUPTED, 15)
        assert "without reporting an outcome" in error

    def test_a_torn_last_record_is_not_mistaken_for_a_crash(self, tmp_path) -> None:
        path = tmp_path / "events.jsonl"
        path.write_text(PROGRESS + '\n{"event": "progr', encoding="utf-8")
        assert classify(summarize(path, Redactor()), 1, stopped=False)[0] == jobs.INTERRUPTED

    def test_a_clean_exit_without_events_is_success(self, tmp_path) -> None:
        assert classify(summary_of(tmp_path), 0, stopped=False)[0] == jobs.SUCCEEDED

    def test_a_failure_is_never_blank(self, tmp_path) -> None:
        for s in (summary_of(tmp_path), summary_of(tmp_path, PROGRESS)):
            status, _, _, error = classify(s, 1, stopped=False)
            assert status != jobs.SUCCEEDED and error

    def test_the_error_text_is_bounded(self, tmp_path) -> None:
        s = summary_of(tmp_path, *(["x" * 500] * 40))
        assert len(error_text(s)) <= 4000


class TestChildEnvironment:
    def test_what_is_set_removed_and_kept(self) -> None:
        env, removed = child_env(
            {
                "PATH": "/bin",
                "ANTHROPIC_API_KEY": "sk-ant-kept-for-the-child-0000000000",
                "CLAUDECODE": "1",
                "CLAUDE_CODE_ENTRYPOINT": "cli",
                "CLAUDE_CODE_SESSION_ID": "s",
                "CLAUDE_PID": "4",
                "CLAUDE_EFFORT": "max",
                "CLAUDE_CODE_USE_BEDROCK": "1",
                "CLAUDE_CODE_GIT_BASH_PATH": "C:/git/bash.exe",
                "CLAUDE_BINARY": "claude",
                "CLAUDE_CONFIG_DIR": "/home/op/.claude",
                "FORCE_COLOR": "1",
            }
        )
        assert removed == [
            "CLAUDECODE",
            "CLAUDE_CODE_ENTRYPOINT",
            "CLAUDE_CODE_SESSION_ID",
            "CLAUDE_EFFORT",
            "CLAUDE_PID",
            "FORCE_COLOR",
        ]
        for kept in (
            "PATH",
            "ANTHROPIC_API_KEY",
            "CLAUDE_CODE_USE_BEDROCK",
            "CLAUDE_CODE_GIT_BASH_PATH",
            "CLAUDE_BINARY",
            "CLAUDE_CONFIG_DIR",
        ):
            assert kept in env
        for name, value in CHILD_ENV.items():
            assert env[name] == value


def test_the_command_line_quotes_what_needs_quoting() -> None:
    line = command_line(["C:/Program Files/mnp-story.exe", "generate", "--premise=a b"])
    assert "generate" in line
    if os.name == "nt":
        assert line.startswith('"C:/Program Files/mnp-story.exe" ')
        assert '^"--premise=a b^"' in line
    else:
        assert "'--premise=a b'" in line


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe")
def test_cmd_never_sees_an_operators_quote_as_its_own() -> None:
    """`list2cmdline` quotes for the C runtime; cmd.exe reads `\\"` as a
    quote and the `&` after it as a command separator."""
    line = command_line(["C:/x/mnp-story.exe", '--premise=a "key & echo INJECTED" door'])
    assert line == '"C:/x/mnp-story.exe" ^"--premise=a \\^"key ^& echo INJECTED\\^" door^"'
    assert command_line(["C:/x/mnp-story.exe", "--premise=two\nlines"]) is None
