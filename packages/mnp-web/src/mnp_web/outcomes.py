"""What a finished `regen-chapter` or `audit` found, as it said it. PRD 11.2, 12.5.

Both end with a `run.finish` event carrying their outcome as fields (PRD
12.7): a regeneration kept or discarded — why, the part's verdict re-stamped
or untouched, the scenes and words it moved, the promised answers and later
parts it touched — and an audit's verdict with its counts. An audit also
prints its whole report under `--json` (`launch.REPORTS_ON_STDOUT`), every
chapter's contradictions and notes, and writes it nowhere else: the bundle is
left as it was, so the run's `stdout.log` is the one place it is kept.

Read here, never recomputed: the Run screen shows what the run said, and the
Story screen's Continuity tab shows the latest audit of a bundle this server
ran — an audit started in a shell leaves nothing on disk to find.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from mnp_core.infra.redaction import Redactor

from mnp_web.jobs import Job
from mnp_web.progress import read_run
from mnp_web.reports import Contradiction

#: `run.finish.verdict` of an audit.
AUDIT_VERDICTS = ("clean", "contradictions", "incomplete")

#: Larger than any audit report (twelve findings of 600 characters a chapter).
MAX_REPORT_BYTES = 16 * 1024 * 1024


def _ints(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _texts(value: object) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else []


@dataclass
class AuditChapter:
    """One chapter of an audit's report."""

    chapter_id: str
    clean: bool
    contradictions: list[Contradiction] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #: The minor findings: reported, never regenerated, and no part of the
    #: verdict (PRD 6.7). Empty from a report that predates them.
    minor: list[Contradiction] = field(default_factory=list)


@dataclass
class AuditResult:
    """An audit's outcome: its `run.finish`, and its report when readable."""

    job: Job
    verdict: str
    audited: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    not_audited: list[str] = field(default_factory=list)
    contradictions: int = 0
    warnings: int = 0
    #: Its minor findings, counted apart from `contradictions` (the majors,
    #: which decide the verdict); None from an audit that predates the count.
    minor_contradictions: int | None = None
    #: The deterministic gates on the bundle as it stood: reported, not stamped.
    gate_verdict: str | None = None
    spent_usd: float | None = None
    #: Every chapter it read, from the report on stdout; empty when the
    #: report is not there (a run from before `--json` was passed).
    chapters: list[AuditChapter] = field(default_factory=list)
    report_problem: str = ""

    @property
    def flagged(self) -> list[AuditChapter]:
        return [c for c in self.chapters if c.contradictions or c.minor or c.warnings]

    @property
    def sentence(self) -> str:
        """The verdict as a sentence."""
        read = f"{len(self.audited)} chapter{'' if len(self.audited) == 1 else 's'} read"
        if self.verdict == "contradictions":
            head = (
                f"{self.contradictions} contradiction{'' if self.contradictions == 1 else 's'} "
                "against the continuity record"
            )
        elif self.verdict == "incomplete":
            head = (
                "Stopped at its ceiling before every chapter was read, with no contradiction "
                "in what it read"
            )
        else:
            head = "Clean: no contradiction against the continuity record"
        extras = []
        if self.minor_contradictions:
            n = self.minor_contradictions
            extras.append(
                f"{n} minor contradiction{'' if n == 1 else 's'}, reported and not "
                "counted in the verdict"
            )
        if self.warnings:
            extras.append(f"{self.warnings} continuity note{'' if self.warnings == 1 else 's'}")
        notes = "".join(
            f", and {extra}" if n == len(extras) - 1 else f", {extra}"
            for n, extra in enumerate(extras)
        )
        return f"{head}{notes} ({read})."


