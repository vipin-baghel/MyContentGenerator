"""The web says what the CLI now reports. PRD 6.8, 8.2, 12.5.

Three facts the story side gained that the screens had not caught up with:

* `--gate-failure warn` and `fail` buy no repair (`runner.NO_REPAIR_POLICIES`):
  the pre-flight offers none (`repairs.max_regenerations` 0, beside
  `repairs.gate_failure`), and the review said "Up to 0 chapter rewrites" —
  now it says plainly the policy buys no rewrite, for `generate` and for a
  regeneration of a story written under one;
* `--gate-failure fail` stops after the first part that fails its gates and
  says where in `run.finish.gate_stop` — the Run screen shows which part,
  what was withheld and how to go on, and nothing when it stopped nothing;
* `validate` notes gate 10's promotions on a bundle's own counts
  (`cast_promotable`), which the Edit screen's Validate result now shows, as
  the Story screen's gate report does — once.

Every child is the stub (`tests/fixtures/stub_mnp_story.py`), in the CLI's
shapes; nothing here can call a model.
"""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from tests.test_web_edit import solo
from tests.test_web_new import review
from tests.test_web_rework import checkpointed, review_of
from tests.test_web_runs import BASE, POLL, _reap
from tests.test_web_screens import single

from mnp_story.gates import GateConfig, plan_promotions
from mnp_web import jobs, outcomes
from mnp_web.app import create_app
from mnp_web.jobs import Job, JobIndex, utc_now
from mnp_web.settings import load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        kept = ("MNP_STUB_SCHEMA", "MNP_STUB_LOG")
        if name.startswith("MNP_WEB_") or (name.startswith("MNP_STUB_") and name not in kept):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def stories(tmp_path) -> Path:
    root = (tmp_path / "stories").resolve()
    root.mkdir()
    return root


@pytest.fixture
def workspace(tmp_path) -> Path:
    return (tmp_path / "ws").resolve()


@pytest.fixture
def client(stories, workspace, stub_program):
    app = create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        poll_s=POLL,
        stop_grace_s=0.5,
    )
    with TestClient(app, base_url=BASE) as c:
        yield c
    _reap(workspace, stories)


def words(response) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


# -- the review: a policy that buys no repair -----------------------------------------


class TestTheReviewSaysAPolicyBuysNoRepair:
    def test_under_fail_no_rewrite_and_the_stop_is_said(self, client, story_schema):
        text = words(client.get(review(client, story_schema, output="x", gate_failure="fail")))
        assert "None: --gate-failure fail buys no chapter rewrite" in text
        assert "the first part that fails its gates stops the run there" in text
        assert "A resume under --gate-failure regenerate repairs it" in text
        assert "The price still carries the 3 an ordinary run spends" in text
        assert "Up to 0" not in text and "chapter rewrites for the whole story" not in text

    def test_under_warn_no_rewrite_and_nothing_stops(self, client, story_schema):
        text = words(client.get(review(client, story_schema, output="x", gate_failure="warn")))
        assert "None: --gate-failure warn buys no chapter rewrite" in text
        assert "every part is written as drafted" in text
        assert "stops the run there" not in text
        assert "Up to 0" not in text

    def test_under_regenerate_the_budget_is_offered_as_before(self, client, story_schema):
        text = words(client.get(review(client, story_schema, output="x")))
        assert "Up to 6 chapter rewrites for the whole story" in text
        assert "buys no chapter rewrite" not in text

    def test_the_policy_reaches_the_pre_flight(self, client, story_schema, tmp_path):
        from tests.test_web_runs import stub_calls

        review(client, story_schema, output="x", gate_failure="fail")
        [argv] = [
            c["argv"]
            for c in stub_calls(tmp_path)
            if c["argv"][:1] == ["generate"] and "--dry-run" in c["argv"]
        ]
        assert "--gate-failure=fail" in argv


class TestARegenerationUnderARecordedPolicy:
    def test_no_rewrite_inside_the_chapter_is_offered(self, client, stories, monkeypatch):
        checkpointed(solo(stories))
        monkeypatch.setenv("MNP_STUB_REGEN_POLICY", "fail")
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        text = words(client.get(url))
        assert "None: the story was written under --gate-failure fail" in text
        assert "which buys no repair, so the new chapter is kept or discarded as" in text
        assert "Up to 0 rewrites" not in text

    def test_under_regenerate_its_own_allowance_is_offered(self, client, stories):
        checkpointed(solo(stories))
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        text = words(client.get(url))
        assert "Up to 2 rewrites inside the chapter" in text
        assert "which buys no repair" not in text


# -- the Run screen: where `fail` stopped -----------------------------------------------


def _record(event: str | None, message: str, **fields) -> str:
    body = {"ts": "2026-10-10T13:22:07+00:00", "level": "INFO", "message": message, **fields}
    if event:
        body["event"] = event
    return json.dumps(body)


