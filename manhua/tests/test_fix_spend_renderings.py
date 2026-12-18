"""The console says what the JSON says. CLAUDE.md: "A new report needs both
renderings or it needs neither".

- `regen-chapter`'s closing line printed the story's reported spend while
  `run.finish` carried `story_assumed_usd` beside it.
- The heartbeat's console line said "$X spent" while its event carried
  `assumed_usd`.
- The price's `workers` line said "a reconciliation audit per arc after the
  first is in the figures" under `--no-audit`, where the figures price none.
- The plain error line escaped its detail as Rich markup, which doubles a
  trailing backslash: "there is no folder at stories\\x\\" read "...x\\\\".

All offline.
"""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest
from rich.console import Console
from typer.testing import CliRunner

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.logs import enable_events
from mnp_story import cli
from mnp_story.cli import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _events_off():
    yield
    enable_events(False)


def capture(monkeypatch, name: str = "console") -> io.StringIO:
    buffer = io.StringIO()
    monkeypatch.setattr(
        cli, name, Console(file=buffer, width=400, color_system=None, highlight=False)
    )
    return buffer


def said(buffer: io.StringIO) -> str:
    return " ".join(buffer.getvalue().split())


# ---------------------------------------------------------------------------
# regen-chapter's closing line
# ---------------------------------------------------------------------------


def discarded(story_costs: CostTracker):
    """A regeneration the runner discarded: everything `_report_regen` and
    `_regen_json` read of one, and nothing more."""
    chapter = SimpleNamespace(
        scenes=[SimpleNamespace(scene_id="0001")], word_count=900, title="The Stair"
    )
    done = SimpleNamespace(
        old=chapter,
        new=chapter,
        chapter_id="ch_02",
        kept=False,
        reason="it added a contradiction",
        closures=[],
        warnings=[],
        skipped=[],
        report_after=None,
    )
    target = SimpleNamespace(
        folder="stories/x/part_01", root="stories/x", part=1, parts=2, chapter_id="ch_02"
    )
    return SimpleNamespace(
        done=done,
        target=target,
        verdict="pass",
        not_checked=[],
        later=[],
        rekeyed_images=[],
        redrawn=[],
        carried_changed=[],
        story_costs=story_costs,
    )


class TestTheRegenerationsLine:
    def test_it_says_what_the_story_assumes(self, monkeypatch) -> None:
        story = CostTracker(assume=lambda stage: 1.45)
        story.total_usd = 12.0
        story.add_failure(None, stage="chapter")
        outcome = discarded(story)
        out = capture(monkeypatch)
        cli._report_regen(outcome, CostTracker())
        assert cli._regen_json(outcome, CostTracker())["story_assumed_usd"] == 1.45
        assert "(the story: $12.00 (+$1.45 assumed))" in said(out)

    def test_nothing_assumed_says_nothing(self, monkeypatch) -> None:
        story = CostTracker()
        story.total_usd = 12.0
        out = capture(monkeypatch)
        cli._report_regen(discarded(story), CostTracker())
        assert "(the story: $12.00)" in said(out)
        assert "assumed" not in said(out)


# ---------------------------------------------------------------------------
# The heartbeat
# ---------------------------------------------------------------------------


class TestTheHeartbeatsLine:
    def fields(self, **kw) -> dict:
        return {
            "stage": "chapter",
            "detail": "ch_02",
            "in_call": True,
            "call_s": 42,
            "spent_usd": 2.31,
            **kw,
        }

    def test_it_says_what_is_assumed(self, monkeypatch) -> None:
        out = capture(monkeypatch)
        cli._heartbeat_say("beat", self.fields(assumed_usd=1.45))
        assert "$2.31 spent (+$1.45 assumed)" in said(out)

    def test_nothing_assumed_says_nothing(self, monkeypatch) -> None:
        out = capture(monkeypatch)
        cli._heartbeat_say("beat", self.fields(assumed_usd=0.0))
        assert "$2.31 spent" in said(out) and "assumed" not in said(out)


# ---------------------------------------------------------------------------
# The workers line of the price
# ---------------------------------------------------------------------------


def estimate(*flags: str):
    return runner.invoke(app, ["estimate", "--duration", "3h", *flags])


def reconcile_calls(*flags: str) -> int:
    result = estimate(*flags, "--json")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    lines = payload["estimate"]["high"]["lines"]
    return sum(line["calls"] for line in lines if line["pass"] == "reconcile")


class TestTheWorkersLine:
    def test_it_prices_reconciliation_when_the_figures_do(self) -> None:
        assert reconcile_calls("--chapter-workers", "2") > 0
        result = estimate("--chapter-workers", "2")
        assert result.exit_code == 0, result.output
        line = " ".join(result.output.split())
        assert "a reconciliation audit per arc after the first is in the figures" in line

    def test_under_no_audit_it_says_none(self) -> None:
        assert reconcile_calls("--chapter-workers", "2", "--no-audit") == 0
        result = estimate("--chapter-workers", "2", "--no-audit")
        assert result.exit_code == 0, result.output
        line = " ".join(result.output.split())
        assert "is in the figures" not in line
        assert "no reconciliation audit, the consistency audit being off" in line


# ---------------------------------------------------------------------------
# The plain error line
# ---------------------------------------------------------------------------


class TestThePlainErrorLine:
    @pytest.fixture
    def plain(self, monkeypatch) -> io.StringIO:
        monkeypatch.setattr(cli._MODE, "as_json", False)
        monkeypatch.setattr(cli._MODE, "log_json", False)
        monkeypatch.setattr(cli._MODE, "costs", None)
        return capture(monkeypatch, "err")

    def test_a_trailing_backslash_is_printed_once(self, plain) -> None:
        cli._report_error("BundleError", "BundleError", "there is no folder at stories\\x\\", 2)
        assert plain.getvalue().rstrip("\n") == (
            "BundleError: there is no folder at stories\\x\\"
        )

    def test_brackets_survive_and_a_secret_is_still_redacted(self, plain, monkeypatch) -> None:
        secret = "sk-ant-api03-" + "Q" * 40
        monkeypatch.setenv("ANTHROPIC_API_KEY", secret)
        cli._report_error(
            "ProviderError", "ProviderError", f"[bold]part_[01][/] said {secret}", 4
        )
        line = plain.getvalue()
        assert "[bold]part_[01][/] said" in line
        assert secret not in line
