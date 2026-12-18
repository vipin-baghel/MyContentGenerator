"""A run never writes over a checkpoint it does not own before it has its own
(money-1, regressions-4).

`StoryRunner._save_spend` runs when a call fails and on the way out of any
stop. Until a fresh run's first checkpoint it wrote a spend-only one over
whatever `.work/story_state.json` held: an interrupted run's paid chapters,
or an outline's reviewed blueprint. A restart that forgot `--resume` then
lost them to its first failed call, or to the Ctrl-C of an operator who had
just noticed. `outline` did the same from its `except BaseException`.

And the prompt never said a checkpoint would be replaced: it does now, and
a fresh run over one holding paid chapters is refused where nobody can say
yes to that.
"""

from __future__ import annotations

import pytest
from tests.test_failed_spend_checkpoint import FailsOn
from tests.test_parts import provider as parts_provider
from tests.test_parts import run as parts_run
from tests.test_resume_scope import STORY, generate, outline, state_of

from mnp_core.infra.errors import ProviderError
from mnp_story.state import StoryState


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


class Interrupts(FailsOn):
    """Ctrl-C during the first call of `stage`."""

    def __init__(self, stage: str) -> None:
        super().__init__(stage=stage, error=None)

    def complete_json(self, *, system, user, schema, model, **kw):
        if self._classify(system, schema) == self.stage:
            raise KeyboardInterrupt
        return super().complete_json(system=system, user=user, schema=schema, model=model, **kw)


def interrupted_run(tmp_path, names, monkeypatch):
    """A confirmed run stopped with two paid chapters in its checkpoint."""
    out = tmp_path / "story"
    result = generate(monkeypatch, FailsOn(stage="prose", nth=3), out, names, "--yes")
    assert result.exit_code == 4, result.output
    assert len(state_of(out).chapters) == 2
    return out


def checkpoint_bytes(out) -> bytes:
    return (out / ".work" / "story_state.json").read_bytes()


class TestTheRunner:
    @pytest.mark.parametrize("error", [ProviderError, KeyboardInterrupt])
    def test_a_fresh_run_failing_first_leaves_it_byte_for_byte(self, tmp_path, error) -> None:
        path = tmp_path / ".work" / "story_state.json"
        parts_run(state_path=path, through_part=1)
        before = path.read_bytes()
        assert len(StoryState.model_validate_json(before).chapters) == 2

        failing = (
            Interrupts("bible")
            if error is KeyboardInterrupt
            else FailsOn(stage="bible", cost=None)
        )
        with pytest.raises(error):
            parts_run(state_path=path, provider=failing)
        assert path.read_bytes() == before

    def test_once_it_has_its_own_it_replaces_it_as_before(self, tmp_path) -> None:
        """A restart is allowed, and said: replaced at its first checkpoint."""
        path = tmp_path / ".work" / "story_state.json"
        parts_run(state_path=path, through_part=1)
        with pytest.raises(ProviderError):
            parts_run(state_path=path, provider=FailsOn(stage="outline", cost=0.2))
        state = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert state.chapters == [] and state.bible is not None
        assert state.costs["total_usd"] >= 0.2, "and its failed call is on its record"


class TestTheCommand:
    def test_a_restart_whose_first_call_fails_keeps_the_chapters(
        self, tmp_path, names, monkeypatch
    ) -> None:
        out = interrupted_run(tmp_path, names, monkeypatch)
        before = checkpoint_bytes(out)
        result = generate(monkeypatch, FailsOn(stage="bible", cost=None), out, names, "--yes")
        assert result.exit_code == 4, result.output
        assert checkpoint_bytes(out) == before
        again = generate(monkeypatch, parts_provider(), out, names, "--resume")
        assert again.exit_code in (0, 11), again.output

    def test_ctrl_c_in_the_first_call_keeps_them(self, tmp_path, names, monkeypatch) -> None:
        out = interrupted_run(tmp_path, names, monkeypatch)
        before = checkpoint_bytes(out)
        result = generate(monkeypatch, Interrupts("bible"), out, names, "--yes")
        assert result.exit_code == 130, result.output
        assert checkpoint_bytes(out) == before

    def test_unattended_it_is_refused_and_says_why(self, tmp_path, names, monkeypatch) -> None:
        out = interrupted_run(tmp_path, names, monkeypatch)
        before = checkpoint_bytes(out)
        provider = parts_provider()
        result = generate(monkeypatch, provider, out, names)
        assert result.exit_code == 2, result.output
        said = " ".join(result.output.split())
        assert "holds 2 paid chapter(s)" in said
        assert "--resume continues it instead" in said
        assert provider.calls == []
        assert checkpoint_bytes(out) == before

    def test_the_dry_run_counts_them(self, tmp_path, names, monkeypatch) -> None:
        import json

        out = interrupted_run(tmp_path, names, monkeypatch)
        result = generate(monkeypatch, parts_provider(), out, names, "--dry-run", "--json")
        body = json.loads(result.stdout)
        assert body["checkpoint_replaced"] is True
        assert body["checkpoint_replaced_chapters"] == 2

    def test_an_outlines_checkpoint_is_said_but_not_refused(
        self, tmp_path, names, monkeypatch
    ) -> None:
        """No chapters in it: the prompt says it is replaced and goes on.
        Answered at a terminal: with none, every new run needs `--yes`."""
        import typer

        out = tmp_path / "story"
        assert outline(monkeypatch, parts_provider(), out, names).exit_code == 0
        provider = parts_provider()
        monkeypatch.setattr("mnp_story.cli._interactive", lambda: True)
        monkeypatch.setattr(typer, "confirm", lambda *a, **k: True)
        result = generate(monkeypatch, provider, out, names)
        assert result.exit_code in (0, 11), result.output
        assert "starts over on the checkpoint" in " ".join(result.output.split())


class TestTheOutline:
    def test_one_stopped_early_leaves_a_runs_checkpoint_alone(
        self, tmp_path, names, monkeypatch
    ) -> None:
        """A confirmed run holding the blueprint, the arc outline and every
        chapter plan, and an outline into the same folder interrupted on its
        first call."""
        out = tmp_path / "story"
        stopped = FailsOn(stage="prose", nth=1)
        assert generate(monkeypatch, stopped, out, names, "--yes").exit_code == 4
        held = state_of(out)
        assert held.bible is not None and held.plans and not held.chapters
        before = checkpoint_bytes(out)
        result = outline(monkeypatch, Interrupts("bible"), out, names)
        assert result.exit_code == 130, result.output
        assert checkpoint_bytes(out) == before

    def test_a_billed_failure_does_not_replace_it_either(
        self, tmp_path, names, monkeypatch
    ) -> None:
        out = tmp_path / "story"
        assert generate(monkeypatch, FailsOn(stage="prose"), out, names, "--yes").exit_code == 4
        before = checkpoint_bytes(out)
        result = outline(monkeypatch, FailsOn(stage="bible", cost=0.3), out, names)
        assert result.exit_code == 4, result.output
        assert checkpoint_bytes(out) == before

    def test_into_an_empty_folder_its_spend_is_still_kept(
        self, tmp_path, names, monkeypatch
    ) -> None:
        out = tmp_path / "story"
        result = outline(monkeypatch, FailsOn(stage="bible", cost=0.3), out, names)
        assert result.exit_code == 4, result.output
        assert state_of(out).costs["total_usd"] >= 0.3


def test_story_flags_are_the_shared_ones() -> None:
    assert "--parts" in STORY
