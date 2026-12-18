"""The live estimate says which of its lines no measured run has made. PRD 12.7 item 15.

Ledger compaction (PRD 6.6) is priced from token arithmetic and the
reconciliation audit (PRD 6.9) at the measured audit call; `estimate --json`
marks each line with its `basis`, and the New story screen repeats what the
CLI says rather than working it out.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

from mnp_web.app import make_templates


def line(name: str, calls: int, basis: str) -> dict:
    return {"pass": name, "calls": calls, "usd": 0.24 * calls, "seconds": 60, "basis": basis}


def rendered(lines: list[dict]) -> str:
    run = {"usd": 31.57, "calls": 58, "wall_clock": "2h 49m 07s", "arcs": 8, "lines": lines}
    estimate = {
        "kind": "price",
        "command": "generate",
        "source": "estimate --json",
        "resuming": False,
        "cli": {
            "estimate": {
                "backend": "claude_cli",
                "model": "claude-opus-5-5",
                "effort": "high",
                "measured": True,
                "low": run,
                "high": run,
                "confirmation_uses": "high",
                "scope": {"chapters_priced": 15, "audit": True, "originality_audit": True},
            },
            "plan": {},
        },
        "web": {"spent_usd": 0, "suggested_max_cost": None, "max_cost_margin": 0.5},
    }
    template = make_templates().env.get_template("_estimate.html")
    markup = template.render(
        estimate=estimate, oob_hint=False, settings=SimpleNamespace(stories_root="stories")
    )
    return " ".join(re.sub(r"<[^>]+>", " ", markup).split())


def test_the_unmeasured_lines_are_named() -> None:
    text = rendered(
        [
            line("chapter", 15, "measured"),
            line("compaction", 2, "derived"),
            line("reconcile", 7, "approximated"),
        ]
    )
    assert "Includes passes no measured run has made" in text
    assert "compaction (2 calls, derived from token arithmetic)" in text
    assert "reconcile (7 calls, approximated by the measured audit call)" in text


def test_a_price_all_measured_says_nothing_more() -> None:
    assert "no measured run" not in rendered([line("chapter", 5, "measured")])


def test_an_older_cli_without_basis_says_nothing_more() -> None:
    old = {"pass": "chapter", "calls": 5, "usd": 7.25, "seconds": 2700}
    assert "no measured run" not in rendered([old])
