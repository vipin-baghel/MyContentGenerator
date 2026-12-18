"""The web side of the story-side fixes merged together. PRD 6.7, 6.8, 12.3, 12.5.

* The audit's minor contradictions are kept now (`quality_report.json`
  `minor_contradictions`, and a chapter warning each): the Continuity tab
  shows them, translated from the report and never recomputed, and leaves
  the section out for a report that predates the list. An `audit` run's
  per-chapter minor findings reach the Run screen and the Continuity tab.
* Calls of unknown cost are priced: the CLI reports `assumed_usd`, which its
  ceiling counts, on every spend event, every pre-flight's ceiling block and
  the checkpoint view. Wherever the web reasons about the ceiling it counts
  it too — a suggested ceiling that left it out was one the CLI called over.
* The `claude_cli` backend never uses `ANTHROPIC_API_KEY` or
  `ANTHROPIC_AUTH_TOKEN`, and every place that offers it says so.

Each finding here is built by the story side's own model, as the other
report tests build theirs.
"""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient
from tests.test_web_jobs import make_job
from tests.test_web_runs import BASE
from tests.test_web_screens import InProcessCLI, single

from mnp_core.infra.redaction import Redactor
from mnp_core.models.bundle import Spend
from mnp_story.audit import Contradiction as AuditFinding
from mnp_web import jobs, launch, outcomes, reports
from mnp_web.app import create_app
from mnp_web.library import StoryInfo, _checkpoint_spend
from mnp_web.programs import CREDENTIALS_NOTES, provider_status
from mnp_web.progress import read_run, reported_spend
from mnp_web.settings import load_settings
from mnp_web.views import fmt_spend

MINOR = AuditFinding(
    severity="minor",
    scene_id="0003",
    claim="The lamp is lit with a match",
    conflicts_with="Lamps on the quay are lit with flint",
    suggested_fix="Use flint",
)
OTHER = AuditFinding(
    severity="minor",
    scene_id="0031",
    claim="The ferry runs at night",
    conflicts_with="The ferry stopped running in chapter two",
)


def entry(chapter: str, finding: AuditFinding) -> dict:
    """One `minor_contradictions` item exactly as `bundle.quality_report` writes it."""
    return {"chapter_id": chapter, **finding.model_dump(mode="json")}


def warning(chapter: str, finding: AuditFinding) -> str:
    """The chapter warning `StoryRunner._compose_chapter` writes for it."""
    return f"{chapter}: minor contradiction {finding}"


def words(response) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)


# -- 1. minor contradictions --------------------------------------------------------


class TestMinorContradictionsInTheReport:
    def test_they_are_split_by_this_bundles_chapters(self) -> None:
        quality = {"minor_contradictions": [entry("ch_01", MINOR), entry("ch_05", OTHER)]}
        found = reports.minor_contradictions(quality, ["ch_01", "ch_02"])
        assert [c.claim for c in found.here] == [MINOR.claim]
        assert [c.claim for c in found.elsewhere] == [OTHER.claim]
        [here] = found.here
        assert (here.chapter, here.scene) == ("ch_01", "0003")
        assert here.conflicts_with == MINOR.conflicts_with
        assert here.suggested_fix == "Use flint"

    def test_a_report_from_before_the_list_says_nothing(self) -> None:
        assert reports.minor_contradictions({"warnings": []}, ["ch_01"]) is None
        assert reports.minor_contradictions(None) is None

    def test_an_empty_list_is_none_found(self) -> None:
        found = reports.minor_contradictions({"minor_contradictions": []}, ["ch_01"])
        assert found is not None and not found.here and not found.elsewhere

    def test_the_warning_is_not_shown_twice(self) -> None:
        """The detailed list carries the claim, the conflict and the fix; the
        warning is the same finding in a line, so it is left out."""
        quality = {
            "minor_contradictions": [entry("ch_01", MINOR)],
            "warnings": [warning("ch_01", MINOR), "ch_01: the inn's sign is never named"],
        }
        notes = reports.continuity(quality, ["ch_01"])
        [(chapter, kept)] = notes.here
        assert chapter == "ch_01"
        assert [n.kind for n in kept] == ["continuity"]

    def test_without_the_list_the_warning_is_filed_as_minor(self) -> None:
        """A report with the warning and not the list (a hand-trimmed one)
        still shows it, under its own kind rather than as a continuity note."""
        notes = reports.continuity({"warnings": [warning("ch_02", MINOR)]}, ["ch_02"])
        [(_, [note])] = notes.here
        assert note.kind == "minor"
        assert reports.NOTE_KINDS["minor"] == "Minor contradiction"
        assert note.text.startswith("minor contradiction [0003] The lamp is lit")

    def test_a_major_reported_under_warn_is_not_said_to_have_run_out(self) -> None:
        quality = {
            "warnings": [
                "ch_03: 2 unresolved contradiction(s) reported, not rewritten under "
                "--gate-failure warn"
            ]
        }
        [line] = reports.contradictions(quality, ["ch_03"]).lines
        assert "reported and not rewritten (--gate-failure warn)" in line
        assert "rewrites ran out" not in line

    def test_a_major_reported_under_fail_is_not_said_to_have_run_out(self) -> None:
        """`fail` buys no audit rewrite either (PRD 6.8)."""
        quality = {
            "warnings": [
                "ch_03: 2 unresolved contradiction(s) reported, not rewritten under "
                "--gate-failure fail"
            ]
        }
        [line] = reports.contradictions(quality, ["ch_03"]).lines
        assert "reported and not rewritten (--gate-failure fail)" in line
        assert "rewrites ran out" not in line


