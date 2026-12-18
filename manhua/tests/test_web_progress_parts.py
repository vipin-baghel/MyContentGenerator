"""The Run screen counts what is written, between parts too. PRD 12.5 "Run", 12.7.

A story in parts is written part by part, each gated before the next: part
one's chapters, part one's gates, part two's chapters. While part one was
gated — rewrites of ten minutes each — and after a Stop there, the Chapters
bar was full and read "10 of 10 written by this run" with five written: the
other five, about $9 of prose, not yet bought. A pass the run moved on from
counts the chapter it last reported; the whole scope only once the run
finished its work, or when parallel workers wrote every chapter first.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from mnp_core.infra.redaction import Redactor
from mnp_web.app import make_templates
from mnp_web.progress import mark_ended, read_run


def chapter(n: int, *, total: int = 10, in_scope: int = 10) -> dict:
    return {
        "event": "progress",
        "stage": "chapter",
        "detail": f"ch_{n:02d}",
        "chapter_id": f"ch_{n:02d}",
        "index": n,
        "total": total,
        "done": n - 1,
        "in_scope": in_scope,
    }


def gates(part: int, parts: int = 2, **kw) -> dict:
    return {"event": "progress", "stage": "gates", "part": part, "parts": parts, **kw}


def view_of(tmp_path: Path, records: list[dict], *, final: bool = False):
    path = tmp_path / "events.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return read_run(path, "generate", Redactor(()), final=final)


def chapters_step(view):
    return next(s for s in view.steps if s.key == "chapter")


def rendered(view, status: str = "running") -> str:
    """The live panel's Progress list, as a reader sees it."""

    class Job:
        run_id = "r_x"
        command = "generate"
        is_active = status == "running"
        is_terminal = not is_active
        started_at = ended_at = verdict = exit_code = error = None

    Job.status = status
    template = make_templates().env.get_template("_run_live.html")

    class Request:
        class app:
            class state:
                class settings:
                    max_concurrent_runs = 1

    markup = template.render(job=Job, view=view, story=None, elapsed=None, request=Request)
    passes = re.search(r'<ol class="passes">.*?</ol>', markup, re.S).group(0)
    return " ".join(re.sub(r"<[^>]+>", " ", passes).split())


PART_ONE = [chapter(n) for n in range(1, 6)]


def test_part_one_s_gates_do_not_claim_part_two_s_chapters(tmp_path):
    view = view_of(tmp_path, [*PART_ONE, gates(1), gates(1, round=1, rounds=3)])
    step = chapters_step(view)
    assert step.state == "done", "left for the gates, as designed"
    assert step.bar == (5, 10)
    text = rendered(view)
    assert "5 of 10 written by this run" in text
    assert "10 of 10" not in text


def test_nor_after_a_stop_there(tmp_path):
    view = view_of(tmp_path, [*PART_ONE, gates(1, round=1, rounds=3)], final=True)
    mark_ended(view, succeeded=False)
    assert chapters_step(view).bar == (5, 10)
    assert "5 of 10 written by this run" in rendered(view, status="stopped")


def test_part_two_s_chapters_count_on_from_there(tmp_path):
    records = [*PART_ONE, gates(1), *(chapter(n) for n in range(6, 9))]
    view = view_of(tmp_path, records)
    assert chapters_step(view).state == "active"
    assert chapters_step(view).bar == (7, 10)


def test_a_finished_run_wrote_all_of_it(tmp_path):
    records = [
        *PART_ONE,
        gates(1),
        *(chapter(n) for n in range(6, 11)),
        gates(2),
        {"event": "run.finish", "exit_code": 0, "verdict": "pass"},
    ]
    view = view_of(tmp_path, records, final=True)
    assert chapters_step(view).bar == (10, 10)
    # And one the index says succeeded, without a `run.finish` to say so.
    view = view_of(tmp_path, records[:-1], final=True)
    mark_ended(view, succeeded=True)
    assert chapters_step(view).bar == (10, 10)