@dataclass
class RegenResult:
    """A regeneration's outcome, from its `run.finish`."""

    job: Job
    kept: bool
    chapter_id: str
    reason: str = ""
    verdict: str | None = None
    part: int | None = None
    parts: int | None = None
    scene_ids: list[str] = field(default_factory=list)
    scenes_added: list[str] = field(default_factory=list)
    scenes_removed: list[str] = field(default_factory=list)
    words_was: int | None = None
    words_now: int | None = None
    #: `(label, was, now)` of each promised answer whose citing scene moved.
    closures: list[tuple[str, str, str]] = field(default_factory=list)
    #: Each later part: `part`, `was`, `now`, `changed`, `findings`, `problem`.
    later_parts: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    skipped_repairs: list[str] = field(default_factory=list)
    #: Scenes of the part's other chapters whose image hash the kept
    #: replacement changed, and how many of them now draw another look (the
    #: part's looks are chosen over all its chapters, PRD 8.3); the rest only
    #: name the look they drew (a part written before looks existed).
    rekeyed_images: int = 0
    looks_redrawn: int = 0
    #: Each character whose carried looks changed: `(character_id, was, now)`.
    looks_carried_changed: list[tuple[str, list[str], list[str]]] = field(default_factory=list)
    bundle: str = ""
    story_spent_usd: float | None = None
    #: The price assumed for the story's calls of unknown cost, which a
    #: ceiling counts beside `story_spent_usd`. None when the record predates it.
    story_assumed_usd: float | None = None
    #: Rules the re-gate left unjudged for a sample too small, as the CLI
    #: says them (they never moved the verdict). None when the record
    #: predates it — left out, never shown as none.
    not_judged: list[str] | None = None

    @property
    def later_changed(self) -> list[dict]:
        return [p for p in self.later_parts if p.get("changed") or p.get("problem")]


@dataclass
class GateStop:
    """Where `--gate-failure fail` stopped a `generate` run's prose (PRD
    6.8), from `run.finish.gate_stop`: the part that failed its gates, the
    parts in scope it left unwritten, and the run's own sentence for it."""

    part: int
    withheld: list[int] = field(default_factory=list)
    reason: str = ""


def gate_stop(command: str, finish: dict | None) -> GateStop | None:
    """`run.finish.gate_stop` of a `generate` run, or None — when the run
    stopped nothing, did not finish, or predates the field. Read as the run
    said it, never inferred from a verdict."""
    if command != "generate" or not isinstance(finish, dict):
        return None
    stop = finish.get("gate_stop")
    if not isinstance(stop, dict):
        return None
    part = _ints(stop.get("part"))
    if part is None:
        return None
    withheld = stop.get("withheld")
    return GateStop(
        part=part,
        withheld=[n for n in withheld if _ints(n) is not None]
        if isinstance(withheld, list)
        else [],
        reason=str(stop.get("reason") or ""),
    )


def _finish(job: Job, command: str, redactor: Redactor) -> dict | None:
    view = read_run(Path(job.events_path), command, redactor, final=job.is_terminal)
    return view.finish


def regen_result(job: Job, redactor: Redactor) -> RegenResult | None:
    """The outcome a `regen-chapter` run reported, or None before it did."""
    if job.command != "regen-chapter":
        return None
    finish = _finish(job, job.command, redactor)
    if finish is None or finish.get("outcome") not in ("kept", "discarded"):
        return None
    words = finish.get("words") if isinstance(finish.get("words"), dict) else {}
    closures = []
    for moved in finish.get("closures") or []:
        if isinstance(moved, dict):
            closures.append(
                (
                    str(moved.get("label") or moved.get("thread_id") or "a promised answer"),
                    str(moved.get("was") or "open"),
                    str(moved.get("now") or "open"),
                )
            )
    spent = finish.get("story_spent_usd")
    assumed = finish.get("story_assumed_usd")
    unjudged = finish.get("not_judged")
    return RegenResult(
        job=job,
        kept=finish.get("outcome") == "kept",
        chapter_id=str(finish.get("chapter_id") or ""),
        reason=str(finish.get("reason") or ""),
        verdict=str(finish["verdict"]) if finish.get("verdict") else None,
        part=_ints(finish.get("part")),
        parts=_ints(finish.get("parts")),
        scene_ids=_texts(finish.get("scene_ids")),
        scenes_added=_texts(finish.get("scenes_added")),
        scenes_removed=_texts(finish.get("scenes_removed")),
        words_was=_ints(words.get("was")),
        words_now=_ints(words.get("now")),
        closures=closures,
        later_parts=[p for p in finish.get("later_parts") or [] if isinstance(p, dict)],
        warnings=_texts(finish.get("warnings")),
        skipped_repairs=_texts(finish.get("skipped_repairs")),
        rekeyed_images=_ints(finish.get("rekeyed_images")) or 0,
        looks_redrawn=_ints(finish.get("looks_redrawn")) or 0,
        looks_carried_changed=[
            (str(m.get("character_id") or ""), _texts(m.get("was")), _texts(m.get("now")))
            for m in finish.get("looks_carried_changed") or []
            if isinstance(m, dict)
        ],
        bundle=str(finish.get("bundle") or ""),
        story_spent_usd=float(spent)
        if isinstance(spent, (int, float)) and not isinstance(spent, bool)
        else None,
        story_assumed_usd=float(assumed)
        if isinstance(assumed, (int, float)) and not isinstance(assumed, bool)
        else None,
        not_judged=_texts(unjudged) if isinstance(unjudged, list) else None,
    )