class TestMinorContradictionsOnTheContinuityTab:
    @pytest.fixture
    def make_client(self, stories_root, tmp_path, story_schema):
        def make() -> TestClient:
            app = create_app(
                load_settings(stories_root=stories_root, workspace=tmp_path / "ws")
            )
            app.state.story_cli = InProcessCLI(story_schema)
            return TestClient(app, base_url=BASE)

        return make

    @pytest.fixture
    def stories_root(self, tmp_path) -> Path:
        root = (tmp_path / "stories").resolve()
        root.mkdir()
        return root

    @staticmethod
    def _quality(path: Path, change) -> None:
        file = path / "quality_report.json"
        data = json.loads(file.read_text(encoding="utf-8"))
        change(data)
        file.write_text(json.dumps(data), encoding="utf-8")

    def test_a_fresh_bundle_carries_the_list(self, stories_root) -> None:
        """The real writer: a report it writes now has the key."""
        path = single(stories_root)
        data = json.loads((path / "quality_report.json").read_text(encoding="utf-8"))
        assert isinstance(data["minor_contradictions"], list)

    def test_they_are_shown_with_claim_conflict_and_fix(self, stories_root, make_client):
        path = single(stories_root)
        self._quality(
            path,
            lambda q: q.update(
                minor_contradictions=[entry("ch_01", MINOR)],
                warnings=[warning("ch_01", MINOR)],
            ),
        )
        tab = words(make_client().get("/story/solo?section=continuity"))
        assert "Minor contradictions" in tab
        assert "reported, never rewritten, and no part of the verdict" in tab
        assert "Claim The lamp is lit with a match" in tab
        assert "Contradicts Lamps on the quay are lit with flint" in tab
        assert "Suggested fix Use flint" in tab
        assert "not kept in the bundle" not in tab, "the old sentence is gone"
        assert tab.count("The lamp is lit with a match") == 1, "never twice"

    def test_none_is_said_when_the_report_lists_none(self, stories_root, make_client):
        path = single(stories_root)
        self._quality(path, lambda q: q.update(minor_contradictions=[]))
        tab = words(make_client().get("/story/solo?section=continuity"))
        assert "Minor contradictions" in tab
        assert re.search(r"Minor contradictions .*? None\.", tab)

    def test_a_report_from_before_the_list_has_no_section(self, stories_root, make_client):
        path = single(stories_root)
        self._quality(path, lambda q: q.pop("minor_contradictions", None))
        tab = words(make_client().get("/story/solo?section=continuity"))
        assert "Minor contradictions" not in tab
        assert "not kept in the bundle" not in tab

    def test_another_parts_are_kept_apart(self, stories_root, make_client):
        path = single(stories_root)
        self._quality(path, lambda q: q.update(minor_contradictions=[entry("ch_09", OTHER)]))
        tab = words(make_client().get("/story/solo?section=continuity"))
        assert "On chapters in other parts (1)" in tab
        assert "None on this bundle's chapters." in tab


