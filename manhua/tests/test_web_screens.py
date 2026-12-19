"""The Library and Story screens. PRD 12.5, 12.9.

Route tests over fixture bundles written by the real story side. The blueprint,
cast and outline views are `mnp-story show --json`; here they are answered by
the real CLI run in this interpreter (`InProcessCLI`), so the payload the
screen consumes is the CLI's own and no process is started — except in the one
test that runs the installed console script to prove the same.

Nothing here writes to a bundle, and one test checks exactly that.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.conftest import write_story_bundle

from mnp_core.infra.costs import CostTracker
from mnp_core.models.results import Usage
from mnp_web.app import create_app
from mnp_web.commands import Roots
from mnp_web.library import (
    BUNDLE,
    IN_PROGRESS,
    INCOMPLETE,
    MULTIPART,
    OUTLINE_ONLY,
    Library,
    resolve_story_path,
)
from mnp_web.programs import find_program
from mnp_web.routes.story import SECTIONS
from mnp_web.settings import load_settings
from mnp_web.storycli import CLIResult, StoryCLI, StoryCLIError

BASE = "http://127.0.0.1:8080"
TITLE = "The Hundredfold Hunter Who Counted"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)


class InProcessCLI(StoryCLI):
    """`mnp-story`, run in this interpreter rather than as a child process.

    The payload is the real CLI's stdout, parsed exactly as `StoryCLI.run`
    parses it; only the process is missing. Records every call, so a test can
    count them.
    """

    def __init__(self, schema: dict) -> None:
        super().__init__(["mnp-story-in-process"])
        self._schema = schema
        self.calls: list[list[str]] = []
        # CliRunner swaps sys.stdout for the whole interpreter, so two at once
        # (the outline section asks for two views in parallel) would collide.
        # Real child processes have no such limit.
        self._one_at_a_time = threading.Lock()

    @property
    def installed(self) -> bool:
        """Always: the CLI is this interpreter's."""
        return True

    def run(self, args, *, timeout_s=None) -> CLIResult:
        from typer.testing import CliRunner

        from mnp_story.cli import app

        with self._one_at_a_time:
            self.calls.append(list(args))
            result = CliRunner().invoke(app, list(args))
        payload = json.loads(result.stdout)
        if "error" in payload:
            raise StoryCLIError(
                payload["error"],
                payload.get("detail", ""),
                exit_code=payload.get("exit_code"),
                status=422,
                payload=payload,
            )
        return CLIResult(payload, result.exit_code)

    def shows(self) -> list[str]:
        return [
            next(a for a in c if a.startswith("--what=")) for c in self.calls if c[0] == "show"
        ]


class MissingCLI(StoryCLI):
    """mnp-story not installed (NFR20)."""

    def __init__(self) -> None:
        super().__init__(["missing"])

    def schema(self) -> dict:
        raise StoryCLIError("ProgramMissing", "mnp-story is not installed", status=503)

    def run(self, args, *, timeout_s=None) -> CLIResult:
        raise AssertionError("nothing should run when the program is missing")


# -- fixture stories ------------------------------------------------------------------


def spend(*usd: float) -> CostTracker:
    costs = CostTracker()
    for amount in usd or (0.75, 0.5):
        costs.add(Usage(cost_usd=amount, model="m"), stage="chapter")
    return costs


def single(root: Path, name: str = "solo", *, costs: bool = True, premise: str = "") -> Path:
    return write_story_bundle(
        root / name,
        costs=spend() if costs else None,
        premise=premise or f"premise of the {name} story",
    )


def multi(root: Path, name: str = "saga", *, costs: bool = True) -> Path:
    from tests.test_parts import make_plan, run

    from mnp_story.bundle import write_story

    path = root / name
    write_story(
        path,
        run(),
        make_plan(),
        premise=f"premise of the {name} story",
        generator="mnp-story test",
        models={"chapter": "m"},
        costs=spend(2.0, 1.25) if costs else None,
    )
    return path