def audit_result(job: Job, redactor: Redactor) -> AuditResult | None:
    """The outcome an `audit` run reported, with its report, or None before
    it reported one."""
    if job.command != "audit":
        return None
    finish = _finish(job, job.command, redactor)
    if finish is None or finish.get("verdict") not in AUDIT_VERDICTS:
        return None
    spent = finish.get("spent_usd")
    result = AuditResult(
        job=job,
        verdict=str(finish["verdict"]),
        audited=_texts(finish.get("audited")),
        skipped=_texts(finish.get("skipped")),
        not_audited=_texts(finish.get("not_audited")),
        contradictions=_ints(finish.get("contradictions")) or 0,
        warnings=_ints(finish.get("warnings")) or 0,
        minor_contradictions=_ints(finish.get("minor_contradictions")),
        gate_verdict=str(finish["gate_verdict"]) if finish.get("gate_verdict") else None,
        spent_usd=float(spent)
        if isinstance(spent, (int, float)) and not isinstance(spent, bool)
        else None,
    )
    report, problem = _report(job, redactor)
    result.report_problem = problem
    for item in (report or {}).get("chapters") or []:
        if not isinstance(item, dict):
            continue
        chapter = str(item.get("chapter_id") or "")
        result.chapters.append(
            AuditChapter(
                chapter_id=chapter,
                clean=item.get("clean") is not False,
                contradictions=_findings(chapter, item.get("contradictions")),
                warnings=_texts(item.get("warnings")),
                minor=_findings(chapter, item.get("minor_contradictions")),
            )
        )
    if result.minor_contradictions is None and any(c.minor for c in result.chapters):
        # A report with the findings and a finish without the count.
        result.minor_contradictions = sum(len(c.minor) for c in result.chapters)
    return result


def _findings(chapter: str, listed: object) -> list[Contradiction]:
    """One chapter's findings as its report lists them."""
    return [
        Contradiction(
            chapter=chapter or None,
            scene=str(found.get("scene_id") or "") or None,
            claim=str(found.get("claim") or ""),
            conflicts_with=str(found.get("conflicts_with") or ""),
            suggested_fix=str(found.get("suggested_fix") or ""),
        )
        for found in (listed if isinstance(listed, list) else [])
        if isinstance(found, dict)
    ]


def _report(job: Job, redactor: Redactor) -> tuple[dict | None, str]:
    """The audit's `--json` report from the run's stdout, redacted; or why
    there is none."""
    path = Path(job.stdout_path)
    try:
        if path.stat().st_size > MAX_REPORT_BYTES:
            return None, "its report is too large to show here"
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, "its report is not in its run folder"
    try:
        payload = json.loads(text)
    except ValueError:
        return None, "its report is not one JSON object (a run started before --json was given)"
    if not isinstance(payload, dict):
        return None, "its report is not one JSON object"
    return redactor.redact_obj(payload), ""


def _norm(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def latest_audit(
    newest_first: Sequence[Job], bundle: Path, redactor: Redactor
) -> AuditResult | None:
    """The newest audit of `bundle` this server ran that reported an
    outcome, or None."""
    mine = _norm(bundle)
    for job in newest_first:
        if job.command != "audit" or not job.bundle or not job.is_terminal:
            continue
        if _norm(job.bundle) != mine:
            continue
        found = audit_result(job, redactor)
        if found is not None:
            return found
    return None


__all__ = [
    "AUDIT_VERDICTS",
    "AuditChapter",
    "AuditResult",
    "RegenResult",
    "audit_result",
    "latest_audit",
    "regen_result",
]