def _audit_job(tmp_path: Path, finish: dict, report: dict | None):
    job = make_job(tmp_path, command="audit", status=jobs.SUCCEEDED)
    run_dir = Path(job.run_dir)
    run_dir.mkdir(parents=True)
    record = {"event": "run.finish", "command": "audit", **finish}
    Path(job.events_path).write_text(json.dumps(record) + "\n", encoding="utf-8")
    Path(job.stdout_path).write_text(json.dumps(report) if report else "", encoding="utf-8")
    return job


class TestAnAuditsMinorFindings:
    FINISH: ClassVar[dict] = {
        "verdict": "clean",
        "audited": ["ch_01", "ch_02"],
        "skipped": [],
        "not_audited": [],
        "contradictions": 0,
        "minor_contradictions": 1,
        "warnings": 0,
        "spent_usd": 0.56,
    }

    def test_they_are_read_by_chapter(self, tmp_path) -> None:
        report = {
            "verdict": "clean",
            "chapters": [
                {
                    "chapter_id": "ch_01",
                    "clean": True,
                    "contradictions": [],
                    "minor_contradictions": [MINOR.model_dump(mode="json")],
                    "warnings": [],
                },
                {"chapter_id": "ch_02", "clean": True, "contradictions": [], "warnings": []},
            ],
        }
        result = outcomes.audit_result(_audit_job(tmp_path, self.FINISH, report), Redactor(()))
        assert result.minor_contradictions == 1
        [flagged] = result.flagged
        assert flagged.chapter_id == "ch_01" and not flagged.contradictions
        [minor] = flagged.minor
        assert (minor.scene, minor.claim) == ("0003", MINOR.claim)
        assert "1 minor contradiction, reported and not counted in the verdict" in (
            result.sentence
        )
        assert result.sentence.startswith("Clean: no contradiction")

    def test_an_audit_from_before_them_counts_none(self, tmp_path) -> None:
        finish = {k: v for k, v in self.FINISH.items() if k != "minor_contradictions"}
        result = outcomes.audit_result(_audit_job(tmp_path, finish, None), Redactor(()))
        assert result.minor_contradictions is None
        assert "minor" not in result.sentence


# -- 3. assumed spend ---------------------------------------------------------------


def _preflight(*, spent: float, assumed: float | None, high: float = 10.0) -> dict:
    ceiling = {"max_cost": 20.0, "projection": "under", "spent_usd": spent}
    if assumed is not None:
        ceiling["assumed_usd"] = assumed
    return {
        "resume": True,
        "checkpoint": {"spent_usd": spent, "chapters_written": 2},
        "ceiling": ceiling,
        "estimate": {"confirmation_uses": "high", "high": {"usd": high}},
    }


class TestTheCeilingCountsAssumedSpend:
    def test_the_suggestion_adds_it(self, tmp_path) -> None:
        settings = load_settings(stories_root=tmp_path, workspace=tmp_path / "ws")
        payload = _preflight(spent=4.0, assumed=1.5)
        out = launch.policy(settings, payload)
        margin = settings.max_cost_margin
        assert out["suggested_max_cost"] == round(4.0 + 1.5 + 10.0 * (1 + margin), 2)
        assert out["assumed_usd"] == 1.5 and out["spent_usd"] == 4.0
        assert out["counted_usd"] == 5.5
        # The CLI's projection, against the suggestion: under.
        assert out["suggested_max_cost"] >= 4.0 + 1.5 + 10.0

    def test_a_payload_without_it_assumes_nothing(self, tmp_path) -> None:
        settings = load_settings(stories_root=tmp_path, workspace=tmp_path / "ws")
        out = launch.policy(settings, _preflight(spent=4.0, assumed=None))
        assert out["assumed_usd"] == 0.0
        margin = settings.max_cost_margin
        assert out["suggested_max_cost"] == round(4.0 + 10.0 * (1 + margin), 2)
        assert launch.assumed_before({}) == 0.0
        assert launch.counted_before({}) is None

    def test_a_ceiling_block_wins_over_the_checkpoints(self) -> None:
        payload = _preflight(spent=4.0, assumed=0.0)
        payload["checkpoint"]["assumed_usd"] = 3.0
        assert launch.assumed_before(payload) == 0.0
        del payload["ceiling"]
        assert launch.assumed_before(payload) == 3.0
        assert launch.counted_before(payload) == 7.0

    def test_a_new_run_counts_nothing(self, tmp_path) -> None:
        settings = load_settings(stories_root=tmp_path, workspace=tmp_path / "ws")
        payload = {"estimate": {"confirmation_uses": "high", "high": {"usd": 10.0}}}
        out = launch.policy(settings, payload)
        assert out["assumed_usd"] == 0.0 and out["counted_usd"] == 0.0


