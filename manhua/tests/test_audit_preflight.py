"""`audit --dry-run`, the audit's confirmation, and its heartbeat. PRD 12.7, NFR18.

The audit was the one paid command with no pre-flight, so a supervisor could
neither price one for a review page nor start one without taking it on
trust; and it was the one that went silent, a minute or more a chapter, with
no heartbeat. Now it is priced free under `--dry-run`, asks before it spends
(refusing with nobody at a terminal unless `--yes`), and beats.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from tests.test_cli_json import CLEAN, Queued, inject
from typer.testing import CliRunner

from mnp_core.infra.logs import enable_events
from mnp_story import heartbeat as hb_module
from mnp_story.cli import AUDIT_PREFLIGHT_CHECKS, app
from mnp_story.estimate import MEASURED_USD

cli = CliRunner()


@pytest.fixture(autouse=True)
def _events_off():
    yield
    enable_events(False)


def tree(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def dry(bundle: Path, *flags: str) -> dict:
    result = cli.invoke(app, ["audit", str(bundle), "--dry-run", "--json", *flags])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


class TestTheDryRun:
    def test_it_prices_the_chapters_and_spends_nothing(self, story_bundle, monkeypatch) -> None:
        provider = Queued(CLEAN)
        inject(monkeypatch, provider)
        before = tree(story_bundle)
        body = dry(story_bundle)
        assert provider.calls == 0
        assert tree(story_bundle) == before, "and writes nothing"
        assert (body["command"], body["dry_run"]) == ("audit", True)
        assert body["chapters"] == ["ch_01", "ch_02"] and body["skipped"] == []
        high = body["estimate"]["high"]
        assert high["calls"] == 2
        assert high["usd"] == pytest.approx(2 * MEASURED_USD["audit"])
        assert body["estimate"]["scope"]["chapters_priced"] == 2
        assert body["confirmation"] == {
            "required": True,
            "usd": high["usd"],
            "calls": 2,
            "reason": None,
        }
        assert body["writes"] == [] and body["removes"] == [] and body["resume"] is False
        assert body["gates"]["verdict"] in ("pass", "pass_with_warnings", "fail")
        assert body["checks"] == list(AUDIT_PREFLIGHT_CHECKS)
        assert body["not_checked"] == []

    def test_chapters_narrow_what_is_priced(self, story_bundle, monkeypatch) -> None:
        inject(monkeypatch, Queued(CLEAN))
        body = dry(story_bundle, "--chapters", "ch_02")
        assert body["chapters"] == ["ch_02"]
        assert body["estimate"]["high"]["calls"] == 1

    def test_the_ceiling_is_compared_with_the_price(self, story_bundle, monkeypatch) -> None:
        inject(monkeypatch, Queued(CLEAN))
        assert dry(story_bundle, "--max-cost", "0.30")["ceiling"]["projection"] == "over"
        assert dry(story_bundle, "--max-cost", "5")["ceiling"] == {
            "max_cost": 5.0,
            "projection": "under",
            "compared_with": "high",
            "spent_usd": 0.0,
            "assumed_usd": 0.0,
        }

    def test_what_the_audit_refuses_it_refuses_for_free(
        self, story_bundle, monkeypatch
    ) -> None:
        provider = Queued(CLEAN)
        inject(monkeypatch, provider)
        (story_bundle / "continuity.json").unlink()
        result = cli.invoke(app, ["audit", str(story_bundle), "--dry-run", "--json"])
        assert result.exit_code == 12
        assert "continuity.json" in json.loads(result.stdout)["detail"]
        unknown = cli.invoke(
            app, ["audit", str(story_bundle), "--chapters", "ch_09", "--dry-run", "--json"]
        )
        assert unknown.exit_code == 12
        assert provider.calls == 0

    def test_the_human_rendering_says_the_same(self, story_bundle, monkeypatch) -> None:
        inject(monkeypatch, Queued(CLEAN))
        result = cli.invoke(app, ["audit", str(story_bundle), "--dry-run"])
        out = " ".join(result.output.split())
        assert result.exit_code == 0
        assert "DRY RUN" in out and "ch_01, ch_02" in out
        assert "asks for $0.56" in out and "writes nothing" in out

    def test_it_is_described_as_paid_and_free_under_its_dry_run(self) -> None:
        doc = json.loads(cli.invoke(app, ["schema", "--json"]).stdout)
        spec = next(c for c in doc["commands"] if c["name"] == "audit")
        assert spec["cost"] == "paid, free under --dry-run"
        assert {"dry_run", "yes"} <= {p["name"] for p in spec["params"]}


class TestTheRunAsks:
    def test_with_no_terminal_it_needs_yes(self, story_bundle, monkeypatch) -> None:
        provider = Queued(CLEAN)
        inject(monkeypatch, provider)
        result = cli.invoke(app, ["audit", str(story_bundle), "--json"])
        assert result.exit_code == 2
        assert "--yes" in json.loads(result.stdout)["detail"]
        assert provider.calls == 0

    def test_at_a_terminal_a_no_spends_nothing(self, story_bundle, monkeypatch) -> None:
        import typer

        provider = Queued(CLEAN)
        inject(monkeypatch, provider)
        monkeypatch.setattr("mnp_story.cli._interactive", lambda: True)
        monkeypatch.setattr(typer, "confirm", lambda *a, **k: False)
        result = cli.invoke(app, ["audit", str(story_bundle)])
        assert result.exit_code == 0
        assert "About to spend roughly $0.56" in result.output
        assert "nothing spent" in result.output
        assert provider.calls == 0

    def test_with_yes_it_runs(self, story_bundle, monkeypatch) -> None:
        provider = Queued(CLEAN)
        inject(monkeypatch, provider)
        result = cli.invoke(app, ["audit", str(story_bundle), "--json", "--yes"])
        assert result.exit_code == 0, result.output
        assert provider.calls == 2


class Slow(Queued):
    def complete_json(self, **kwargs):
        time.sleep(0.08)
        return super().complete_json(**kwargs)


class TestTheHeartbeat:
    def test_it_beats_between_its_start_and_its_finish(self, story_bundle, monkeypatch) -> None:
        monkeypatch.setattr(hb_module, "HEARTBEAT_S", 0.02)
        inject(monkeypatch, Slow(CLEAN))
        result = cli.invoke(app, ["audit", str(story_bundle), "--yes", "--log-json"])
        assert result.exit_code == 0, result.output
        stream = [json.loads(line) for line in result.stderr.splitlines() if line.strip()]
        kinds = [e.get("event") for e in stream]
        beats = [i for i, k in enumerate(kinds) if k == "heartbeat"]
        assert beats, "no heartbeat at all"
        assert kinds.index("run.start") < beats[0]
        assert beats[-1] < kinds.index("run.finish")
        audit_beats = [stream[i] for i in beats if stream[i]["stage"] == "audit"]
        assert audit_beats and all(b["chapter_id"].startswith("ch_") for b in audit_beats)
        assert {"spent_usd", "in_call", "projected_finish"} <= set(audit_beats[0])
        assert stream[kinds.index("run.start")]["estimate_usd"] == pytest.approx(0.56)

    def test_a_dry_run_has_none(self, story_bundle, monkeypatch) -> None:
        monkeypatch.setattr(hb_module, "HEARTBEAT_S", 0.001)
        inject(monkeypatch, Slow(CLEAN))
        result = cli.invoke(app, ["audit", str(story_bundle), "--dry-run", "--log-json"])
        assert result.exit_code == 0
        assert "heartbeat" not in result.stderr


class TestItSaysWhyItExitsAsItDoes:
    """An audit that finds a contradiction exits 11, and one its ceiling
    stopped exits 9 — its ordinary answers. It said neither in words, as
    `generate` and `regen-chapter` do, so a supervisor read "mnp-story exited
    11 without saying why" beside the audit's own report."""

    def _stream(self, result) -> list[dict]:
        return [json.loads(line) for line in result.stderr.splitlines() if line.strip()]

    def test_a_contradiction_is_said_after_the_outcome(self, story_bundle, monkeypatch) -> None:
        from tests.test_cli_json import DIRTY

        inject(monkeypatch, Queued(DIRTY, CLEAN))
        result = cli.invoke(app, ["audit", str(story_bundle), "--yes", "--log-json"])
        assert result.exit_code == 11
        stream = self._stream(result)
        finish = next(i for i, e in enumerate(stream) if e.get("event") == "run.finish")
        (said,) = [e for e in stream[finish:] if e.get("level") == "ERROR"]
        assert said["message"].startswith(
            "StoryStructureError: the audit found 1 contradiction"
        )
        assert said["exit_code"] == 11

    def test_a_ceiling_stop_is_said_too(self, story_bundle, monkeypatch) -> None:
        inject(monkeypatch, Queued(CLEAN))
        result = cli.invoke(
            app, ["audit", str(story_bundle), "--yes", "--log-json", "--max-cost", "0.005"]
        )
        assert result.exit_code == 9, result.output
        said = [e for e in self._stream(result) if e.get("level") == "ERROR"]
        assert said and said[-1]["message"].startswith(
            "BudgetExceededError: the audit stopped at the $0.01 ceiling"
        )
        assert "ch_02" in said[-1]["message"]

    def test_a_clean_audit_says_nothing_of_the_kind(self, story_bundle, monkeypatch) -> None:
        inject(monkeypatch, Queued(CLEAN))
        result = cli.invoke(app, ["audit", str(story_bundle), "--yes", "--log-json"])
        assert result.exit_code == 0
        assert not [e for e in self._stream(result) if e.get("level") == "ERROR"]
