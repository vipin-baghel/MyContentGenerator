"""`outline --dry-run`: the free pre-flight for the web's first paid action. PRD 12.6, 12.7.

A browser starts an outline before anything else, and every paid run there
is reviewed before it is confirmed. `generate` had a pre-flight that ran its
guards and priced the run; `outline` had none, so the review page for the
cheapest, most frequent run would have had no price, no checks and no list
of what it writes — or would have had to compute them itself.

Offline: the provider is a stub that fails the test if anything calls it.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from mnp_story.cli import OUTLINE_FILES, REPORT_SCHEMA, app
from mnp_story.estimate import estimate_outline

runner = CliRunner()
PREMISE = "a lamplighter who can relight dead stars, one memory at a time"


class NeverCalled:
    name = "stub"

    def complete_json(self, **kw):
        raise AssertionError("a dry run made a paid call")


@pytest.fixture(autouse=True)
def provider(monkeypatch):
    stub = NeverCalled()
    monkeypatch.setattr("mnp_story.cli.get_provider", lambda name, **kw: stub)
    return stub


@pytest.fixture
def names(tmp_path):
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def preflight(tmp_path, *flags, premise: str = PREMISE, json_out: bool = True):
    argv = ["outline", "-p", premise, "-o", str(tmp_path / "o"), "--dry-run", *flags]
    return runner.invoke(app, [*argv, "--json"] if json_out else argv)


def payload(tmp_path, *flags) -> dict:
    result = preflight(tmp_path, *flags)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


class TestThePayload:
    def test_stdout_is_one_object_and_nothing_is_written(self, tmp_path, names) -> None:
        body = payload(tmp_path, "--protected-names", names)
        assert body["schema_version"] == REPORT_SCHEMA
        assert (body["dry_run"], body["command"], body["exit_code"]) == (True, "outline", 0)
        assert not (tmp_path / "o").exists()

    def test_it_is_shaped_like_generates(self, tmp_path, names) -> None:
        """One pre-flight shape, so a review page reads either command's."""
        outline = payload(tmp_path, "--protected-names", names)
        result = runner.invoke(
            app,
            [
                "generate",
                "-p",
                PREMISE,
                "-o",
                str(tmp_path / "g"),
                "--protected-names",
                names,
                "--dry-run",
                "--json",
            ],
        )
        generate = json.loads(result.stdout)
        assert generate["command"] == "generate"
        assert set(generate) - set(outline) == set()
        assert set(outline["estimate"]) == set(generate["estimate"])
        assert set(outline["ceiling"]) == set(generate["ceiling"])
        assert outline["plan"] == generate["plan"]

    def test_the_price_is_the_outline_estimate(self, tmp_path, names) -> None:
        body = payload(tmp_path, "--protected-names", names, "--arcs", "5-8")
        expected = estimate_outline("claude_cli")
        estimate = body["estimate"]
        assert estimate["low"]["usd"] == estimate["high"]["usd"] == round(expected.usd, 2)
        assert estimate["high"]["calls"] == expected.calls == 3
        assert (estimate["low"]["arcs"], estimate["high"]["arcs"]) == (5, 8)
        assert [line["pass"] for line in estimate["high"]["lines"]] == [
            "bible",
            "originality",
            "outline",
        ]
        assert estimate["confirmation_uses"] == "high"
        assert estimate["measured"] is True
        assert estimate["scope"]["chapters_priced"] == 0

    def test_skipping_the_originality_audit_lowers_it(self, tmp_path, names) -> None:
        full = payload(tmp_path, "--protected-names", names)["estimate"]
        lighter = payload(tmp_path, "--protected-names", names, "--no-originality-audit")[
            "estimate"
        ]
        assert lighter["high"]["usd"] < full["high"]["usd"]
        assert lighter["scope"]["originality_audit"] is False

    def test_another_model_is_marked_unmeasured(self, tmp_path, names) -> None:
        body = payload(tmp_path, "--protected-names", names, "--model", "claude-sonnet-5")
        estimate = body["estimate"]
        assert estimate["measured"] is False
        # `--model` is the blueprint's and the outline's; the audit keeps its
        # own, so there is no one model to name.
        assert estimate["models"]["bible"] == estimate["models"]["outline"] == "claude-sonnet-5"
        assert estimate["model"] is None
        both = payload(
            tmp_path,
            "--protected-names",
            names,
            "--model",
            "claude-sonnet-5",
            "--audit-model",
            "claude-sonnet-5",
        )
        assert both["estimate"]["model"] == "claude-sonnet-5"

    def test_what_it_writes_and_what_that_replaces(self, tmp_path, names) -> None:
        """`outline` has no collision guard, so the pre-flight says what goes."""
        body = payload(tmp_path, "--protected-names", names)
        # The bundle files, and the checkpoint `generate --resume` continues.
        assert [p.rsplit("\\", 1)[-1].rsplit("/", 1)[-1] for p in body["writes"]] == [
            *OUTLINE_FILES,
            "story_state.json",
        ]
        assert body["replaces"] == []
        assert body["checkpoint_replaced"] is False
        (tmp_path / "o").mkdir()
        (tmp_path / "o" / "outline.json").write_text("{}", encoding="utf-8")
        again = payload(tmp_path, "--protected-names", names)
        assert again["replaces"] == [str(tmp_path / "o" / "outline.json")]
        # A run's checkpoint there is one it starts over on.
        (tmp_path / "o" / ".work").mkdir()
        (tmp_path / "o" / ".work" / "story_state.json").write_text("{}", encoding="utf-8")
        over = payload(tmp_path, "--protected-names", names)
        assert over["replaces"][-1] == str(tmp_path / "o" / ".work" / "story_state.json")
        assert over["checkpoint_replaced"] is True
        assert over["removes"] == []
        # Changed on purpose: `outline` asks, as every paid command does, and
        # with no terminal spends nothing without `--yes`.
        assert over["confirmation"]["required"] is True
        assert over["confirmation"]["usd"] == over["estimate"]["high"]["usd"]

    def test_no_prose_means_no_repair_budget(self, tmp_path, names) -> None:
        assert payload(tmp_path, "--protected-names", names)["repairs"] is None

    def test_the_ceiling_is_compared_with_the_price(self, tmp_path, names) -> None:
        under = payload(tmp_path, "--protected-names", names, "--max-cost", "5")
        assert under["ceiling"] == {
            "max_cost": 5.0,
            "projection": "under",
            "compared_with": "high",
            "spent_usd": 0.0,
            "assumed_usd": 0.0,
        }
        over = payload(tmp_path, "--protected-names", names, "--max-cost", "0.1")
        assert over["ceiling"]["projection"] == "over"
        assert payload(tmp_path, "--protected-names", names)["ceiling"]["max_cost"] is None

    def test_a_guard_that_did_not_run_is_not_listed_as_passed(self, tmp_path) -> None:
        body = payload(tmp_path, "--no-name-gate")
        assert body["not_checked"] == ["protected names"]
        assert "protected names" not in body["checks"]
        assert "premise guard" in body["checks"]