def test_parallel_workers_write_every_chapter_before_the_gates(tmp_path):
    """Out of order, and `done` lags the last start: when the gates begin,
    every chapter is written."""
    records = [
        {"event": "progress", "stage": "parallel", "detail": "4 arcs across 3 workers"},
        *(dict(chapter(n), done=max(0, n - 4)) for n in (1, 4, 7, 2, 5, 8, 3, 6, 9, 10)),
        gates(1),
    ]
    view = view_of(tmp_path, records)
    assert chapters_step(view).bar == (10, 10)


def test_a_cli_without_the_count_uses_the_position_the_same_way(tmp_path):
    records = [
        *(
            {"event": "progress", "stage": "chapter", "index": n, "total": 10}
            for n in range(1, 6)
        ),
        gates(1),
    ]
    view = view_of(tmp_path, records)
    assert chapters_step(view).bar == (5, 10)


# -- passes a run makes only sometimes (PRD 6.6, 6.9) --------------------------


def compaction(chapter_id: str) -> dict:
    return {
        "event": "progress",
        "stage": "compaction",
        "detail": "record through ch_09: ~6,270 -> ~4,100 tokens against 6,000",
        "chapter_id": chapter_id,
        "compacted": True,
        "tokens_before": 6270,
        "tokens_after": 4100,
    }


def reconcile(arc: str, index: int, total: int) -> dict:
    return {
        "event": "progress",
        "stage": "reconcile",
        "detail": f"{arc} ({index}/{total}): checked against arc_1",
        "arc_id": arc,
        "index": index,
        "total": total,
    }


def test_a_compaction_is_a_note_under_the_chapters(tmp_path):
    """It runs inside the chapter it is for: the chapters stay the pass the
    run is in, and the note says what was merged."""
    view = view_of(tmp_path, [*(chapter(n) for n in range(1, 10)), compaction("ch_10")])
    assert chapters_step(view).state == "active"
    assert all(s.key != "compaction" for s in view.steps)
    assert any("compaction: record through ch_09" in n for n in view.notes)
    text = rendered(view)
    assert "to come Gates and repairs" in text, "no later pass is marked skipped by it"


def test_a_compaction_mid_parallel_run_does_not_fill_the_chapters_bar(tmp_path):
    records = [
        {"event": "progress", "stage": "parallel", "detail": "2 arcs across 2 workers"},
        *(dict(chapter(n), done=n - 1) for n in (1, 6, 2, 7)),
        compaction("ch_03"),
    ]
    view = view_of(tmp_path, records)
    assert chapters_step(view).state == "active"
    assert chapters_step(view).bar != (10, 10)


def test_the_reconciliation_is_shown_where_it_ran_and_not_as_skipped(tmp_path):
    """Seen only in a parallel run, between the chapters and the gates. Placed
    at the end, it marked the gates "not run here" before they began."""
    records = [
        {"event": "progress", "stage": "parallel", "detail": "3 arcs across 2 workers"},
        *(dict(chapter(n), done=n - 1) for n in range(1, 11)),
        reconcile("arc_2", 1, 2),
    ]
    view = view_of(tmp_path, records)
    keys = [s.key for s in view.steps]
    assert keys.index("chapter") < keys.index("reconcile") < keys.index("gates")
    step = next(s for s in view.steps if s.key == "reconcile")
    assert step.label == "Reconciliation across arcs" and step.state == "active"
    assert (step.index, step.total, step.unit) == (1, 2, "arc")
    gates_step = next(s for s in view.steps if s.key == "gates")
    assert gates_step.state == "pending", "still to come, not skipped"
    assert chapters_step(view).bar == (10, 10), "every arc was written before it"

    later = view_of(tmp_path, [*records, reconcile("arc_3", 2, 2), gates(1, parts=1)])
    assert next(s for s in later.steps if s.key == "reconcile").state == "done"


def test_a_sequential_run_never_lists_it(tmp_path):
    view = view_of(tmp_path, [*(chapter(n) for n in range(1, 11)), gates(1, parts=1)])
    assert all(s.key != "reconcile" for s in view.steps)
    assert "Reconciliation" not in rendered(view)
