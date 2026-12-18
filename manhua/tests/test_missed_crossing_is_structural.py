"""A planned crossing the prose misses fails the run, under every policy (regressions-3).

The sweep made the escalation gate check plan against prose, as PRD 6.8 gate
1 requires ("plan and prose agree", structural). The write-time rewrite that
repairs a missed crossing is skipped under `--gate-failure warn` and once the
regeneration budget is spent (PRD 6.6), and gate rounds never rewrite for a
structural gate — so the run then exits 11. That is the specified behaviour,
not a regression; this holds it, so a change to it is a decision rather than
an accident, and USAGE and the gate report say so.
"""

from __future__ import annotations

import pytest
from tests.test_runner import full_provider, outline_payload, runner

from mnp_story.runner import RunBudget


@pytest.mark.parametrize(
    "kw",
    [
        {"gate_policy": "warn"},
        {"budget": RunBudget(max_total_regenerations=0, max_gate_rounds=0)},
    ],
    ids=["warn policy", "empty budget"],
)
def test_the_verdict_is_fail(kw) -> None:
    provider = full_provider(
        outline=[outline_payload(arcs=2)], ledger=[{"protagonist_tier": "F"}]
    )
    result = runner(provider, **kw).run("premise")
    assert provider.count("prose") == 2, "no rewrite was bought"
    escalation = next(g for g in result.gates.results if g.name == "escalation")
    assert not escalation.passed
    assert any("the prose never rises" in f.message for f in escalation.findings)
    assert result.gate_verdict == "fail"


def test_with_the_repair_allowed_it_is_bought_once() -> None:
    provider = full_provider(
        outline=[outline_payload(arcs=2)], ledger=[{"protagonist_tier": "F"}]
    )
    runner(provider).run("premise")
    assert provider.count("prose") > 2