class TestTheSameGuardsTheRunHas:
    """What `outline` would refuse before spending, the dry run refuses."""

    def test_a_refused_provider(self, tmp_path, names, refused_backend) -> None:
        result = preflight(tmp_path, "--protected-names", names, "--provider", "anthropic")
        assert result.exit_code == 2
        assert json.loads(result.stdout)["detail"] == refused_backend

    def test_the_anthropic_provider_is_accepted(self, tmp_path, names) -> None:
        result = preflight(tmp_path, "--protected-names", names, "--provider", "anthropic")
        assert result.exit_code == 0, result.output

    def test_a_bad_arc_range(self, tmp_path, names) -> None:
        result = preflight(tmp_path, "--protected-names", names, "--arcs", "five")
        assert result.exit_code == 2
        assert json.loads(result.stdout)["error"] == "UsageError"

    def test_no_premise(self, tmp_path, names) -> None:
        result = preflight(tmp_path, "--protected-names", names, premise="")
        assert result.exit_code == 2
        assert "premise" in json.loads(result.stdout)["detail"]

    def test_no_protected_names_list(self, tmp_path) -> None:
        missing = tmp_path / "nowhere.txt"
        result = preflight(tmp_path, "--protected-names", str(missing))
        assert result.exit_code == 2
        assert json.loads(result.stdout)["error"] == "ConfigError"

    def test_the_premise_guard_runs_for_free(self, tmp_path) -> None:
        """It normally runs inside the bible pass, the first paid call."""
        guarded = tmp_path / "guarded.txt"
        guarded.write_text("title: Some Published Series\n", encoding="utf-8")
        result = preflight(
            tmp_path,
            "--protected-names",
            str(guarded),
            premise="a recap of a popular published series",
        )
        assert result.exit_code == 2
        assert json.loads(result.stdout)["exit_code"] == 2

    def test_a_bad_duration(self, tmp_path, names) -> None:
        result = preflight(tmp_path, "--protected-names", names, "--duration", "abc")
        assert result.exit_code == 2
        assert "duration" in json.loads(result.stdout)["detail"]


class TestTheHumanRendering:
    def test_it_carries_the_same_facts(self, tmp_path) -> None:
        (tmp_path / "o").mkdir()
        (tmp_path / "o" / "story_bible.json").write_text("{}", encoding="utf-8")
        result = preflight(tmp_path, "--no-name-gate", "--max-cost", "5", json_out=False)
        assert result.exit_code == 0, result.output
        text = " ".join(result.output.split())
        assert "DRY RUN nothing was generated and nothing spent" in text
        assert "$0.58" in text
        assert "premise guard: passed" in text
        assert "not run protected names" in text
        assert "replaces story_bible.json" in text
        assert "projection is under" in text
        assert "claude_cli" in text
        assert not (tmp_path / "o" / "outline.json").exists()


class TestTheSchemaSaysSo:
    def test_outline_is_free_under_dry_run(self) -> None:
        doc = json.loads(runner.invoke(app, ["schema", "--json"]).stdout)
        outline = next(c for c in doc["commands"] if c["name"] == "outline")
        assert outline["cost"] == "paid, free under --dry-run"
        assert any(p["name"] == "dry_run" for p in outline["params"])
