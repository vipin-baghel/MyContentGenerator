"""Without `outline.json`, thread closure is not checked — never failed.

The registry in the outline is what a story promised the viewer, and by
which arc. A bundle copied without it used to have every thread in its
record counted as promised and due: a question the prose raised in passing,
or one a later part answers, failed the bundle (exit 11), while CLAUDE.md and
PRD 6.8 list an absent `outline.json` as missing evidence that only degrades
`pass` to `pass_with_warnings`. A gate that cannot tell what is owed has not
checked it.
"""

from __future__ import annotations

import json

from tests.test_gate_semantics import LENIENT, bundle  # noqa: F401 - the fixture
from typer.testing import CliRunner

from mnp_story.cli import app
from mnp_story.gate_inputs import build_gate_inputs
from mnp_story.validate import load_sidecars, validate_bundle

cli = CliRunner()


def _open_thread(path, label: str = "a question raised in passing") -> None:
    data = json.loads((path / "continuity.json").read_text(encoding="utf-8"))
    key = label.replace(" ", "_")
    data["threads"][key] = {
        "thread_id": key,
        "label": label,
        "question": f"{label}?",
        "status": "open",
    }
    (path / "continuity.json").write_text(json.dumps(data), encoding="utf-8")


class TestWithoutTheRegistry:
    def test_an_open_thread_is_not_a_failure(self, bundle) -> None:  # noqa: F811
        _open_thread(bundle)
        (bundle / "outline.json").unlink()
        result = validate_bundle(bundle, write=False, gate_config=LENIENT)
        assert "thread_closure" not in [g.name for g in result.gates.results]
        assert any("thread_closure not checked" in m for m in result.not_checked)
        assert result.verdict == "pass_with_warnings"

    def test_the_command_does_not_exit_11(self, bundle) -> None:  # noqa: F811
        _open_thread(bundle)
        (bundle / "outline.json").unlink()
        result = cli.invoke(app, ["validate", str(bundle), "--dry-run", "--json"])
        payload = json.loads(result.stdout)
        assert result.exit_code != 11, payload
        assert not any(
            g["name"] == "thread_closure" and not g["passed"]
            for g in payload["bundles"][0]["gates"]
        )
        assert any("thread_closure" in m for m in payload["bundles"][0]["not_checked"])

    def test_the_inputs_list_it_as_missing(self, bundle) -> None:  # noqa: F811
        (bundle / "outline.json").unlink()
        sidecars = load_sidecars(bundle)
        inputs = build_gate_inputs(
            bible=sidecars.bible, outline=None, ledger=sidecars.ledger, plans=sidecars.plans
        )
        assert not inputs.thread_closure_will_run
        assert any("thread_closure not checked" in m for m in inputs.missing)


class TestWithTheRegistry:
    def test_an_unregistered_open_thread_is_still_no_failure(self, bundle) -> None:  # noqa: F811
        _open_thread(bundle)
        result = validate_bundle(bundle, write=False, gate_config=LENIENT)
        closure = next(g for g in result.gates.results if g.name == "thread_closure")
        assert closure.passed, closure.findings
        assert closure.stats["unregistered_left_open"] == 1