def _events(path: Path, records: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


class TestTheRunScreenCountsIt:
    RECORDS: ClassVar[list[dict]] = [
        {"event": "run.start", "command": "generate", "max_cost": 10.0},
        {
            "event": "spend",
            "stage": "chapter",
            "max_cost": 10.0,
            "spent_usd": 4.0,
            "calls": 6,
            "failed_calls": 1,
            "unknown_cost_calls": 1,
            "assumed_usd": 1.45,
        },
    ]

    def test_the_meter_is_what_the_ceiling_counts(self, tmp_path) -> None:
        view = read_run(
            _events(tmp_path / "e.jsonl", self.RECORDS), "generate", Redactor(()), final=False
        )
        assert view.spent_usd == 4.0 and view.assumed_usd == 1.45
        assert view.counted_usd == pytest.approx(5.45)
        assert view.share_of_ceiling == pytest.approx(0.545)

    def test_an_older_cli_assumes_nothing(self, tmp_path) -> None:
        records = [dict(r) for r in self.RECORDS]
        records[1].pop("assumed_usd")
        view = read_run(
            _events(tmp_path / "e.jsonl", records), "generate", Redactor(()), final=False
        )
        assert view.assumed_usd == 0.0 and view.share_of_ceiling == pytest.approx(0.4)

    def test_it_never_falls(self, tmp_path) -> None:
        later = {**self.RECORDS[1], "event": "heartbeat", "assumed_usd": 0.0}
        view = read_run(
            _events(tmp_path / "e.jsonl", [*self.RECORDS, later]),
            "generate",
            Redactor(()),
            final=False,
        )
        assert view.assumed_usd == 1.45

    def test_the_library_and_story_screens_are_told(self, tmp_path) -> None:
        spend = reported_spend(
            _events(tmp_path / "e.jsonl", self.RECORDS), "generate", Redactor(())
        )
        assert spend.assumed_usd == 1.45 and spend.unknown_cost_calls == 1


class TestTheSpendLine:
    SPEND = Spend(total_usd=4.0, calls=6, unknown_cost_calls=1)

    def test_a_floor_says_what_is_assumed(self) -> None:
        text = fmt_spend(self.SPEND, 1.45)
        assert text.startswith("$4.00 over 6 calls")
        assert "1 of unknown cost, so this is a floor" in text
        assert "the ceiling assumes about $1.45 for them" in text

    def test_without_it_the_old_words(self) -> None:
        expected = "$4.00 over 6 calls (1 of unknown cost, so this is a floor)"
        assert fmt_spend(self.SPEND) == expected

    def test_a_checkpoint_carries_it_to_the_library(self, tmp_path) -> None:
        story = StoryInfo(path=tmp_path, rel="x")
        view = SimpleNamespace(
            spend={"spent_usd": 4.0, "calls": 6, "unknown_cost_calls": 1, "assumed_usd": 1.45}
        )
        _checkpoint_spend(story, view)
        assert story.spend.total_usd == 4.0 and story.spend_assumed_usd == 1.45
        older = StoryInfo(path=tmp_path, rel="y")
        _checkpoint_spend(older, SimpleNamespace(spend={"spent_usd": 4.0, "calls": 6}))
        assert older.spend_assumed_usd == 0.0


# -- 4. the backend that bills the Claude Code login uses no API key ------------------


class TestClaudeCodeUsesNoKey:
    def test_the_status_says_so(self) -> None:
        answer = {
            "claude_cli": {"name": "claude_cli", "ready": True, "detail": "found"},
            "anthropic": {"name": "anthropic", "ready": False, "detail": "no credentials"},
        }
        claude, anthropic = provider_status(None, answer)
        assert claude.name == "claude_cli"
        assert (
            "does not use ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or ANTHROPIC_BASE_URL"
            in claude.credentials
        )
        assert "only by a run on the anthropic backend" in claude.credentials
        assert anthropic.credentials == ""

    def test_the_clis_own_words_win(self) -> None:
        answer = {"claude_cli": {"ready": True, "credentials": "its own words"}}
        [claude] = [s for s in provider_status(None, answer) if s.name == "claude_cli"]
        assert claude.credentials == "its own words"

    def test_nothing_is_said_with_mnp_story_unasked(self) -> None:
        # Nobody here knows which mnp-story would run, so nothing is claimed
        # of what it does with a key: the fixed sentence is only the fallback
        # for an entry mnp-story answered without its own.
        statuses = provider_status(None, None, unavailable="not installed")
        assert all(s.credentials == "" for s in statuses)

    def test_the_fallback_is_for_an_answer_without_it(self) -> None:
        answer = {"claude_cli": {"ready": True, "detail": "found"}}
        [claude] = [s for s in provider_status(None, answer) if s.name == "claude_cli"]
        assert claude.credentials == CREDENTIALS_NOTES["claude_cli"]


@pytest.fixture
def client(tmp_path, stub_program, monkeypatch):
    """A started app driving the stub as its mnp-story."""
    from tests.test_web_runs import POLL, _reap

    for name in list(os.environ):
        kept = ("MNP_STUB_SCHEMA", "MNP_STUB_LOG")
        if name.startswith("MNP_STUB_") and name not in kept:
            monkeypatch.delenv(name)
    stories = (tmp_path / "stories").resolve()
    stories.mkdir(exist_ok=True)
    workspace = (tmp_path / "ws").resolve()
    app_ = create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        poll_s=POLL,
        stop_grace_s=0.5,
    )
    with TestClient(app_, base_url=BASE) as c:
        yield c
    _reap(workspace, stories)