def finished_generate(
    workspace: Path, bundle: Path, *, gate_stop: dict | None, **finish
) -> str:
    """A finished `generate` job in the index, its run.finish as the CLI
    writes it — with `gate_stop` (None included), or without the field at
    all when given `...`, as a run from before it was written."""
    run_id = "r_20261010_1322_abcd"
    run_dir = workspace / "runs" / run_id
    run_dir.mkdir(parents=True)
    fields = {"verdict": "fail", "spent_usd": 3.8, "calls": 12, "exit_code": 11, **finish}
    if gate_stop is not ...:
        fields["gate_stop"] = gate_stop
    lines = [
        _record("run.start", "generate", command="generate", bundle=str(bundle)),
        _record("run.finish", "fail", command="generate", **fields),
    ]
    (run_dir / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    JobIndex(workspace / "jobs.db").create(
        Job(
            run_id=run_id,
            command="generate",
            argv=["mnp-story", "generate", f"--output={bundle}"],
            cwd=str(workspace),
            bundle=str(bundle),
            status=jobs.FAILED,
            run_dir=str(run_dir),
            argv_path=str(run_dir / "argv.json"),
            events_path=str(run_dir / "events.jsonl"),
            stdout_path=str(run_dir / "stdout.log"),
            created_at=utc_now(),
            started_at=utc_now(),
            ended_at=utc_now(),
            exit_code=11,
            verdict="fail",
        )
    )
    return run_id


STOP = {
    "part": 1,
    "withheld": [2, 3],
    "reason": (
        "--gate-failure fail: part 1 failed its gates, so no later part's prose was "
        "written (part(s) 2, 3 left unwritten)"
    ),
}


@pytest.fixture
def run_page(stories, workspace, stub_program):
    def get(*, gate_stop) -> str:
        bundle = single(stories, "x")
        run_id = finished_generate(workspace, bundle, gate_stop=gate_stop)
        app = create_app(
            load_settings(stories_root=stories, workspace=workspace),
            program=stub_program,
            poll_s=POLL,
        )
        with TestClient(app, base_url=BASE) as c:
            page = c.get(f"/runs/{run_id}")
            assert page.status_code == 200
            live = c.get(f"/runs/{run_id}/live")
            assert live.status_code == 200
            return words(page), words(live)

    yield get
    _reap(workspace, stories)


class TestTheRunScreenSaysWhereFailStopped:
    def test_the_part_what_was_withheld_and_how_to_go_on(self, run_page):
        page, live = run_page(gate_stop=STOP)
        for text in (page, live):
            assert "Stopped at part 1." in text
            assert "It failed its gates under --gate-failure fail" in text
            assert "which buys no repair, so the run wrote its bundle" in text
            assert "parts 2, 3 were left unwritten" in text
            assert "no later part's prose was written" in text, "the run's own reason"
            assert "resume this story with --gate-failure regenerate" in text

    def test_one_part_withheld_is_said_in_the_singular(self, run_page):
        page, _ = run_page(gate_stop={**STOP, "withheld": [2]})
        assert "part 2 was left unwritten" in page

    def test_nothing_when_it_stopped_nothing(self, run_page):
        page, _ = run_page(gate_stop=None)
        assert "Stopped at part" not in page

    def test_nothing_from_a_run_that_predates_the_field(self, run_page):
        page, _ = run_page(gate_stop=...)
        assert "Stopped at part" not in page


class TestGateStopIsReadAsSaid:
    def test_read(self):
        stop = outcomes.gate_stop("generate", {"gate_stop": STOP})
        assert stop == outcomes.GateStop(part=1, withheld=[2, 3], reason=STOP["reason"])

    @pytest.mark.parametrize(
        "command, finish",
        [
            ("generate", None),
            ("generate", {}),
            ("generate", {"gate_stop": None}),
            ("generate", {"gate_stop": "part 1"}),
            ("generate", {"gate_stop": {"part": "one"}}),
            ("generate", {"gate_stop": {"part": True}}),
            ("regen-chapter", {"gate_stop": STOP}),
        ],
    )
    def test_anything_else_is_none(self, command, finish):
        assert outcomes.gate_stop(command, finish) is None

    def test_a_malformed_withheld_list_keeps_only_numbers(self):
        stop = outcomes.gate_stop("generate", {"gate_stop": {"part": 2, "withheld": [3, "x"]}})
        assert stop is not None and stop.withheld == [3]


# -- the Edit screen's Validate: validate's promotion note ----------------------------


def _note() -> dict:
    """A `cast_promotable` entry as validate writes it: the story side's own
    planner, on a recurring character in 30 of 100 scenes."""
    cast = [
        SimpleNamespace(character_id="hero", name="Hero", tier="principal", role="protagonist"),
        SimpleNamespace(character_id="ally", name="Ally", tier="recurring", role="ally"),
    ]
    [note] = plan_promotions(cast, {"ally": 30}, 100, GateConfig())[0]
    return note.model_dump(mode="json")


class TestTheEditValidateShowsPromotable:
    def _validate(self, client, stories, tmp_path, monkeypatch, promotable):
        solo(stories)
        override = tmp_path / "answer.json"
        override.write_text(json.dumps({"cast_promotable": promotable}), encoding="utf-8")
        monkeypatch.setenv("MNP_STUB_VALIDATE", str(override))
        response = client.post("/story/solo/edit/validate")
        assert response.status_code == 200
        return words(response)

    def test_the_note_in_a_sentence_once(self, client, stories, tmp_path, monkeypatch):
        text = self._validate(client, stories, tmp_path, monkeypatch, [_note()])
        assert "validate notes 1 character the cast check would move up a tier" in text
        sentence = "Ally is recurring in this script but in 30 of 100 scenes (30%)"
        assert sentence in text
        assert text.count(sentence) == 1, "said once, not again in the gate report"
        assert "validate changes no tier" in text

    def test_no_note_no_section(self, client, stories, tmp_path, monkeypatch):
        text = self._validate(client, stories, tmp_path, monkeypatch, [])
        assert "would move up a tier" not in text