def outline_only(root: Path, monkeypatch, name: str = "draft") -> Path:
    """What `mnp-story outline` writes, by running it (in process, stubbed)."""
    from tests.test_bible import AUDIT_CLEAN, bible_payload
    from tests.test_cli_json import Queued, inject
    from tests.test_outline import outline_payload
    from typer.testing import CliRunner

    from mnp_story.cli import app

    inject(monkeypatch, Queued(bible_payload(), AUDIT_CLEAN, outline_payload()))
    path = root / name
    result = CliRunner().invoke(
        app,
        [
            "outline",
            "-p",
            f"premise of the {name} story",
            "-o",
            str(path),
            "--no-name-gate",
            "--arcs",
            "4-4",
            # A paid command with no terminal spends nothing without it.
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    return path


def in_progress(root: Path, name: str = "running") -> Path:
    """A checkpoint and nothing else: `generate` writes its bundle at the end.
    Its contents are the story side's business; the web never parses them."""
    work = root / name / ".work"
    work.mkdir(parents=True)
    (work / "story_state.json").write_text('{"state_version": 1}', encoding="utf-8")
    return root / name


def _edit_by_hand(path: Path) -> None:
    """Change one narration line, as an operator would, without validating."""
    data = json.loads((path / "script.json").read_text(encoding="utf-8"))
    data["chapters"][0]["scenes"][0]["narration"] += " Edited by hand."
    (path / "script.json").write_text(json.dumps(data), encoding="utf-8")


def malformed(root: Path, name: str = "broken") -> Path:
    path = root / name
    path.mkdir(parents=True)
    (path / "bundle.json").write_text("{this is not json", encoding="utf-8")
    return path


@pytest.fixture
def stories(tmp_path) -> Path:
    root = (tmp_path / "stories").resolve()
    root.mkdir()
    return root


@pytest.fixture
def make_client(stories, tmp_path, story_schema):
    """A client whose `show` calls are the real CLI, in process. Never started
    (no `with`), so the supervisor never touches its workspace."""

    def make(cli: StoryCLI | None = None, **settings) -> TestClient:
        settings.setdefault("workspace", tmp_path / "ws")
        app = create_app(load_settings(stories_root=stories, **settings))
        app.state.story_cli = cli if cli is not None else InProcessCLI(story_schema)
        return TestClient(app, base_url=BASE)

    return make


def page_text(response) -> str:
    return " ".join(response.text.split())


def words(response) -> str:
    """The page as a reader sees it: tags dropped, entities read, whitespace
    collapsed."""
    import html
    import re

    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


# -- the library ----------------------------------------------------------------------------


class TestLibrary:
    def test_every_kind_of_story_is_listed(self, stories, make_client, monkeypatch) -> None:
        single(stories)
        multi(stories)
        outline_only(stories, monkeypatch)
        in_progress(stories)
        malformed(stories)
        response = make_client().get("/")
        assert response.status_code == 200
        text = page_text(response)
        for rel in ("solo", "saga", "draft", "running", "broken"):
            assert f'href="/story/{rel}"' in response.text, rel
        for label in (
            "Single video",
            "Multi-part story",
            "Outline only",
            "Run in progress or interrupted",
            "Incomplete",
        ):
            assert label in text
        assert "premise of the saga story" in text
        assert "premise of the draft story" in text

    def test_kinds_are_classified(self, stories, monkeypatch) -> None:
        single(stories)
        multi(stories)
        outline_only(stories, monkeypatch)
        in_progress(stories)
        malformed(stories)
        kinds = {s.rel: s.kind for s in Library(stories).stories()}
        assert kinds == {
            "solo": BUNDLE,
            "saga": MULTIPART,
            "draft": OUTLINE_ONLY,
            "running": IN_PROGRESS,
            "broken": INCOMPLETE,
        }

    def test_a_malformed_story_is_a_row_with_its_problem(self, stories, make_client) -> None:
        single(stories)
        malformed(stories)
        bad = single(stories, "badscript")
        (bad / "script.json").write_text("{}", encoding="utf-8")
        response = make_client().get("/")
        assert response.status_code == 200
        text = page_text(response)
        assert "bundle.json is not a valid manifest: document: Invalid JSON" in text
        assert "badscript/script.json: failed contract validation" in text.replace("\\", "/")
        assert TITLE in text, "the good story is still listed"
        assert str(stories / "badscript") not in text, "paths under the root, not absolute"

    def test_a_multipart_story_shows_its_parts(self, stories, make_client) -> None:
        multi(stories)
        text = page_text(make_client().get("/"))
        assert "2 of 2 written" in text
        assert "Part 1:" in text and "Part 2:" in text

    def test_spend_when_recorded_and_unknown_when_not(self, stories, make_client) -> None:
        single(stories, "paid")
        multi(stories, "parts")
        single(stories, "older", costs=False)
        text = page_text(make_client().get("/"))
        assert "$1.25" in text, "the single bundle's bundle.json"
        assert "$3.25" in text, "the multi-part story's story.json"
        assert "written before mnp-story recorded spend" in text

    def test_the_outline_spend_is_its_plan_json(
        self, stories, make_client, monkeypatch
    ) -> None:
        outline_only(stories, monkeypatch)
        text = page_text(make_client().get("/"))
        assert "$0.03" in text

    def test_an_in_progress_run_shows_what_its_checkpoint_says(
        self, stories, make_client
    ) -> None:
        """Its spend and what it holds are its checkpoint's, as mnp-story
        reads it (here, a checkpoint that holds nothing yet)."""
        in_progress(stories)
        text = words(make_client().get("/"))
        assert "$0.00" in text and "so far, as its checkpoint records it" in text
        assert "a run's checkpoint, holding nothing yet" in text
        assert "A resume would buy nothing from it" in text

    def test_the_verdict_is_the_bundles_not_a_stale_report(self, stories, make_client) -> None:
        """`validate` re-stamps bundle.json and leaves quality_report.json as
        the run wrote it, so after a re-check the two disagree."""
        path = single(stories)
        _revalidate_failing(path)
        quality = json.loads((path / "quality_report.json").read_text(encoding="utf-8"))
        assert quality["verdict"] == "pass_with_warnings", "the stale one"
        text = page_text(make_client().get("/"))
        assert "Fail" in text
        assert "Pass with warnings" not in text

    def test_a_stale_index_verdict_is_not_the_parts(self, stories, make_client) -> None:
        path = multi(stories)
        index = json.loads((path / "story.json").read_text(encoding="utf-8"))
        for part in index["parts"]:
            part["gates"] = "pass"  # as written before a re-check changed it
        (path / "story.json").write_text(json.dumps(index), encoding="utf-8")
        story = Library(stories).story(path)
        assert story.verdict == "fail"
        assert [p.verdict for p in story.parts] == ["fail", "fail"]
        assert [p.indexed_verdict for p in story.parts] == ["pass", "pass"]
        text = page_text(make_client().get("/"))
        assert "Pass" not in text.replace("Pass with", "")

    def test_the_environment_is_on_the_settings_screen(self, make_client, monkeypatch) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-NEVER-SHOWN")
        client = make_client()
        assert "Environment" not in page_text(client.get("/"))
        text = page_text(client.get("/settings"))
        assert "Environment" in text and "mnp-story" in text
        assert "LLM backend <code>anthropic</code>" in text
        assert "LLM backend <code>claude_cli</code>" in text
        assert "NEVER-SHOWN" not in text

    def test_an_empty_root_says_so(self, make_client) -> None:
        assert "No stories yet" in make_client().get("/").text

    def test_the_workspace_is_not_a_story(self, stories, make_client) -> None:
        workspace = stories / "webspace"
        in_progress(stories, "webspace")  # looks like a run, is the workspace
        client = make_client(workspace=workspace)
        assert 'href="/story/webspace"' not in client.get("/").text
        assert client.get("/story/webspace").status_code == 404

    def test_nested_stories_are_found(self, stories, make_client) -> None:
        (stories / "drafts").mkdir()
        single(stories / "drafts", "deep")
        assert 'href="/story/drafts/deep"' in make_client().get("/").text


def _revalidate_failing(path: Path) -> None:
    """Open the story's one thread in its record and re-run `validate`, as an
    operator's hand edit then re-check would: the structural gate fails."""
    from mnp_story.validate import validate_bundle

    record = json.loads((path / "continuity.json").read_text(encoding="utf-8"))
    for thread in record["threads"].values():
        thread.update(status="open", resolved_by_scene_id="", resolved_in_chapter="")
    (path / "continuity.json").write_text(json.dumps(record), encoding="utf-8")
    assert validate_bundle(path).verdict == "fail"


# -- the story screen ----------------------------------------------------------------------

EXPECT = {
    "report": ["What failed", "Repeated phrases", "What passed", "Power progression"],
    "transcript": ['id="ch_01"', "The runner crossed the 3 threshold"],
    "blueprint": ["Hunter Ranks", "Each tick burns a memory", "Gates spawn on a fixed cycle"],
    "cast": ["Noh Kiyan", "Seo Danbi", "To clear her guild"],
    "outline": ["Arc 1", "Threads"],
    "originality": ["Genre conventions only", "Provenance"],
    "continuity": ["What the run noted"],
}


class TestStoryScreen:
    @pytest.mark.parametrize("section", list(SECTIONS))
    def test_every_section_renders_for_a_single_bundle(self, stories, make_client, section):
        single(stories)
        response = make_client().get(f"/story/solo?section={section}")
        assert response.status_code == 200
        assert f'aria-current="page">{SECTIONS[section]}</a>' in response.text
        for expected in EXPECT[section]:
            assert expected in response.text, (section, expected)
        assert "could not show" not in response.text

    @pytest.mark.parametrize("part", [1, 2])
    @pytest.mark.parametrize("section", list(SECTIONS))
    def test_every_section_renders_for_each_part(self, stories, make_client, section, part):
        multi(stories)
        response = make_client().get(f"/story/saga?part={part}&section={section}")
        assert response.status_code == 200
        text = page_text(response)
        assert f"Part {part} of 2" in text
        assert "could not show" not in text
        if section == "outline":
            assert "What does part 2 finally answer?" in text
            assert "across 2 parts cut on arc boundaries" in text
        if section == "report":
            assert "Promised answers" in text and "Structural" in text

    def test_the_header_carries_the_facts(self, stories, make_client) -> None:
        single(stories)
        text = page_text(make_client().get("/story/solo"))
        assert TITLE in text
        assert "Pass with warnings" in text
        assert "$1.25 over 2 calls" in text
        assert "by mnp-story test" in text
        assert "Validated" in text and "Genre conventions only" in text
        assert "premise of the solo story" in text

    def test_the_gate_report_is_the_default_section(self, stories, make_client) -> None:
        single(stories)
        text = make_client().get("/story/solo").text
        assert 'aria-current="page">Gate report</a>' in text
        assert "From quality_report.json" in text

    def test_a_stale_verdict_is_never_presented_as_current(self, stories, make_client) -> None:
        path = single(stories)
        _revalidate_failing(path)
        text = page_text(make_client().get("/story/solo?section=report"))
        assert "From validation_report.json" in text
        assert "Not shippable" in text
        assert "“what it wants” is still open" in text

    def test_detail_older_than_the_stamp_is_labelled(self, stories, make_client) -> None:
        """Re-stamped an hour after generation, with the only validation report
        on disk older still: no detail file describes the current stamp."""
        from datetime import datetime, timedelta

        path = single(stories)
        _revalidate_failing(path)
        manifest = json.loads((path / "bundle.json").read_text(encoding="utf-8"))
        stamp = datetime.fromisoformat(manifest["validated_at"].replace("Z", "+00:00"))
        manifest["validated_at"] = (stamp + timedelta(hours=1)).isoformat()
        (path / "bundle.json").write_text(json.dumps(manifest), encoding="utf-8")
        report = json.loads((path / "validation_report.json").read_text(encoding="utf-8"))
        report["validated_at"] = (stamp - timedelta(days=1)).isoformat()
        (path / "validation_report.json").write_text(json.dumps(report), encoding="utf-8")
        text = page_text(make_client().get("/story/solo?section=report"))
        assert "may not describe the current script" in text
        assert "Not shippable" in text, "the verdict is still the stamp's"

    def test_an_edit_since_validation_is_flagged(self, stories, make_client) -> None:
        path = single(stories)
        # A real edit: staleness is decided by content, so a moved clock
        # alone (a copy) is not one (story-bundle-13).
        _edit_by_hand(path)
        later = (path / "bundle.json").stat().st_mtime + 3600
        os.utime(path / "script.json", (later, later))
        text = page_text(make_client().get("/story/solo?section=transcript"))
        # In the words every screen uses (`library.stale_reason`).
        assert "script.json was edited after its last validation" in text
        assert "may not match the script" in text

    def test_a_multipart_part_directory_is_shown_inside_its_story(
        self, stories, make_client
    ) -> None:
        multi(stories)
        response = make_client().get("/story/saga/part_02?section=cast", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/story/saga?part=2&section=cast"

    def test_a_planned_part_offers_what_exists(self, stories, make_client) -> None:
        path = multi(stories)
        index = json.loads((path / "story.json").read_text(encoding="utf-8"))
        index["parts"].append(
            {
                "number": 3,
                "bundle": None,
                "status": "planned",
                "title": "Part three",
                "arcs": ["arc_5"],
                "chapters": ["ch_05"],
                "words": 0,
                "gates": None,
            }
        )
        (path / "story.json").write_text(json.dumps(index), encoding="utf-8")
        response = make_client().get("/story/saga?part=3&section=report")
        text = page_text(response)
        assert response.status_code == 200
        assert "This part is planned" in text
        assert (
            'class="tab-off" title="This part is planned but not written yet.">Gate report'
            in response.text
        )
        assert 'aria-current="page">Blueprint</a>' in response.text, "the first that exists"

    def test_an_outline_only_story(self, stories, make_client, monkeypatch) -> None:
        outline_only(stories, monkeypatch)
        client = make_client()
        text = page_text(client.get("/story/draft"))
        assert "Outline only" in text and "Nothing has been gated yet" in text
        assert "$0.03 over 3 calls" in text
        outline = page_text(client.get("/story/draft?section=outline"))
        assert "4 arcs, 15 chapters" in outline

    def test_an_in_progress_run(self, stories, make_client) -> None:
        in_progress(stories)
        text = words(make_client().get("/story/running"))
        assert "A run has checkpointed here" in text
        assert "a resume would buy nothing from it" in text
        assert "Nothing to show yet" in text

    def test_htmx_swaps_only_the_body(self, stories, make_client) -> None:
        multi(stories)
        response = make_client().get(
            "/story/saga?part=2&section=cast",
            headers={"HX-Request": "true", "HX-Target": "story-body"},
        )
        assert response.status_code == 200
        assert "<html" not in response.text and "<h1>" not in response.text
        assert 'aria-label="Sections"' in response.text
        assert "Seo Danbi" in response.text
        assert "HX-Request" in response.headers["vary"]
        # A history restore wants the whole page back.
        restore = make_client().get(
            "/story/saga?part=2",
            headers={
                "HX-Request": "true",
                "HX-Target": "story-body",
                "HX-History-Restore-Request": "true",
            },
        )
        assert "<html" in restore.text

    def test_every_tab_is_an_ordinary_link_too(self, stories, make_client) -> None:
        """No JavaScript needed: HTMX only improves links that already work."""
        multi(stories)
        text = make_client().get("/story/saga").text
        for key in SECTIONS:
            assert f'href="/story/saga?part=1&amp;section={key}"' in text, key
        assert 'href="/story/saga?part=2"' in text


def _edit_json(path: Path, change) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def _set_quality(path: Path, **fields) -> None:
    _edit_json(path / "quality_report.json", lambda data: data.update(fields))


class TestNothingIsOverstated:
    """What the screens claim is only ever what was checked."""

    def test_a_missing_part_is_not_summarised_by_the_rest(self, stories, make_client) -> None:
        import shutil

        path = multi(stories)
        shutil.rmtree(path / "part_02")
        story = Library(stories).story(path)
        assert story.verdict is None and story.complete is False
        assert [p.state for p in story.parts] == ["written", "missing"]
        client = make_client()
        library = words(client.get("/"))
        assert "Incomplete" in library and "Part 2: bundle missing" in library
        header = words(client.get("/story/saga"))
        assert "Not every part of this story reads" in header
        assert "ready to read" not in header and "worst of the parts' verdicts" not in header

    def test_a_script_that_fails_the_contract_has_no_verdict(
        self, stories, make_client
    ) -> None:
        bad = single(stories, "badscript")
        (bad / "script.json").write_text("{}", encoding="utf-8")
        story = Library(stories).story(bad)
        assert story.kind == INCOMPLETE and story.verdict is None
        client = make_client()
        assert "Pass with warnings" not in words(client.get("/"))
        report = words(client.get("/story/badscript?section=report"))
        assert "cannot be produced until the script is fixed" in report

    def test_unwritten_parts_are_not_called_ready(self, stories, make_client) -> None:
        path = multi(stories)
        for part in ("part_01", "part_02"):
            _edit_json(path / part / "bundle.json", lambda m: m["gates"].update(quality="pass"))
        _edit_json(
            path / "story.json",
            lambda index: index["parts"].append(
                {"number": 3, "status": "planned", "chapters": ["ch_05"], "gates": None}
            ),
        )
        header = words(make_client().get("/story/saga"))
        assert "For the 2 written parts of 3, the worst of their verdicts:" in header
        assert "The other 1 has no prose yet, so nothing in it has been checked." in header
        assert "The story is ready" not in header

    def test_a_structural_gate_that_could_not_run_is_not_verified(
        self, stories, make_client
    ) -> None:
        from mnp_story.validate import validate_bundle

        path = single(stories)
        (path / "story_bible.json").unlink()
        assert validate_bundle(path).verdict == "pass_with_warnings"
        text = words(make_client().get("/story/solo?section=report"))
        assert "could not run, so the story's structure is not verified" in text
        assert "Nothing structural is wrong" not in text

    def test_no_audit_is_never_a_clean_audit(self, stories, make_client) -> None:
        path = single(stories)
        _set_quality(path, audited_chapters=[])
        client = make_client()
        report = words(client.get("/story/solo?section=report"))
        assert "Not audited: the consistency audit did not run" in report
        assert "every chapter's final audit was clean" not in report
        notes = words(client.get("/story/solo?section=continuity"))
        assert "none were looked for" in notes
        assert "the audit and the record raised nothing" not in notes

    def test_a_report_that_predates_the_audit_record_claims_nothing(
        self, stories, make_client
    ) -> None:
        path = single(stories)
        _edit_json(path / "quality_report.json", lambda q: q.pop("audited_chapters"))
        report = words(make_client().get("/story/solo?section=report"))
        assert "None recorded." in report
        assert "every chapter's final audit was clean" not in report

    def test_a_clean_audit_still_says_so(self, stories, make_client) -> None:
        single(stories)
        report = words(make_client().get("/story/solo?section=report"))
        assert "None: every chapter's final audit was clean." in report

    def test_an_originality_audit_that_did_not_run_is_not_a_result(
        self, stories, make_client
    ) -> None:
        """`--no-originality-audit`: bundle.json still says `tropes_only`, the
        writer's default."""
        path = single(stories)
        _edit_json(path / "originality_report.json", lambda r: r.update(audit=None))
        client = make_client()
        section = words(client.get("/story/solo?section=originality"))
        assert "Not audited" in section
        assert "Genre conventions only" not in section
        assert "that is the value it carries when no audit ran" in section
        header = words(client.get("/story/solo?section=transcript"))
        assert "Originality Not audited" in header
        assert "Genre conventions only" not in header

    def test_a_name_check_with_no_names_is_not_a_pass(self, stories, make_client) -> None:
        path = single(stories)
        client = make_client()
        # The fixture's run loaded no names into its gate.
        text = words(client.get("/story/solo?section=originality"))
        assert "Premise check not checked" in text and "Name check not checked" in text

        def three_names(record: dict) -> None:
            # As a run with a list of three writes it. With none the gate is
            # left out of the report and listed as not run (story-bundle-9).
            record["gates"] = [g for g in record["gates"] if g["name"] != "name_collision"]
            record["gates"].append(
                {
                    "name": "name_collision",
                    "severity": "soft",
                    "passed": True,
                    "findings": [],
                    "stats": {"checked": 3},
                }
            )
            record["gates_not_run"] = []

        _edit_json(path / "quality_report.json", three_names)
        text = words(make_client().get("/story/solo?section=originality"))
        assert "Premise check pass" in text and "Name check pass" in text

    def test_each_part_lists_only_its_own_contradictions(self, stories, make_client) -> None:
        path = multi(stories)
        claims = [
            {"chapter_id": "ch_02", "scene_id": "0010", "claim": "PART-ONE-CLAIM"},
            {"chapter_id": "ch_04", "scene_id": "0030", "claim": "PART-TWO-CLAIM"},
        ]
        for part in ("part_01", "part_02"):
            _set_quality(path / part, unresolved_contradictions=claims)
        html = make_client().get("/story/saga?part=1&section=report").text
        shipped, elsewhere = html.split("On chapters not in this part")
        assert "PART-ONE-CLAIM" in shipped and "PART-TWO-CLAIM" not in shipped
        assert "PART-TWO-CLAIM" in elsewhere
        assert 'href="/story/saga?part=1&amp;section=transcript#ch_02"' in shipped
        assert 'href="/story/saga?part=2&amp;section=transcript#ch_04"' in elsewhere

    def test_the_part_header_lists_the_scripts_chapters(self, stories, make_client) -> None:
        """`validate` re-derives the bundle from the script and never rewrites
        story.json's list."""
        path = multi(stories)
        _edit_json(
            path / "story.json",
            lambda index: index["parts"][0].update(chapters=["ch_01", "ch_02", "ch_09"]),
        )
        text = words(make_client().get("/story/saga?part=1"))
        assert "Chapters 2 (ch_01, ch_02)" in text and "ch_09" not in text


class TestBadValuesAreRowsNotErrors:
    def test_an_outline_plan_with_a_bad_part_count(
        self, stories, make_client, monkeypatch
    ) -> None:
        path = outline_only(stories, monkeypatch)
        single(stories)
        _edit_json(path / "plan.json", lambda plan: plan.update(parts="two"))
        client = make_client()
        library = client.get("/")
        assert library.status_code == 200
        assert TITLE in library.text, "every other story is still listed"
        assert "plan.json: parts is &#39;two&#39;, not a number" in library.text
        assert client.get("/story/draft").status_code == 200

    def test_a_report_stat_of_the_wrong_type(self, stories, make_client) -> None:
        path = single(stories)
        _edit_json(
            path / "quality_report.json",
            lambda q: [
                g["stats"].update(sentences="many", closed="all", total_ngrams="x")
                for g in q["gates"]
            ],
        )
        response = make_client().get("/story/solo?section=report")
        assert response.status_code == 200
        assert "not in a form this version of mnp-web can read" in response.text


class TestTheSummaryFollowsTheFiles:
    def test_a_recheck_while_the_server_runs_is_seen(self, stories, make_client) -> None:
        """The cache must not outlive the files it was read from: after a
        `validate` in a shell, the next view shows the new stamp."""
        path = single(stories)
        client = make_client()
        assert "Pass with warnings" in words(client.get("/"))
        assert "Pass with warnings" in words(client.get("/story/solo"))
        _revalidate_failing(path)
        for url in ("/", "/story/solo"):
            text = words(client.get(url))
            assert "Fail" in text and "Pass with warnings" not in text, url
        _edit_by_hand(path)
        later = (path / "bundle.json").stat().st_mtime + 3600
        os.utime(path / "script.json", (later, later))
        assert "was edited after its last validation" in words(client.get("/"))
        assert "was edited after its last validation" in words(client.get("/story/solo"))


class TestCommandsToCopy:
    @pytest.mark.parametrize(
        ("windows", "expected"),
        [(True, '"C:\\My Stories\\x"'), (False, "'C:\\My Stories\\x'")],
    )
    def test_a_path_is_one_argument(self, windows, expected) -> None:
        from mnp_web.views import shell_arg

        assert shell_arg("C:\\My Stories\\x", windows=windows) == expected

    def test_the_banners_quote_the_path(self, tmp_path, story_schema) -> None:
        from markupsafe import escape

        from mnp_web.views import shell_arg

        root = (tmp_path / "my stories").resolve()
        root.mkdir()
        path = single(root)
        _edit_by_hand(path)
        later = (path / "bundle.json").stat().st_mtime + 3600
        os.utime(path / "script.json", (later, later))
        (in_progress(root) / ".work" / "story_state.json").write_text("{not json", "utf-8")
        app = create_app(load_settings(stories_root=root, workspace=tmp_path / "ws"))
        app.state.story_cli = InProcessCLI(story_schema)
        client = TestClient(app, base_url=BASE)
        stale = client.get("/story/solo").text
        assert f"mnp-story validate {escape(shell_arg(path))}</code>" in stale
        unread = client.get("/story/running").text
        quoted = escape(shell_arg(root / "running"))
        assert f"mnp-story show {quoted} --what checkpoint" in unread


class TestTheViewsComeFromTheCLI:
    def test_show_answers_are_cached_until_the_file_changes(
        self, stories, make_client, story_schema
    ) -> None:
        path = single(stories)
        cli = InProcessCLI(story_schema)
        client = make_client(cli)
        client.get("/story/solo?section=blueprint")
        client.get("/story/solo?section=blueprint")
        assert cli.shows() == ["--what=bible"], "one process per view, not per visit"
        later = (path / "story_bible.json").stat().st_mtime + 60
        os.utime(path / "story_bible.json", (later, later))
        client.get("/story/solo?section=blueprint")
        assert cli.shows() == ["--what=bible", "--what=bible"]

    def test_the_outline_section_asks_for_outline_and_threads(
        self, stories, make_client, story_schema
    ) -> None:
        single(stories)
        cli = InProcessCLI(story_schema)
        make_client(cli).get("/story/solo?section=outline")
        assert sorted(cli.shows()) == ["--what=outline", "--what=threads"]

    def test_without_mnp_story_the_rest_still_reads(self, stories, make_client) -> None:
        """NFR20: bundles are files; only the story side's own views need it."""
        single(stories)
        client = make_client(MissingCLI())
        blueprint = page_text(client.get("/story/solo?section=blueprint"))
        assert "read through mnp-story, which is not installed" in blueprint
        for section in ("report", "transcript", "originality", "continuity"):
            assert client.get(f"/story/solo?section={section}").status_code == 200
        assert client.get("/").status_code == 200

    def test_a_blueprint_that_will_not_parse_is_reported_in_its_section(
        self, stories, make_client
    ) -> None:
        path = single(stories)
        (path / "story_bible.json").write_text("{broken", encoding="utf-8")
        response = make_client().get("/story/solo?section=cast")
        assert response.status_code == 200
        text = page_text(response)
        assert "mnp-story could not show the cast" in text
        assert "does not parse" in text
        assert str(stories) not in text, "the root is trimmed from the CLI's message"

    @pytest.mark.skipif(find_program("mnp-story") is None, reason="mnp-story is not installed")
    def test_the_installed_cli_answers_what_the_screen_reads(self, stories, tmp_path) -> None:
        """The real console script, as a real child process: the payload shape
        the templates consume is the one `show --json` prints."""
        single(stories)
        app = create_app(load_settings(stories_root=stories, workspace=tmp_path / "ws"))
        client = TestClient(app, base_url=BASE)
        for section, expected in (
            ("blueprint", "Each tick burns a memory"),
            ("cast", "Believes he deserves to be disposable"),
            ("outline", "What does the system actually want?"),
        ):
            text = page_text(client.get(f"/story/solo?section={section}"))
            assert expected in text, section
            assert "could not show" not in text


# -- paths ------------------------------------------------------------------------------------


class TestPaths:
    @pytest.fixture
    def outside(self, tmp_path) -> Path:
        return write_story_bundle(tmp_path / "outside")

    @pytest.mark.parametrize(
        "url",
        [
            "/story/..%2Foutside",
            "/story/..%2F..%2Fsecret",
            "/story/..%5Coutside",
            "/story/solo%2F..%2F..%2Foutside",
            "/story/C:%5CWindows",
            "/story/C:/Windows",
            "/story/%2Fetc%2Fpasswd",
            "/story/%5C%5Cserver%5Cshare",
            "/story/nope",
            "/story/.",
            "/story/solo/.work",
        ],
    )
    def test_anything_but_a_story_under_the_root_is_not_found(
        self, stories, make_client, outside, tmp_path, url
    ) -> None:
        single(stories)
        response = make_client().get(url)
        assert response.status_code == 404
        assert "No story here" in response.text
        assert str(tmp_path) not in response.text
        assert "secret" not in response.text and "passwd" not in response.text

    def test_the_policy_itself(self, stories, outside, tmp_path) -> None:
        single(stories)
        roots = Roots(stories, tmp_path / "ws")
        assert resolve_story_path(roots, "solo") == (stories / "solo").resolve()
        for raw in (
            "",
            ".",
            "..",
            "../outside",
            "solo/../../outside",
            str(outside),
            "C:outside",
            "solo\\..\\..\\outside",
            "solo\x00",
        ):
            assert resolve_story_path(roots, raw) is None, raw

    def test_a_link_out_of_the_root_is_listed_never_read(
        self, stories, make_client, outside
    ) -> None:
        link = stories / "linked"
        try:
            os.symlink(outside, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            if os.name != "nt":
                pytest.skip("cannot create a directory link here")
            import _winapi

            _winapi.CreateJunction(str(outside), str(link))
        client = make_client()
        text = page_text(client.get("/"))
        assert "link to a directory outside the stories root" in text
        assert 'href="/story/linked"' not in client.get("/").text
        assert client.get("/story/linked").status_code == 404


# -- escaping and read-only ------------------------------------------------------------------


class TestSafety:
    def test_story_text_is_escaped_everywhere(self, stories, make_client) -> None:
        hostile = '<script>alert("x")</script> & <b>bold</b>'
        path = single(stories, premise=hostile)
        (path / "transcript.txt").write_text(
            (path / "transcript.txt").read_text(encoding="utf-8")
            + "\n\n<img src=x onerror=alert(1)> and a stray &amp;\n",
            encoding="utf-8",
        )
        bible = json.loads((path / "story_bible.json").read_text(encoding="utf-8"))
        bible["hook"] = "<iframe src=//evil></iframe> hooked"
        (path / "story_bible.json").write_text(json.dumps(bible), encoding="utf-8")
        client = make_client()
        pages = [client.get("/").text] + [
            client.get(f"/story/solo?section={s}").text
            for s in ("report", "transcript", "blueprint")
        ]
        joined = "\n".join(pages)
        for raw in ('<script>alert("x")', "<b>bold</b>", "<img src=x", "<iframe"):
            assert raw not in joined, raw
        assert "&lt;script&gt;alert(&#34;x&#34;)&lt;/script&gt; &amp; &lt;b&gt;" in joined
        assert "&lt;img src=x onerror=alert(1)&gt; and a stray &amp;amp;" in joined
        assert "&lt;iframe src=//evil&gt;&lt;/iframe&gt; hooked" in joined

    def test_no_screen_writes_anything(self, stories, make_client, monkeypatch) -> None:
        single(stories)
        multi(stories)
        outline_only(stories, monkeypatch)
        in_progress(stories)
        malformed(stories)
        before = _snapshot(stories)
        client = make_client()
        urls = ["/"]
        for rel, parts in (
            ("solo", [None]),
            ("saga", [1, 2]),
            ("draft", [None]),
            ("running", [None]),
            ("broken", [None]),
        ):
            for part in parts:
                for section in SECTIONS:
                    query = f"?section={section}" + (f"&part={part}" if part else "")
                    urls.append(f"/story/{rel}{query}")
        urls.append("/story/saga/part_01")
        # The Edit screen's GETs are held to the same rule: only its POSTs write.
        for rel, parts in (
            ("solo", [None]),
            ("saga", [None, 1, 2]),
            ("draft", [None]),
            ("running", [None]),
            ("broken", [None]),
        ):
            for part in parts:
                urls.append(f"/story/{rel}/edit" + (f"?part={part}" if part else ""))
        urls += ["/story/saga/part_02/edit", "/story/solo/edit?saved=0001&cut=0002"]
        for url in urls:
            assert client.get(url).status_code in (200, 303), url
            client.get(url, headers={"HX-Request": "true", "HX-Target": "story-body"})
        assert _snapshot(stories) == before

    def test_secrets_in_bundle_text_are_never_rendered(self, stories, make_client) -> None:
        """PRD 12.6: the redaction every other surface applies reaches these
        pages too — a key pasted into a premise is on the Library, the Story
        header and, through the transcript, the reading column."""
        key = "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        path = single(stories, premise=f"A lamplighter story. {key}")
        with (path / "transcript.txt").open("a", encoding="utf-8") as out:
            out.write(f"\n\nThe ledger read {key} in a careful hand.\n")
        client = make_client()
        pages = [client.get("/").text] + [
            client.get(f"/story/solo?section={s}").text for s in ("report", "transcript")
        ]
        joined = "\n".join(pages)
        assert key not in joined
        assert "A lamplighter story. [REDACTED]" in joined
        assert "The ledger read [REDACTED] in a careful hand." in joined


def _link(target: Path, link: Path, *, directory: bool) -> None:
    """A symlink, or on Windows without the privilege a junction (directories
    only). Skips when neither can be made here."""
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError):
        if os.name != "nt" or not directory:
            pytest.skip("cannot create a link here")
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


class TestLinksInsideAStory:
    """A story under the root can still hold links out of it: a bundle comes
    as a tar or a git checkout, and both keep links. Nothing a link leads to
    outside the root is read."""

    def test_a_part_directory_that_links_out_is_not_read(
        self, stories, make_client, tmp_path
    ) -> None:
        import shutil

        outside = write_story_bundle(tmp_path / "outside", premise="OUTSIDE-PREMISE")
        (outside / "transcript.txt").write_text(
            "OUTSIDE\n=======\n\nOUTSIDE-TRANSCRIPT-TEXT\n", encoding="utf-8"
        )
        path = multi(stories, "evil")
        shutil.rmtree(path / "part_01")
        _link(outside, path / "part_01", directory=True)
        story = Library(stories).story(path)
        assert story.parts[0].bundle is None and story.parts[0].state == "unreadable"
        assert story.verdict is None, "the part that did not read is not summarised away"
        client = make_client()
        for url in ("/", "/story/evil?part=1&section=transcript", "/story/evil?part=1"):
            text = page_text(client.get(url))
            assert "OUTSIDE-TRANSCRIPT-TEXT" not in text, url
            assert "part_01/ is a link out of the stories root" in text, url
        assert str(tmp_path / "outside") not in client.get("/story/evil?part=1").text

    def test_a_file_that_links_out_is_not_read(
        self, stories, make_client, story_schema, tmp_path
    ) -> None:
        secret = tmp_path / "dotenv"
        secret.write_text("OUTSIDE-SECRET-VALUE\n", encoding="utf-8")
        path = single(stories)
        (path / "transcript.txt").unlink()
        _link(secret, path / "transcript.txt", directory=False)
        (path / "story_bible.json").unlink()
        _link(secret, path / "story_bible.json", directory=False)
        cli = InProcessCLI(story_schema)
        client = make_client(cli)
        response = client.get("/story/solo?section=transcript")
        assert response.status_code == 200
        text = page_text(response)
        assert "OUTSIDE-SECRET-VALUE" not in text
        assert "transcript.txt is a link out of the stories root" in text
        blueprint = client.get("/story/solo?section=blueprint").text
        assert 'title="story_bible.json is a link out of the stories root.">Blueprint' in (
            blueprint
        )
        assert "OUTSIDE-SECRET-VALUE" not in blueprint
        assert cli.shows() == [], "mnp-story is never asked to read it either"


def _snapshot(root: Path) -> dict:
    """Every file and directory: mtime, size and content. A directory's mtime
    moves when anything is created or removed in it, even briefly."""
    out = {}
    for path in sorted([root, *root.rglob("*")]):
        stat = path.stat()
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        out[str(path)] = (path.is_dir(), stat.st_mtime_ns, stat.st_size, digest)
    return out


class TestTheCastShowsEveryLook:
    """PRD 8.3: the cast card shows each look after the blueprint's, as `show
    --what cast --json` reports it from the bundle's `script.json`."""

    def test_a_later_look_is_on_the_cast_card(self, stories, make_client) -> None:
        from tests.test_appearance_variants import SCAR, TestARunIntroducesThem
        from tests.test_runner import make_plan

        from mnp_story.bundle import write_story

        _, result = TestARunIntroducesThem()._run()
        write_story(
            stories / "looks",
            result,
            make_plan(),
            premise="premise of the looks story",
            generator="mnp-story test",
            models={"chapter": "m"},
        )
        response = make_client().get("/story/looks?section=cast")
        assert response.status_code == 200
        text = words(response)
        assert "v1 from ch_01 — the blueprint's look" in text
        assert f"v2 from ch_01 — {SCAR}:" in text

    def test_a_cast_with_one_look_each_shows_none(self, stories, make_client) -> None:
        single(stories)
        response = make_client().get("/story/solo?section=cast")
        assert response.status_code == 200
        assert "Later looks" not in response.text


class TestSettingsScreen:
    """The environment panel is a screen of its own, `/settings`, the tab after
    Produce — not a section of the Library."""

    def test_the_tab_follows_outputs_on_every_screen(self, make_client) -> None:
        client = make_client()
        for url in ("/", "/new", "/runs", "/presets", "/produce", "/outputs", "/settings"):
            page = client.get(url).text
            nav = re.search(r'<nav aria-label="Screens">(.*?)</nav>', page, re.S)
            links = re.findall(r'<a href="([^"]+)"', nav.group(1))
            assert links[links.index("/produce") :] == ["/produce", "/outputs", "/settings"], url

    def test_it_is_marked_current_only_on_its_own_page(self, make_client) -> None:
        client = make_client()
        current = '<a href="/settings" aria-current="page">Settings</a>'
        assert current in client.get("/settings").text
        assert '<a href="/settings">Settings</a>' in client.get("/").text

    def test_it_writes_nothing(self, make_client, stories) -> None:
        write_story_bundle(stories / "solo")
        before = _snapshot(stories)
        assert make_client().get("/settings").status_code == 200
        assert _snapshot(stories) == before