class TestAResumesReviewCountsIt:
    """A checkpoint whose run timed out once: the CLI assumed a price for
    the call, and the review, the suggestion and the Library all count it."""

    @pytest.fixture
    def unfinished(self, tmp_path) -> Path:
        path = (tmp_path / "stories").resolve() / "halfway"
        state = path / ".work" / "story_state.json"
        state.parent.mkdir(parents=True)
        costs = {"total_usd": 4.2, "calls": 21, "unknown_cost_calls": 1, "assumed_usd": 1.5}
        state.write_text(json.dumps({"costs": costs, "chapters": [{}] * 3}), encoding="utf-8")
        return path

    def test_the_review_and_the_library_say_it(self, client, unfinished, story_schema):
        from tests.test_web_new import review

        row = words(client.get("/"))
        # The stub's checkpoint view counts no call of unknown cost, only the price.
        assert "about $1.50 assumed for calls of unknown cost, which the ceiling counts" in row
        url = review(
            client, story_schema, premise="stub:ok", output="halfway", resume_of="halfway"
        )
        text = words(client.get(url))
        assert (
            "Spent so far $4.20 over 21 calls, 3 chapters written, and about $1.50 "
            "assumed for calls of unknown cost"
        ) in text
        assert "and the $1.50 assumed for its calls of unknown cost, which the ceiling" in text


class TestClaudeCodeUsesNoKeyOnThePages:
    NOTE = "It does not use ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or ANTHROPIC_BASE_URL"

    def test_the_settings_screen_says_it(self, client) -> None:
        page = client.get("/settings")
        entry = re.search(r"<code>claude_cli</code></dt>\s*<dd>(.*?)</dd>", page.text, re.S)
        assert self.NOTE in html.unescape(entry.group(1))
        other = re.search(r"<code>anthropic</code></dt>\s*<dd>(.*?)</dd>", page.text, re.S)
        assert self.NOTE not in html.unescape(other.group(1))

    def test_the_new_story_choice_says_it(self, client) -> None:
        page = client.get("/new?command=generate").text
        field = re.search(r'<fieldset class="backend".*?</fieldset>', page, re.S).group(0)
        options = re.findall(r'<div class="backend-option">(.*?)</div>', field, re.S)
        [claude] = [o for o in options if 'value="claude_cli"' in o]
        [anthropic] = [o for o in options if 'value="anthropic"' in o]
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", claude)).split())
        assert self.NOTE in text
        assert "a run on it bills the Claude Code login alone" in text
        assert "They are used only by a run on the anthropic backend" in text
        assert self.NOTE not in anthropic
