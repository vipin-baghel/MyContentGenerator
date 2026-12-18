"""`quality_report.json` and `validation_report.json`, as prose a person can act on.

PRD 12.5: "the gate report is the screen that justifies the module". The
reports are precise documents that presume their reader knows what each gate
measures; this module says the same things to someone who has not memorised
PRD 6.8.

It translates and never recomputes. Every number in a sentence is one the
report carries (`stats`, a finding's own text); nothing here re-runs a gate,
re-derives a threshold or re-orders a verdict. So:

* A gate this module does not know is still shown, truthfully and generically,
  with its findings as the engine wrote them.
* A finding whose wording it does not recognise is shown verbatim, after the
  chapter or scene it names. The specific phrasings are pinned by tests
  against the real `mnp_story.gates`, so a reworded finding shows up as a
  failing test here rather than as a silently worse page.
* A gate that could not run is its own category — neither a pass nor a
  failure. That covers the report's own list of gates it could not run, a
  structural gate missing from the report altogether, and a gate that ran but
  had nothing to measure (a name list that was empty, too few sentences).

The verdict always comes from `bundle.json`, which `validate` keeps current.
The detailed report beside it may be older — `validate` writes
`validation_report.json` and leaves `quality_report.json` as the run left it —
so which file is current is decided from the timestamps, and a detail that
predates the stamp is labelled as such rather than presented as the verdict's
reasons.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

#: How far apart two stamps may be and still describe the same act. `validate`
#: writes its report and then `bundle.json` within milliseconds; a bundle
#: re-checked later is minutes or days apart.
SAME_MOMENT_S = 10.0

STRUCTURAL, SOFT, UNKNOWN = "structural", "soft", "unknown"
PASSED, FAILED, NOT_CHECKED = "passed", "failed", "not_checked"


# -- verdicts --------------------------------------------------------------------

VERDICTS: dict[str, tuple[str, str]] = {
    "pass": (
        "Pass",
        "Every check that ran passed. It is ready to read, and to produce.",
    ),
    # "No structural check failed", never "nothing structural is wrong": this
    # is also the verdict `validate` stamps when a structural gate could not
    # run, and then nothing structural was checked at all.
    "pass_with_warnings": (
        "Pass with warnings",
        "No structural check failed, but not everything is clean: some soft checks "
        "did not pass, or a check could not run. It can be produced — mnp-produce "
        "will ask you to confirm first — but read what is below before paying for it.",
    ),
    "fail": (
        "Fail",
        "Not shippable. A structural check failed — the power progression or the "
        "promised answers — or a soft one did under a policy that fails those too "
        "(validate --strict, generate --gate-failure fail). mnp-produce will refuse "
        "this bundle until it is fixed and re-validated.",
    ),
}

#: `pass_with_warnings` when a structural gate did not run: the verdict's
#: reasons are known, so the sentence can say which case this is.
_UNVERIFIED = (
    "No structural check failed, but {n} could not run, so the story's structure "
    "is not verified. It can be produced — mnp-produce will ask you to confirm "
    "first — but read what was not checked before paying for it."
)

#: `pass_with_warnings` with nothing failed at all: a check that could not
#: run — the name gate with no protected-names list, a recorded setting this
#: machine cannot honour — keeps a story from a bare pass (`validate`'s
#: `not_checked`, a run's `gates_not_run`).
_NOT_ALL_CHECKED = (
    "Every check that ran passed, but {n} could not run, so this is not a pass: a "
    "check that did not run is not a check that passed. It can be produced — "
    "mnp-produce will ask you to confirm first — but read what was not checked "
    "before paying for it."
)


def verdict_title(verdict: str | None) -> str:
    if verdict is None:
        return "No verdict"
    return VERDICTS.get(verdict, (verdict.replace("_", " ").capitalize(), ""))[0]


#: The verdict on a bundle whose stamp no longer vouches for it (a stale one,
#: `BundleInfo.stale`): the same verdict, about the script as it was stamped,
#: and never the promise that it can be produced — mnp-produce refuses it
#: until it is validated again, and the Produce screen lists it as not ready.
#: The plain sentences promised production beside a banner saying the
#: opposite, on every bundle the Edit screen had touched. `(what the stamp
#: says, what follows)`; why it no longer vouches goes between (`STALE_WHY`).
VERDICTS_STALE: dict[str, tuple[str, str]] = {
    "pass": (
        "Every check that ran passed on the script as it was {when}.",
        "so {it_lower} cannot be produced until it is validated{again}.",
    ),
    "pass_with_warnings": (
        "No structural check failed on the script as it was {when}, though not "
        "everything was clean.",
        "so {it_lower} cannot be produced until it is validated{again}.",
    ),
    "fail": (
        "Not shippable as it was {when}: a structural check failed, or a soft one "
        "did under a policy that fails those too.",
        "and mnp-produce will refuse {it_lower} until it is fixed and validated{again}.",
    ),
}

#: Why a stamp no longer vouches, by `library.StaleReason.kind`, as the
#: verdict sentence says it — the account every screen gives. Every stale
#: bundle was once said to have "changed", a copy that only reset the file
#: times included; `None` is several parts for different reasons.
STALE_WHY: dict[str | None, str] = {
    "script": "{it} has changed since",
    "manifest": "{its} bundle.json has changed since",
    "unsealed": (
        "{its} bundle.json is newer than that validation, which a copy that reset the "
        "file times looks like too"
    ),
    "never": "{it} was never validated",
    "missing": "{it} is missing a file its stamp vouches for",
    None: "{it} no longer matches its stamp",
}


def verdict_sentence(
    verdict: str | None, *, stale: bool = False, part: bool = False, why: str | None = None
) -> str:
    """The verdict in a sentence. `stale` for a bundle — or, with `part`, a
    part of a story — whose stamp no longer vouches for it (`VERDICTS_STALE`),
    for the reason `why` names (`library.StaleReason.kind`; None when not one
    reason)."""
    if verdict is None:
        return "No gates have run on this story: there is no prose to check yet."
    if stale and verdict in VERDICTS_STALE:
        head, tail = VERDICTS_STALE[verdict]
        never = why == "never"
        words = {
            "it": "A part of it" if part else "It",
            "its": "A part's" if part else "Its",
            "it_lower": "that part" if part else "it",
            "when": "generated" if never else "last validated",
            "again": "" if never else " again",
        }
        reason = STALE_WHY.get(why, STALE_WHY[None])
        return " ".join(
            [head.format(**words), f"{reason.format(**words)}, {tail.format(**words)}"]
        )
    if verdict in VERDICTS:
        return VERDICTS[verdict][1]
    return (
        f"The bundle records the verdict {verdict!r}, which this version of mnp-web "
        "does not know how to describe."
    )


# -- findings --------------------------------------------------------------------

_WHERE = re.compile(r"^\[(?P<where>[^\]]*)\]\s*(?P<msg>.*)$", re.S)
_CHAPTER = re.compile(r"^ch_\d+[a-z]?$")
_QUOTED = r"(?P<{name}>'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|\S+)"


def _q(name: str) -> str:
    """A regex group for a value the engine printed with `!r`."""
    return _QUOTED.format(name=name)


@dataclass(frozen=True)
class Finding:
    #: The chapter or scene the finding names, as written: `ch_04`, `0123`.
    where: str | None
    #: `where`, when it is a chapter.
    chapter: str | None
    #: The sentence for a person.
    text: str
    #: The finding as the engine wrote it.
    raw: str
    #: Whether `text` is a translation (True) or the raw message shown as is.
    translated: bool = True


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def _label(thread_id: str) -> str:
    """A thread id as a phrase: `the_blackout` reads as "the blackout"."""
    return f"“{_unquote(thread_id).replace('_', ' ').strip()}”"


def _phrase(value: str) -> str:
    return f"“{_unquote(value)}”"


def fmt_seconds(value: float | int | str | None) -> str:
    """`3609` as `1h 00m 09s`; `754` as `12m 34s`."""
    try:
        seconds = round(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return str(value)
    sign = "-" if seconds < 0 else ""
    seconds = abs(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{sign}{hours}h {minutes:02d}m {secs:02d}s"
    if minutes:
        return f"{sign}{minutes}m {secs:02d}s"
    return f"{sign}{secs}s"


Rule = tuple[re.Pattern[str], Callable[[re.Match[str], str | None], str]]


def _rule(pattern: str, render: Callable[[re.Match[str], str | None], str]) -> Rule:
    return re.compile(pattern, re.S), render


def _in(where: str | None) -> str:
    return f" in {where}" if where else ""


# -- the gates ---------------------------------------------------------------------


@dataclass(frozen=True)
class GateSpec:
    title: str
    #: What the gate measures, in one line.
    measures: str
    severity: str
    #: `(summary, note, measured)` for a passing gate, from its stats.
    passed: Callable[[dict], tuple[str, str, bool]]
    #: The summary for a failing one, from its stats and its findings.
    failed: Callable[[dict, list[Finding]], str]
    rules: tuple[Rule, ...] = ()
    #: Whether `passed` also takes `part=`: a gate judged on each bundle on
    #: its own, whose words for a part of a story are about that part.
    scoped: bool = False
    #: Whether `passed` also takes `not_judged=`: the report's own list of
    #: this gate's rules it did not judge (`not_judged`), or None from a
    #: report that predates the list — and then the skip is read from the
    #: stats, as it was before.
    judged: bool = False


# -- rules a gate did not judge ---------------------------------------------------

#: The engine's `GateResult.not_judged` lines, in words. A line this module
#: does not know is shown as the engine wrote it.
_NOT_JUDGED: tuple[tuple[re.Pattern[str], Callable[[re.Match[str], str], str]], ...] = (
    (
        re.compile(
            r"^the repetition ratio \(max (?P<m>[^)]*)\) was not judged: the sample is "
            r"too small — (?P<n>[\d,]+) (?P<k>\d+)-word phrases, and the ratio means "
            r"something only from (?P<f>[\d,]+)$"
        ),
        lambda m, whose: (
            f"The overall share of repeated phrasing (at most {m['m']}) was not judged: "
            f"{whose} is too short for it to mean anything — {m['n']} {m['k']}-word "
            f"phrases, where it is judged from {m['f']} — so only the per-phrase limit "
            "applied."
        ),
    ),
    (
        re.compile(
            r"^the share of any one opening word \(max (?P<m>[^)]*)\) was not judged: "
            r"the sample is too small — (?P<n>[\d,]+) sentences, and the share means "
            r"something only from (?P<f>[\d,]+)$"
        ),
        lambda m, whose: (
            f"Not measured: {m['n']} "
            f"{'sentence is' if m['n'] == '1' else 'sentences are'} too few for the "
            f"share of any one opening word (at most {m['m']}) to mean anything; it is "
            f"judged from {m['f']}."
        ),
    ),
)


def not_judged_sentence(line: str, *, part: bool = False) -> str:
    """One of a gate's `not_judged` lines as a sentence. `part` when the
    bundle is one part of a story in several."""
    whose = "this part" if part else "the story"
    for pattern, render in _NOT_JUDGED:
        found = pattern.match(line.strip())
        if found:
            return render(found, whose)
    text = line.strip().rstrip(".")
    return f"{text[:1].upper()}{text[1:]}." if text else ""


def _not_judged_of(entry: dict) -> list[str] | None:
    """The entry's `not_judged` lines, or None when the report predates them."""
    listed = entry.get("not_judged")
    if not isinstance(listed, list):
        return None
    return [str(line) for line in listed if str(line).strip()]


def _plural(n: int, one: str, many: str | None = None) -> str:
    return one if n == 1 else (many or one + "s")


def _stat(stats: dict, name: str, default=None):
    value = stats.get(name, default)
    return default if value is None else value


# escalation ----------------------------------------------------------------------


def _escalation_pass(stats: dict) -> tuple[str, str, bool]:
    start, end, expected = (str(_stat(stats, k, "")) for k in ("start", "end", "expected_end"))
    unmeasured = [str(a) for a in _stat(stats, "unmeasured_arcs", []) or []]
    # The climb in each arc is checked only when the gate knew which arc each
    # chapter is in; without the chapter plans it checks the rest and passes.
    per_arc = _stat(stats, "per_arc_checked")
    text = "The protagonist never loses ground"
    if per_arc is True:
        text += " and climbs in every arc" + (" it could measure" if unmeasured else "")
    if start and end:
        text += f", from {start} to {end}"
    if expected and expected == end:
        text += ", ending on the tier the outline planned"
    text += "."
    notes = []
    if per_arc is False:
        notes.append(
            "Whether it climbs in every arc was not checked: which arc each chapter "
            "belongs to comes from the chapter plans (.work/*.plan.json), and they "
            "were not there."
        )
    elif per_arc is None:
        notes.append(
            "This report does not record whether the climb in each arc was checked, "
            "so only what it does record is claimed."
        )
    if unmeasured and per_arc is not False:
        notes.append(
            f"{', '.join(unmeasured)} could not be measured: an opening arc of one "
            "chapter has no earlier tier to compare with, so it counts as neither a "
            "climb nor a stall."
        )
    # The cross-check against the chapter plans: where a plan climbs a rung,
    # the prose must rise there or already stand at it.
    plan_checked = _stat(stats, "plan_checked")
    crossings = _stat(stats, "planned_crossings")
    if plan_checked is True and isinstance(crossings, int) and crossings:
        text = text[:-1] + (
            f", and rises wherever the chapter plans climb a rung ({crossings} "
            f"{_plural(crossings, 'crossing')})."
        )
    elif plan_checked is False:
        notes.append(
            "Whether the prose rises where the chapter plans climb a rung was not "
            "checked: that needs the chapter plans (.work/*.plan.json)."
        )
    return text, " ".join(notes), True


def _escalation_fail(stats: dict, findings: list[Finding]) -> str:
    text = (
        "The protagonist's power does not progress the way the story needs. This is "
        "structural: the bundle is not shippable until the prose is fixed."
    )
    start, end, expected = (str(_stat(stats, k, "")) for k in ("start", "end", "expected_end"))
    if start and end:
        text += f" The recorded tiers run from {start} to {end}"
        text += f", against a planned {expected}." if expected and expected != end else "."
    return text


ESCALATION = GateSpec(
    title="Power progression",
    measures=(
        "The protagonist's tier, as each chapter's prose established it: it must never "
        "fall, must rise in every arc and wherever a chapter's plan climbs a rung, and "
        "must end where the outline planned."
    ),
    severity=STRUCTURAL,
    passed=_escalation_pass,
    failed=_escalation_fail,
    rules=(
        _rule(
            r"^tier regresses from (?P<a>.+) in (?P<prev>\S+) to (?P<b>.+)$",
            lambda m, w: (
                f"{w or 'A chapter'}: the protagonist falls back from "
                f"{m['a']} (held in {m['prev']}) to {m['b']}."
            ),
        ),
        _rule(
            r"^arc (?P<arc>\S+) ends at the tier it opened on$",
            lambda m, w: f"Arc {m['arc']} ends on the tier it began on: it has no power climb.",
        ),
        _rule(
            r"^no ledger tier recorded$",
            lambda m, w: (
                f"{w or 'A chapter'}: no tier was recorded for this chapter, "
                "so its place on the ladder is unknown."
            ),
        ),
        _rule(
            r"^tier " + _q("t") + r" is not on the ladder .*$",
            lambda m, w: (
                f"{w or 'A chapter'}: records the tier {_phrase(m['t'])}, "
                "which is not a rung of the power ladder."
            ),
        ),
        _rule(
            r"^the plan crosses from (?P<a>.+?) to (?P<b>.+?) here, but the prose never "
            r"rises: the record still reads (?P<c>.+)$",
            lambda m, w: (
                f"{w or 'A chapter'}: its plan climbs from {m['a']} to {m['b']}, but the "
                f"prose never rises — the record still reads {m['c']}. The chapter must "
                "be rewritten to make the climb it was planned to. This fails the story "
                "whatever the gate policy: the run's one rewrite for it was skipped under "
                "--gate-failure warn or fail, or with the regeneration budget spent, or "
                "did not land, and the gate rounds never rewrite for a structural gate."
            ),
        ),
        # "This bundle", not "the story": for an earlier part the planned end
        # is that part's own last arc, not the story's.
        _rule(
            r"^ends at tier " + _q("a") + r" but the outline plans (?P<arc>.+?) to end "
            r"at " + _q("b") + r"$",
            lambda m, w: (
                f"This bundle ends at {_unquote(m['a'])}"
                f"{' (' + w + ')' if w else ''}, but the outline planned {m['arc']} to "
                f"finish at {_unquote(m['b'])}."
            ),
        ),
    ),
)


# thread closure ---------------------------------------------------------------


def _threads_pass(stats: dict) -> tuple[str, str, bool]:
    closed = int(_stat(stats, "closed", 0))
    text = "Every question owed by this point is answered on the page"
    text += f": {closed} answered, each by a scene that exists." if closed else "."
    notes = []
    deferred = int(_stat(stats, "deferred_to_a_later_part", 0))
    if deferred:
        notes.append(
            f"{deferred} more {_plural(deferred, 'is', 'are')} due in a later part, so "
            f"{_plural(deferred, 'it is', 'they are')} not owed yet."
        )
    loose = int(_stat(stats, "unregistered_left_open", 0))
    if loose:
        notes.append(
            f"{loose} smaller {_plural(loose, 'question')} the prose raised along the "
            f"way {_plural(loose, 'is', 'are')} still open; the outline never promised "
            f"{_plural(loose, 'it', 'them')}, so {_plural(loose, 'it is', 'they are')} "
            "not owed."
        )
    return text, " ".join(notes), True


def _threads_fail(stats: dict, findings: list[Finding]) -> str:
    return (
        "Questions the story promised to answer are still open, or answered too late. "
        "This is structural: the bundle is not shippable until the prose closes them."
    )


THREAD_CLOSURE = GateSpec(
    title="Promised answers",
    measures=(
        "Every question the outline registered must be answered in the prose by its "
        "deadline, citing the scene that answers it."
    ),
    severity=STRUCTURAL,
    passed=_threads_pass,
    failed=_threads_fail,
    rules=(
        _rule(
            r"^thread " + _q("t") + r" is marked closed with no resolving scene$",
            lambda m, w: (
                f"{_label(m['t'])} is marked answered, but no scene is named as the answer."
            ),
        ),
        _rule(
            r"^thread "
            + _q("t")
            + r" cites resolving scene "
            + _q("s")
            + r", which is not in the script$",
            lambda m, w: (
                f"{_label(m['t'])} is said to be answered in scene "
                f"{_unquote(m['s'])}, which is not in the script — it may have been "
                "deleted or renumbered."
            ),
        ),
        _rule(
            r"^thread " + _q("t") + r" resolves in (?P<a>\S+) but was due by (?P<d>\S+)$",
            lambda m, w: (
                f"{_label(m['t'])} is answered in {m['a']}{_in(w)}, after its "
                f"deadline of {m['d']}."
            ),
        ),
        _rule(
            r"^thread " + _q("t") + r" is still " + _q("s") + r"$",
            lambda m, w: (
                f"{_label(m['t'])} is still {_unquote(m['s'])} — the outline "
                "promised an answer by now."
            ),
        ),
    ),
)


# name collision --------------------------------------------------------------


def _names_pass(stats: dict) -> tuple[str, str, bool]:
    checked = int(_stat(stats, "checked", 0))
    if not checked:
        return (
            "Nothing to check against: no protected names were loaded when this "
            "report was written.",
            "",
            False,
        )
    return (
        f"No name from the protected list ({checked} "
        f"{_plural(checked, 'entry', 'entries')}) appears anywhere it was looked for.",
        "",
        True,
    )


def _names_fail(stats: dict, findings: list[Finding]) -> str:
    text = (
        f"Names from the protected list of published works appear in the story "
        f"({len(findings)} {_plural(len(findings), 'place')}). Change them before "
        "publishing."
    )
    # A title or a cliffhanger comes from the chapter plan: the finding names
    # no chapter, so no prose rewrite is queued for it, and none would help.
    planned = ("in the script title", "in the title of ", "in the cliffhanger of ")
    if any(any(p in f.raw for p in planned) for f in findings):
        text += (
            " A name in a title or a cliffhanger comes from the plan, not the prose, so "
            "no rewrite fixes it: edit script.json and re-validate."
        )
    return text


NAME_COLLISION = GateSpec(
    title="Protected names",
    measures=(
        "Every name in the title, the chapter titles and cliffhangers, the narration, the "
        "image prompts and the cast, against the protected-names list (its allowlist "
        "excepted)."
    ),
    severity=SOFT,
    passed=_names_pass,
    failed=_names_fail,
    rules=(
        _rule(
            r"^protected name " + _q("n") + r" in narration$",
            lambda m, w: (
                f"{('Scene ' + w) if w else 'A scene'} uses the protected "
                f"name {_phrase(m['n'])}."
            ),
        ),
        _rule(
            r"^protected name " + _q("n") + r" in the image prompt$",
            lambda m, w: (
                f"{('Scene ' + w + chr(39) + 's') if w else 'A scene' + chr(39) + 's'} "
                f"image prompt uses the protected name {_phrase(m['n'])}."
            ),
        ),
        _rule(
            r"^protected name " + _q("n") + r" in the script title$",
            lambda m, w: f"The story's title uses the protected name {_phrase(m['n'])}.",
        ),
        _rule(
            r"^protected name " + _q("n") + r" in the title of (?P<ch>\S+)$",
            lambda m, w: (
                f"The title of {m['ch']} uses the protected name {_phrase(m['n'])}; it "
                "goes on the chapter's title card."
            ),
        ),
        _rule(
            r"^protected name " + _q("n") + r" in the cliffhanger of (?P<ch>\S+)$",
            lambda m, w: (
                f"The cliffhanger of {m['ch']} uses the protected name {_phrase(m['n'])}."
            ),
        ),
        _rule(
            r"^cast member " + _q("n") + r" is a protected name$",
            lambda m, w: f"The cast member {_phrase(m['n'])} has a protected name.",
        ),
    ),
)


# banned phrases ----------------------------------------------------------------


BANNED_PHRASES = GateSpec(
    title="Stock phrases",
    measures="Narration against the list of phrases that mark text as machine-written.",
    severity=SOFT,
    passed=lambda stats: ("None of the banned stock phrases appear.", "", True),
    failed=lambda stats, findings: (
        f"{int(_stat(stats, 'hits', len(findings)))} "
        f"{_plural(int(_stat(stats, 'hits', len(findings))), 'use')} of banned stock "
        "phrases — the tells that make narration sound machine-written."
    ),
    rules=(
        _rule(
            r"^banned phrase " + _q("p") + r"$",
            lambda m, w: f"{('Scene ' + w) if w else 'A scene'} uses {_phrase(m['p'])}.",
        ),
    ),
)


# repetition --------------------------------------------------------------------


def _repetition_pass(
    stats: dict, *, part: bool = False, not_judged: list[str] | None = None
) -> tuple[str, str, bool]:
    """Repetition is judged on each bundle's own narration — a part of a
    story on its own, not the whole story — so a part's note is the part's.

    Whether the overall ratio was judged is the report's own word
    (`not_judged`) when it carries one, and read from `ratio_applied` only
    in a report from before it.
    """
    total = int(_stat(stats, "total_ngrams", 0))
    text = "No five-word phrase recurs more often than allowed"
    text += f" across {total:,} phrases." if total else "."
    note = ""
    if not_judged is not None:
        if _stat(stats, "ratio_applied", False):
            ratio = _stat(stats, "ratio")
            if isinstance(ratio, (int, float)):
                text += f" Repeated phrasing is {ratio:.2%} of the text."
        note = " ".join(not_judged_sentence(line, part=part) for line in not_judged)
    elif _stat(stats, "ratio_applied", False):
        ratio = _stat(stats, "ratio")
        if isinstance(ratio, (int, float)):
            text += f" Repeated phrasing is {ratio:.2%} of the text."
    else:
        whose = "this part" if part else "the story"
        note = (
            f"The overall share of repeated phrasing was not judged: {whose} is too "
            "short for it to mean anything, so only the per-phrase limit applied."
        )
    return text, note, True


def _repetition_fail(stats: dict, findings: list[Finding]) -> str:
    over = int(_stat(stats, "over_threshold", 0))
    if over:
        return (
            f"{over} five-word {_plural(over, 'phrase recurs', 'phrases recur')} too "
            "often. Repetition is the surest sign to a listener that narration is "
            "machine-written; the fix is to rewrite the chapters holding most copies."
        )
    return (
        "Too much of the text is repeated phrasing. Repetition is the surest sign to "
        "a listener that narration is machine-written."
    )


REPETITION = GateSpec(
    title="Repeated phrases",
    measures="How often the same five-word phrase recurs across all the narration.",
    severity=SOFT,
    passed=_repetition_pass,
    failed=_repetition_fail,
    scoped=True,
    judged=True,
    rules=(
        _rule(
            r"^\d+-gram " + _q("g") + r" appears (?P<n>\d+)x \(max (?P<m>\d+)\), "
            r"(?P<h>\d+) of them here$",
            lambda m, w: (
                f"{_phrase(m['g'])} appears {m['n']} times (the limit is "
                f"{m['m']}); {m['h']} of them {'is' if m['h'] == '1' else 'are'}"
                f"{_in(w) or ' here'}."
            ),
        ),
        _rule(
            r"^repetition ratio (?P<r>[\d.]+%) exceeds (?P<m>[\d.]+%)$",
            lambda m, w: (
                f"{m['r']} of the text is repeated phrasing, above the {m['m']} limit."
            ),
        ),
    ),
)


# duration ----------------------------------------------------------------------


def _duration_numbers(stats: dict) -> tuple[str, str, float | None]:
    delta = _stat(stats, "delta")
    return (
        fmt_seconds(_stat(stats, "actual_s", 0)),
        fmt_seconds(_stat(stats, "target_s", 0)),
        float(delta) if isinstance(delta, (int, float)) else None,
    )


#: The target is narration time: the requested running time less what
#: assembly adds (title cards, crossfades), so it reads shorter than the
#: duration the operator asked for, and the sentence says which it is.
_PLANNED = "of narration planned"


def _duration_pass(stats: dict) -> tuple[str, str, bool]:
    actual, target, delta = _duration_numbers(stats)
    off = f" ({delta:+.1%})" if delta is not None else ""
    return (
        f"The narration runs about {actual} against the {target} {_PLANNED}{off}, "
        "within tolerance.",
        "",
        True,
    )


def _duration_fail(stats: dict, findings: list[Finding]) -> str:
    actual, target, delta = _duration_numbers(stats)
    if delta is None:
        return f"The narration runs about {actual} against the {target} {_PLANNED}."
    direction = "long" if delta > 0 else "short"
    return (
        f"The narration runs about {actual} against the {target} {_PLANNED} — "
        f"{abs(delta):.0%} too {direction}. The video will run "
        f"{'longer' if delta > 0 else 'shorter'} than asked."
    )


DURATION = GateSpec(
    title="Running time",
    measures="The narration's projected length against the running time the plan asked for.",
    severity=SOFT,
    passed=_duration_pass,
    failed=_duration_fail,
    rules=(
        _rule(
            r"^narration projects to (?P<a>\d+)s against a target of (?P<t>\d+)s "
            r"\((?P<d>[^)]*)\) \S+ too (?P<dir>long|short)(?P<rest>.*)$",
            lambda m, w: (
                f"Projected at {fmt_seconds(m['a'])} against "
                f"{fmt_seconds(m['t'])} ({m['d']}), too {m['dir']}."
                + (
                    " Every chapter is near its planned length, so the gap comes from how "
                    "many chapters this part has — the arc split decided that, and "
                    "rewriting chapters cannot change it."
                    if "chapter count" in m["rest"]
                    else ""
                )
            ),
        ),
        # "Its share", the engine's word: the planned chapter length on the
        # generate path, but an equal split of the target under `validate`,
        # and the finding does not say which.
        _rule(
            r"^chapter projects to (?P<a>\d+)s against a (?P<s>\d+)s share$",
            lambda m, w: (
                f"{w or 'A chapter'} runs about {fmt_seconds(m['a'])} against "
                f"its {fmt_seconds(m['s'])} share of the target."
            ),
        ),
    ),
)


# sentence openers --------------------------------------------------------------


def _openers_pass(stats: dict, *, not_judged: list[str] | None = None) -> tuple[str, str, bool]:
    """Whether the share was judged at all is the report's own word
    (`not_judged`), and read from the `skipped` stat only in a report from
    before it."""
    sentences = int(_stat(stats, "sentences", 0))
    if not_judged:
        return " ".join(not_judged_sentence(line) for line in not_judged), "", False
    if not_judged is None and _stat(stats, "skipped"):
        return (
            f"Not measured: {sentences} {_plural(sentences, 'sentence')} is too few "
            "for the share of any one opening word to mean anything.",
            "",
            False,
        )
    worst = _stat(stats, "worst_share")
    if isinstance(worst, (int, float)):
        return (
            f"Sentence openings are varied: the most common first word begins "
            f"{worst:.1%} of {sentences:,} sentences.",
            "",
            True,
        )
    return "Sentence openings are varied.", "", True


def _openers_fail(stats: dict, findings: list[Finding]) -> str:
    text = (
        "Too many sentences begin the same way — the narration will sound repetitive "
        "read aloud."
    )
    worst = _stat(stats, "worst_share")
    if isinstance(worst, (int, float)):
        text += f" The most common opening word starts {worst:.1%} of sentences."
    # A severe skew (`regenerate`) is addressed to the chapters using the
    # dominant opener most, each a finding naming its chapter, and the gate
    # rounds rewrite those (PRD 6.8 gate 7).
    if _stat(stats, "regenerate"):
        named = list(dict.fromkeys(f.chapter for f in findings if f.chapter))
        text += (
            " The skew is severe enough to rewrite for: a generation run's gate rounds "
            "rewrite the chapters using that word most"
            + (f" ({', '.join(named)})" if named else "")
            + ", within the run's regeneration budget, and measure again — none under "
            "--gate-failure warn or fail. A skew still shown here outlasted those rewrites or "
            "the budget; validate only reports it."
        )
    return text


SENTENCE_OPENERS = GateSpec(
    title="Sentence openings",
    measures="How often sentences begin with the same word.",
    severity=SOFT,
    passed=_openers_pass,
    failed=_openers_fail,
    rules=(
        _rule(
            r"^(?P<s>[\d.]+%) of sentences open with "
            + _q("w")
            + r" \((?P<c>\d+) of (?P<t>\d+)\)$",
            # Named to a chapter, it is that chapter's own share of the
            # dominant opener: one the gate rounds rewrite.
            lambda m, w: (
                (f"In {w}, " if w else "")
                + f"{_phrase(m['w'])} opens {m['s']} of sentences ({m['c']} of {m['t']})."
            ),
        ),
    ),
    judged=True,
)


# pacing -----------------------------------------------------------------------


def _pacing_pass(stats: dict) -> tuple[str, str, bool]:
    cv, floor, mean = (_stat(stats, k) for k in ("cv", "floor", "mean_words"))
    if not isinstance(floor, (int, float)) or not isinstance(cv, (int, float)):
        return "Not measured: too few scenes for their lengths to vary.", "", False
    text = (
        f"Scene lengths vary enough to keep the pacing alive (a variation of {cv:.2f} "
        f"against a floor of {floor:.2f}"
    )
    if isinstance(mean, (int, float)):
        text += f"; scenes average {mean:.0f} words"
    return text + ").", "", True


def _pacing_fail(stats: dict, findings: list[Finding]) -> str:
    text = "Scene lengths are too uniform — the narration will sound metronomic."
    cv, floor = _stat(stats, "cv"), _stat(stats, "floor")
    if isinstance(cv, (int, float)) and isinstance(floor, (int, float)):
        text += f" Their variation is {cv:.2f}, below the floor of {floor:.2f}."
    return text


PACING_VARIANCE = GateSpec(
    title="Pacing",
    measures=(
        "How much scene lengths vary. Scenes all of a length make hours of narration "
        "sound metronomic."
    ),
    severity=SOFT,
    passed=_pacing_pass,
    failed=_pacing_fail,
    rules=(
        _rule(
            r"^scene-length coefficient of variation .*Scenes average (?P<m>\d+) words "
            r"against a (?P<b>[\d-]+) band$",
            lambda m, w: (
                f"Scenes average {m['m']} words within a {m['b']}-word band. "
                "Using more of the band — some scenes much shorter, some much longer — is "
                "what fixes this."
            ),
        ),
    ),
)


# cliffhangers -----------------------------------------------------------------


def _cliff_pass(stats: dict) -> tuple[str, str, bool]:
    if "with_cliffhanger" not in stats:
        return "Not checked: this run did not require cliffhangers.", "", False
    n = int(_stat(stats, "with_cliffhanger", 0))
    exempt = _stat(stats, "last_exempt")
    if exempt is False:
        # A part the story continues past: its last chapter carries a viewer
        # into the next video, so it was judged too.
        return (
            f"Every chapter ends on a cliffhanger, the last included: the story goes on "
            f"in the next part ({n} {_plural(n, 'chapter')}).",
            "",
            True,
        )
    note = ""
    if exempt is None:
        # A report from before the story side said which: the last chapter of
        # this bundle was exempt whether or not the story went on past it.
        note = (
            "This report predates the record of whether the story goes on past this "
            "bundle, so its last chapter was not judged even if it is a part's."
        )
    # Otherwise (`last_exempt`) the last is the story's own.
    return (
        f"Every chapter but the last ends on a cliffhanger ({n} {_plural(n, 'chapter')}).",
        note,
        True,
    )


def _cliff_fail(stats: dict, findings: list[Finding]) -> str:
    chapters = [f.chapter for f in findings if f.chapter]
    named = f": {', '.join(chapters)}" if chapters else ""
    n = len(chapters) or len(findings)
    return (
        f"{n} {_plural(n, 'chapter ends', 'chapters end')} without a cliffhanger{named}. "
        "A viewer has less reason to stay for the next chapter. The hook comes from "
        "the chapter plan, so rewriting the prose does not add one."
    )


CLIFFHANGERS = GateSpec(
    title="Chapter endings",
    measures=(
        "Every chapter but the story's last should end on a hook that earns the next "
        "one — a part's last chapter included, when the story goes on past it."
    ),
    severity=SOFT,
    passed=_cliff_pass,
    failed=_cliff_fail,
    rules=(
        _rule(
            r"^chapter has no cliffhanger$",
            lambda m, w: f"{w or 'A chapter'} has no cliffhanger.",
        ),
    ),
)


# cast discipline --------------------------------------------------------------


def _cast_pass(stats: dict) -> tuple[str, str, bool]:
    counts = [(t, stats.get(t)) for t in ("principal", "recurring", "minor")]
    listed = ", ".join(f"{n} {t}" for t, n in counts if isinstance(n, int))
    return ("The cast is within its caps" + (f": {listed}." if listed else "."), "", True)


CAST_DISCIPLINE = GateSpec(
    title="Cast size",
    measures="How many characters sit in each tier, against the caps.",
    severity=SOFT,
    passed=_cast_pass,
    failed=lambda stats, findings: (
        "The cast is larger than its caps allow. More principal characters mean more "
        "reference art to keep consistent, and a story that is harder to follow."
    ),
    rules=(
        _rule(
            r"^(?P<n>\d+) (?P<tier>\w+) characters exceeds the cap of (?P<c>\d+)$",
            lambda m, w: f"{m['n']} {m['tier']} characters, above the cap of {m['c']}.",
        ),
    ),
)


#: Every gate `mnp_story.gates` emits, in its evaluation order (PRD 6.8).
CATALOGUE: dict[str, GateSpec] = {
    "escalation": ESCALATION,
    "thread_closure": THREAD_CLOSURE,
    "name_collision": NAME_COLLISION,
    "banned_phrases": BANNED_PHRASES,
    "repetition": REPETITION,
    "duration": DURATION,
    "sentence_openers": SENTENCE_OPENERS,
    "pacing_variance": PACING_VARIANCE,
    "cliffhangers": CLIFFHANGERS,
    "cast_discipline": CAST_DISCIPLINE,
}


# -- one gate --------------------------------------------------------------------


@dataclass(frozen=True)
class GateView:
    name: str
    title: str
    measures: str
    severity: str
    status: str
    summary: str
    findings: list[Finding] = field(default_factory=list)
    #: A caveat that belongs with the summary.
    note: str = ""
    #: Whether this module knows the gate.
    known: bool = True
    #: Findings the report left out: it keeps the first 20 of each gate.
    truncated: bool = False

    @property
    def chapters(self) -> list[str]:
        seen: list[str] = []
        for finding in self.findings:
            if finding.chapter and finding.chapter not in seen:
                seen.append(finding.chapter)
        return seen

    @property
    def severity_label(self) -> str:
        return {STRUCTURAL: "Structural", SOFT: "Soft"}.get(self.severity, "Unclassified")

    @property
    def status_label(self) -> str:
        return {PASSED: "Passed", FAILED: "Failed", NOT_CHECKED: "Not checked"}.get(
            self.status, "Unknown"
        )


def translate_finding(raw: object, spec: GateSpec | None) -> Finding:
    text = str(raw)
    where = None
    message = text
    match = _WHERE.match(text)
    if match:
        where = match["where"].strip() or None
        message = match["msg"].strip()
    chapter = where if where and _CHAPTER.match(where) else None
    for pattern, render in spec.rules if spec else ():
        found = pattern.match(message)
        if found:
            return Finding(where=where, chapter=chapter, text=render(found, where), raw=text)
    shown = f"{where}: {message}" if where else message
    return Finding(where=where, chapter=chapter, text=shown, raw=text, translated=False)


def translate_gate(entry: dict, *, part: bool = False) -> GateView:
    """One entry of a report's `gates` list, in words. `part` when the bundle
    is one part of a story in several, for the gates judged per bundle."""
    name = str(entry.get("name") or "unnamed")
    spec = CATALOGUE.get(name)
    stats = entry.get("stats") if isinstance(entry.get("stats"), dict) else {}
    raw_findings = entry.get("findings") if isinstance(entry.get("findings"), list) else []
    findings = [translate_finding(f, spec) for f in raw_findings]
    severity = str(entry.get("severity") or (spec.severity if spec else UNKNOWN))
    if severity not in (STRUCTURAL, SOFT):
        severity = UNKNOWN
    passed = entry.get("passed")
    truncated = len(raw_findings) >= 20
    not_judged = _not_judged_of(entry)
    # Said on the gate whatever its spec makes of it, unless the spec's own
    # sentence already says it (`GateSpec.judged`).
    judged_note = " ".join(not_judged_sentence(line, part=part) for line in not_judged or [])

    if spec is None:
        title = name.replace("_", " ").capitalize()
        if passed is True:
            status, summary = PASSED, "The story engine reports that this check passed."
        elif passed is False:
            status, summary = (
                FAILED,
                "The story engine reports that this check failed. Its findings are "
                "shown as the engine wrote them.",
            )
        else:
            status, summary = NOT_CHECKED, "The report does not say whether this check passed."
        return GateView(
            name=name,
            title=title,
            measures="This version of mnp-web has no description of this check.",
            severity=severity,
            status=status,
            summary=summary,
            findings=findings,
            note=judged_note,
            known=False,
            truncated=truncated,
        )

    if passed is not True and passed is not False:
        summary, note, status = (
            "The report does not say whether this check passed.",
            "",
            NOT_CHECKED,
        )
    else:
        # A stat of the wrong type is a hand edit or a newer engine; either
        # way it is one gate's sentence that cannot be written, not a page
        # that fails — so the gate is shown as the unknown ones are.
        try:
            if passed:
                extra: dict = {"part": part} if spec.scoped else {}
                if spec.judged:
                    extra["not_judged"] = not_judged
                summary, note, measured = spec.passed(stats, **extra)
                status = PASSED if measured else NOT_CHECKED
                if not spec.judged and judged_note:
                    note = f"{note} {judged_note}".strip()
            else:
                # A failure on one rule still says which rules were not judged.
                summary, note, status = spec.failed(stats, findings), judged_note, FAILED
        except (TypeError, ValueError, AttributeError):
            summary, note, status = (
                f"The story engine reports that this check "
                f"{'passed' if passed else 'failed'}; its figures are not in a form "
                "this version of mnp-web can read, so its findings are shown as "
                "the engine wrote them.",
                "",
                PASSED if passed else FAILED,
            )
    return GateView(
        name=name,
        title=spec.title,
        measures=spec.measures,
        severity=severity,
        status=status,
        summary=summary,
        findings=findings,
        note=note,
        truncated=truncated,
    )


def missing_gate(name: str, not_run: Sequence[str] = ()) -> GateView:
    """A catalogued gate the report does not contain — with the report's own
    reason when it gives one (`gates_not_run`: `name_collision: no
    protected-names list was loaded…`)."""
    spec = CATALOGUE[name]
    reason = next((r.split(":", 1)[1].strip() for r in not_run if r.startswith(f"{name}:")), "")
    summary = (
        f"Not checked: {reason}. A gate that did not run is not a gate that passed."
        if reason
        else "Not in this report, so it did not run — its evidence was missing. A gate "
        "that did not run is not a gate that passed."
    )
    return GateView(
        name=name,
        title=spec.title,
        measures=spec.measures,
        severity=spec.severity,
        status=NOT_CHECKED,
        summary=summary,
    )


# -- the whole report ------------------------------------------------------------


@dataclass
class Budget:
    used: int | None
    allowed: int | None
    exhausted: bool
    skipped: list[str]
    sentence: str


@dataclass
class Contradiction:
    chapter: str | None
    scene: str | None
    claim: str
    conflicts_with: str
    suggested_fix: str


@dataclass
class GateReport:
    #: From `bundle.json`: the current stamp.
    verdict: str | None
    #: Which file the gate detail came from, or None when there is none.
    source: str | None = None
    #: Whether that detail describes the current stamp.
    current: bool = True
    source_note: str = ""
    gates: list[GateView] = field(default_factory=list)
    #: The report's own words on what it could not check.
    not_run: list[str] = field(default_factory=list)
    budget: Budget | None = None
    #: On this bundle's chapters. The report is story-wide: every part of a
    #: story carries every part's.
    contradictions: list[Contradiction] = field(default_factory=list)
    #: On chapters not in this bundle — another part's, or one cut since.
    contradictions_elsewhere: list[Contradiction] = field(default_factory=list)
    #: Chapters that kept a major contradiction, as sentences — from the
    #: count and the warnings when the report predates the detailed list.
    contradiction_lines: list[str] = field(default_factory=list)
    contradiction_lines_elsewhere: list[str] = field(default_factory=list)
    #: This bundle's chapters the consistency audit read, or None when the
    #: report predates that record — and then "no contradictions" may mean
    #: that none were looked for.
    audited: list[str] | None = None
    #: This bundle's chapters it did not read.
    not_audited: list[str] = field(default_factory=list)
    #: Whether the run's own record (`quality_report.json`) is here at all.
    #: Without it, no contradictions is "not recorded", never "none".
    has_run_record: bool = False
    #: What the verdict was reached under (`gate_settings`: policy, caps,
    #: tolerance, list sizes), when the report records it.
    settings: dict | None = None
    #: The bundle's stamp no longer vouches for it: the verdict stands for the
    #: script as it was, and nothing here may say it can be produced
    #: (`VERDICTS_STALE`).
    stale: bool = False
    #: Why, as `library.StaleReason.kind` classifies it (`STALE_WHY`).
    stale_why: str | None = None
    #: What `validate` noted about the scenes' looks (`variant_notes`), from
    #: `validation_report.json`; None when the detail is not a validation's,
    #: or predates the notes — the run itself computes every look.
    looks: list[LookNote] | None = None
    #: The run's record, story-wide: gate 10's demotions (None when the report
    #: predates them), the ledger's compactions, the reconciliation audit of
    #: parallel arcs, and every `regen-chapter`.
    demotions: list[Demotion] | None = None
    #: Gate 10's promotions, likewise (None when the report predates them).
    promotions: list[Promotion] | None = None
    #: What `validate` noted gate 10 would promote on this bundle's own
    #: scenes (`cast_promotable`), from `validation_report.json`; None when
    #: the detail is not a validation's, or predates the note.
    promotable: list[Promotion] | None = None
    compaction: str | None = None
    reconciliation: Reconciliation | None = None
    regenerated: list[Regeneration] | None = None
    regenerated_elsewhere: list[Regeneration] = field(default_factory=list)
    #: This bundle's own: each character whose looks outnumbered what a
    #: bundle carries, and what it carries (`looks`); None when the report
    #: predates the record.
    looks_carried: list[LooksCarried] | None = None

    @property
    def verdict_title(self) -> str:
        return verdict_title(self.verdict)

    @property
    def structural_unchecked(self) -> list[GateView]:
        return self._where(STRUCTURAL, NOT_CHECKED)

    @property
    def verdict_sentence(self) -> str:
        if self.stale:
            return verdict_sentence(self.verdict, stale=True, why=self.stale_why)
        unchecked = len(self.structural_unchecked)
        if self.verdict == "pass_with_warnings" and self.current and unchecked:
            n = f"{unchecked} {_plural(unchecked, 'structural check')}"
            return _UNVERIFIED.format(n=n)
        if (
            self.verdict == "pass_with_warnings"
            and self.current
            and not self.failed
            and (self.not_checked or self.not_run)
        ):
            count = len(self.not_checked) + len(self.not_run)
            return _NOT_ALL_CHECKED.format(n=f"{count} {_plural(count, 'check')}")
        return verdict_sentence(self.verdict)

    @property
    def settings_line(self) -> str:
        """The recorded gate settings, in a line, or ""."""
        s = self.settings or {}
        parts: list[str] = []
        policy = s.get("policy")
        if isinstance(policy, str) and policy:
            parts.append(f"policy {policy}")
        tolerance = s.get("duration_tolerance")
        if isinstance(tolerance, (int, float)) and not isinstance(tolerance, bool):
            parts.append(f"running time within {tolerance:.0%}")
        principal = s.get("max_principal")
        if isinstance(principal, int) and not isinstance(principal, bool):
            parts.append(f"at most {principal} principal {_plural(principal, 'character')}")
        phrases = s.get("banned_phrases")
        if isinstance(phrases, int) and not isinstance(phrases, bool):
            source = s.get("banned_phrases_file")
            parts.append(
                f"{phrases} banned {_plural(phrases, 'phrase')}"
                + (" (the packaged list)" if not source else f" from {source}")
            )
        names = s.get("protected_names")
        if isinstance(names, int) and not isinstance(names, bool):
            parts.append(
                f"{names} protected {_plural(names, 'name')}"
                if names
                else "no protected names, so the name check did not run"
            )
        return "; ".join(parts)

    def _where(self, severity: str, status: str) -> list[GateView]:
        return [g for g in self.gates if g.severity == severity and g.status == status]

    @property
    def structural_failed(self) -> list[GateView]:
        return self._where(STRUCTURAL, FAILED)

    @property
    def soft_failed(self) -> list[GateView]:
        return [g for g in self.gates if g.status == FAILED and g.severity != STRUCTURAL]

    @property
    def failed(self) -> list[GateView]:
        return self.structural_failed + self.soft_failed

    @property
    def passed(self) -> list[GateView]:
        return [g for g in self.gates if g.status == PASSED]

    @property
    def not_checked(self) -> list[GateView]:
        return [g for g in self.gates if g.status == NOT_CHECKED]

    @property
    def headline(self) -> str:
        """One line: what failed, what passed, what was not checked."""
        parts = []
        if self.structural_failed:
            parts.append(f"{len(self.structural_failed)} structural failed")
        if self.soft_failed:
            parts.append(f"{len(self.soft_failed)} soft failed")
        if self.passed:
            parts.append(f"{len(self.passed)} passed")
        unchecked = len(self.not_checked)
        if unchecked:
            parts.append(f"{unchecked} not checked")
        return ", ".join(parts)


def _when(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _same(a: datetime | None, b: datetime | None) -> bool:
    return a is not None and b is not None and abs((a - b).total_seconds()) <= SAME_MOMENT_S


def same_moment(a: object, b: object) -> bool:
    """Whether two stamps (datetimes or ISO strings) describe the same act:
    a report and the stamp it was written with."""
    return _same(_when(a), _when(b))


def _stamp(when: datetime | None) -> str:
    return when.strftime("%Y-%m-%d %H:%M UTC") if when else "an unknown time"


def gate_report(
    *,
    verdict: str | None,
    validated_at: datetime | None,
    generated_at: datetime | None,
    quality: dict | None,
    validation: dict | None,
    chapters: Sequence[str] = (),
    stale: bool = False,
    stale_why: str | None = None,
    names: Mapping[str, str] | None = None,
    part: bool = False,
) -> GateReport:
    """The gate report for one bundle, from whichever file describes its stamp.

    `validation_report.json` is current when its own `validated_at` is the
    manifest's; `quality_report.json` is current when the bundle has not been
    re-stamped since the run wrote it (`validated_at` is `generated_at`).
    Otherwise the newest detail on disk is shown, marked as older than the
    verdict — never passed off as its reasons.

    `chapters` are this bundle's: the run's record of contradictions and of
    what was audited is the whole story's, and is split by them. `stale` when
    the bundle's stamp no longer vouches for it (`BundleInfo.stale`), for the
    reason `stale_why` names (`library.StaleReason.kind`). `names` maps the
    script's character ids to names, for the look notes. `part` when the
    bundle is one part of a story in several (`translate_gate`).
    """
    validated_at, generated_at = _when(validated_at), _when(generated_at)
    report = GateReport(verdict=verdict, stale=stale, stale_why=stale_why)
    chosen: dict | None = None

    v_at = _when((validation or {}).get("validated_at"))
    if validation is not None and _same(v_at, validated_at):
        chosen, report.source = validation, "validation_report.json"
        report.source_note = (
            f"From validation_report.json, written by "
            f"{validation.get('validator') or 'mnp-story validate'} at {_stamp(v_at)}: "
            "the check behind the current stamp."
        )
    elif quality is not None and (validated_at is None or _same(validated_at, generated_at)):
        chosen, report.source = quality, "quality_report.json"
        report.source_note = (
            f"From quality_report.json, written when the story was generated "
            f"({_stamp(generated_at)}). The bundle has not been re-checked since."
        )
    elif validation is not None or quality is not None:
        chosen = validation if validation is not None else quality
        report.source = (
            "validation_report.json" if validation is not None else ("quality_report.json")
        )
        report.current = False
        written = v_at if validation is not None else generated_at
        report.source_note = (
            f"This detail was written at {_stamp(written)}, but the bundle was re-checked "
            f"at {_stamp(validated_at)}, so it may not describe the current script. The "
            "verdict above is the current one; `mnp-story validate` on this bundle "
            "writes a fresh report."
        )

    if chosen is not None:
        entries = _list(chosen.get("gates"))
        report.gates = [translate_gate(e, part=part) for e in entries if isinstance(e, dict)]
        named = {g.name for g in report.gates}
        reasons = [
            str(r) for r in _list(chosen.get("gates_not_run", chosen.get("not_checked")))
        ]
        missing = [n for n in CATALOGUE if n not in named]
        report.gates += [missing_gate(n, reasons) for n in missing]
        # A reason that is a missing gate's is said on that gate, once.
        report.not_run = [r for r in reasons if not any(r.startswith(f"{n}:") for n in missing)]
        settings = chosen.get("gate_settings")
        report.settings = settings if isinstance(settings, dict) else None
        if report.source == "validation_report.json" and "variant_notes" in chosen:
            report.looks = look_notes(chosen.get("variant_notes"), names)
        if report.source == "validation_report.json":
            report.promotable = promotions(chosen, key="cast_promotable", names=names)

        said = chosen.get("verdict")
        if report.current and verdict is not None and said is not None and said != verdict:
            # A report written before the story side recorded the run's
            # policy said what the default policy would stamp. The same
            # findings, soft failures only, stamped `fail`: that is
            # `--gate-failure fail`, not a report about another script.
            policy_only = (
                report.source == "quality_report.json"
                and (said, verdict) == ("pass_with_warnings", "fail")
                and report.soft_failed
                and not report.structural_failed
            )
            if policy_only:
                report.source_note += (
                    f" It says {said!r} where bundle.json records {verdict!r}: the same "
                    "findings, judged under a policy that fails soft checks too "
                    "(generate --gate-failure fail)."
                )
            else:
                report.current = False
                report.source_note += (
                    f" It says {said!r} where bundle.json records {verdict!r}; the "
                    "bundle's is the current stamp."
                )

    # The run's own record, whichever file the gates came from: `validate`
    # re-checks the gates but not the budget or the audit, so these always
    # describe the generation run.
    if quality is not None:
        report.has_run_record = True
        report.budget = budget(quality)
        split = contradictions(quality, chapters)
        report.contradictions, report.contradiction_lines = split.here, split.lines
        report.contradictions_elsewhere = split.elsewhere
        report.contradiction_lines_elsewhere = split.lines_elsewhere
        report.audited, report.not_audited = audit_coverage(quality, chapters)
        report.demotions = demotions(quality)
        report.promotions = promotions(quality)
        report.compaction = compaction(quality)
        report.reconciliation = reconciliation(quality, chapters)
        report.looks_carried = looks_carried(quality)
        regens = regenerations(quality, chapters)
        if regens is not None:
            report.regenerated, report.regenerated_elsewhere = regens
    return report


def _list(value: object) -> list:
    """A report field that should be a list, as one: a hand-edited or newer
    report is shown as far as it reads, never a page that fails."""
    return value if isinstance(value, list) else []


def audit_coverage(
    quality: dict | None, chapters: Sequence[str] = ()
) -> tuple[list[str] | None, list[str]]:
    """`(audited, not_audited)` among `chapters`, from `audited_chapters`.

    `(None, [])` when the report does not say — written before the story side
    recorded it — so a caller can say "none recorded" rather than "none
    found" about an audit that may not have run (`generate --no-audit`).
    """
    recorded = (quality or {}).get("audited_chapters")
    if not isinstance(recorded, list):
        return None, []
    audited = {str(c) for c in recorded}
    if not chapters:
        return sorted(audited, key=_chapter_order), []
    return [c for c in chapters if c in audited], [c for c in chapters if c not in audited]


def names_checked(quality: dict | None) -> int | None:
    """How many protected names the run's own name gate checked against, or
    None when the report does not say. Zero means the premise and name checks
    of `originality_report.json` passed with nothing to match.

    From the gate's own count; else from the settings the run recorded
    (`gate_settings.protected_names`); else zero when the report lists the
    name gate among the gates that did not run — as a run with no list
    reports it now, leaving the gate out of `gates` altogether.
    """
    quality = quality or {}
    for entry in _list(quality.get("gates")):
        if isinstance(entry, dict) and entry.get("name") == "name_collision":
            checked = (entry.get("stats") or {}).get("checked")
            if isinstance(checked, int) and not isinstance(checked, bool):
                return checked
    settings = quality.get("gate_settings")
    if isinstance(settings, dict):
        recorded = settings.get("protected_names")
        if isinstance(recorded, int) and not isinstance(recorded, bool):
            return recorded
    if any(str(r).startswith("name_collision:") for r in _list(quality.get("gates_not_run"))):
        return 0
    return None


def budget(quality: dict) -> Budget | None:
    block = quality.get("regeneration_budget")
    if isinstance(block, dict):
        used, allowed = block.get("used"), block.get("max")
        used = used if isinstance(used, int) else None
        allowed = allowed if isinstance(allowed, int) else None
        skipped = [str(s) for s in _list(block.get("skipped"))]
        exhausted = bool(block.get("exhausted"))
        if used is not None and allowed is not None:
            sentence = (
                f"The run made {used} of the {allowed} chapter "
                f"{_plural(allowed, 'rewrite')} it was allowed."
            )
        else:
            sentence = "The run's rewrite budget is recorded without its figures."
        if exhausted:
            sentence += " The budget ran out."
        if skipped:
            sentence += (
                f" {len(skipped)} {_plural(len(skipped), 'repair was', 'repairs were')} "
                "not made:"
            )
        return Budget(used, allowed, exhausted, skipped, sentence)
    used = quality.get("regenerations")
    if isinstance(used, int):
        return Budget(
            used,
            None,
            False,
            [],
            f"The run made {used} chapter {_plural(used, 'rewrite')}. This report "
            "predates the budget's detail, so its size and any refused repairs are "
            "not recorded.",
        )
    return None


_UNRESOLVED = re.compile(r"^(?P<ch>ch_\d+): (?P<n>\d+) unresolved contradiction")


@dataclass
class Contradictions:
    #: On the chapters asked about (all of them, when none were named).
    here: list[Contradiction] = field(default_factory=list)
    #: On other chapters: another part's, or one no longer in the script.
    elsewhere: list[Contradiction] = field(default_factory=list)
    #: Sentences, for a report that predates the detailed list.
    lines: list[str] = field(default_factory=list)
    lines_elsewhere: list[str] = field(default_factory=list)


def contradictions(quality: dict, chapters: Sequence[str] = ()) -> Contradictions:
    """The majors chapters were accepted with, and sentences for any the report
    only counts — split by `chapters`, as `continuity` splits its notes,
    because the report carries the whole story's in every part."""
    mine = set(chapters)
    out = Contradictions()

    def ours(chapter: str | None) -> bool:
        return not mine or chapter in mine

    for item in _list(quality.get("unresolved_contradictions")):
        if not isinstance(item, dict):
            continue
        found = _finding(item)
        (out.here if ours(found.chapter) else out.elsewhere).append(found)
    if out.here or out.elsewhere:
        return out
    for warning in _list(quality.get("warnings")):
        match = _UNRESOLVED.match(str(warning))
        if match:
            n = int(match["n"])
            # Under `--gate-failure warn` or `fail` the audit buys no rewrite
            # at all (the runner's `NO_REPAIR_POLICIES`).
            policy = next(
                (p for p in ("warn", "fail") if f"--gate-failure {p}" in str(warning)), ""
            )
            why = (
                f"reported and not rewritten (--gate-failure {policy})"
                if policy
                else "after its rewrites ran out"
            )
            line = (
                f"{match['ch']} was accepted with {n} unresolved "
                f"{_plural(n, 'contradiction')} {why}."
            )
            (out.lines if ours(match["ch"]) else out.lines_elsewhere).append(line)
    flagged = quality.get("contradictions_found")
    if not (out.lines or out.lines_elsewhere) and isinstance(flagged, int) and flagged:
        out.lines.append(
            f"{flagged} {_plural(flagged, 'chapter was', 'chapters were')} accepted "
            "with a major contradiction the audit flagged. The report counts them "
            "across the whole story and does not say which chapters."
        )
    return out


def _finding(item: dict) -> Contradiction:
    return Contradiction(
        chapter=str(item.get("chapter_id") or "") or None,
        scene=str(item.get("scene_id") or "") or None,
        claim=str(item.get("claim") or ""),
        conflicts_with=str(item.get("conflicts_with") or ""),
        suggested_fix=str(item.get("suggested_fix") or ""),
    )


def minor_contradictions(
    quality: dict | None, chapters: Sequence[str] = ()
) -> Contradictions | None:
    """The audit's minor findings on the prose as it ships
    (`minor_contradictions`), split by `chapters` as `contradictions` splits
    the majors. Reported, never rewritten (PRD 6.7).

    None when the report predates the list: it kept no minor finding, so
    "none" would be a claim it never made.
    """
    listed = (quality or {}).get("minor_contradictions")
    if not isinstance(listed, list):
        return None
    mine = set(chapters)
    out = Contradictions()
    for item in listed:
        if isinstance(item, dict):
            found = _finding(item)
            (out.here if not mine or found.chapter in mine else out.elsewhere).append(found)
    return out


# -- looks: validate's variant_notes ---------------------------------------------


@dataclass(frozen=True)
class LookNote:
    """One of `validate`'s notes on the scenes' looks (PRD 8.3), in words.
    Notes, never a verdict: the check that wrote them moves nothing."""

    #: The scene it names, or None for a note on a character's own looks.
    scene: str | None
    chapter: str | None
    character: str | None
    text: str
    raw: str
    translated: bool = True


_CID = r"(?P<c>[a-z][a-z0-9_]*)"
_SID = r"(?P<s>\d{4}[a-z]?)"

#: The notes `mnp_story.appearance.variant_notes` writes, pinned by
#: `tests/test_web_reports.py` against the real function.
_LOOK_V1 = re.compile(
    rf"^{_CID}: v1's appearance differs from the character's; every look is drawn from "
    r"`variants`, so make the two the same$"
)
_LOOK_NONE = re.compile(
    rf"^scene {_SID}: {_CID} has (?P<n>\d+) looks and the scene chooses none, so "
    r"production would pick one by chapter$"
)
_LOOK_OLD = re.compile(
    rf"^scene {_SID} \((?P<ch>ch_\d+)\): {_CID} is drawn as (?P<v>v\d+), though "
    r"(?P<w>v\d+) has applied since (?P<since>ch_\d+)$"
)


def look_note(raw: object, names: Mapping[str, str] | None = None) -> LookNote:
    """One variant note in words, naming the character as the script does."""
    text = str(raw)
    names = names or {}

    def who(cid: str) -> str:
        return names.get(cid) or cid

    match = _LOOK_V1.match(text)
    if match:
        return LookNote(
            scene=None,
            chapter=None,
            character=match["c"],
            text=(
                f"{who(match['c'])}'s first look (v1) no longer matches the appearance on "
                "their cast entry. Production draws every look from the list of looks, so "
                "the cast entry's line changes nothing it draws: make the two the same, "
                "in script.json."
            ),
            raw=text,
        )
    match = _LOOK_NONE.match(text)
    if match:
        return LookNote(
            scene=match["s"],
            chapter=None,
            character=match["c"],
            text=(
                f"Scene {match['s']} shows {who(match['c'])}, who has {match['n']} looks, "
                "and names none of them, so production would pick the one their chapter "
                "ends in — which may not be the one that scene should show. Choose one on "
                "the scene's cast."
            ),
            raw=text,
        )
    match = _LOOK_OLD.match(text)
    if match:
        return LookNote(
            scene=match["s"],
            chapter=match["ch"],
            character=match["c"],
            text=(
                f"Scene {match['s']} ({match['ch']}) draws {who(match['c'])} as "
                f"{match['v']}, though {match['w']} has applied since {match['since']}: "
                "right for a flashback, a slip otherwise."
            ),
            raw=text,
        )
    scene = re.match(rf"^scene {_SID}\b", text)
    return LookNote(
        scene=scene["s"] if scene else None,
        chapter=None,
        character=None,
        text=text,
        raw=text,
        translated=False,
    )


def look_notes(values: object, names: Mapping[str, str] | None = None) -> list[LookNote]:
    return [look_note(v, names) for v in _list(values)]


# -- the run's record: demotions, compactions, reconciliation, regenerations --------

#: How production draws each tier (PRD 8.2), as the demotion's own warning
#: says it for the two a character can be moved to.
TIER_DRAWN: dict[str, str] = {
    "principal": "from a bust and a full-body reference sheet, every image of them "
    "conditioned on both",
    "recurring": "from one bust reference sheet, with no full-body sheet",
    "minor": "with no reference sheet at all, described in each image prompt instead",
}


@dataclass(frozen=True)
class Demotion:
    """A cast member gate 10 moved down a tier, and what that changes."""

    character_id: str
    name: str
    from_tier: str
    to_tier: str
    scenes: int | None
    cap: int | None
    #: The name (else the id) of the character a promotion moved into the
    #: tier in its place (`displaced_by`); None for a demotion to fit a cap.
    displaced_by: str | None = None

    @property
    def sentence(self) -> str:
        drawn = TIER_DRAWN.get(self.to_tier)
        production = (
            f"Production draws a {self.to_tier} character {drawn}."
            if drawn
            else f"Production draws them as a {self.to_tier} character."
        )
        if self.displaced_by is not None:
            at = f" of {self.cap}" if self.cap is not None else ""
            seen = (
                f"{self.name} is in {self.scenes} {_plural(self.scenes, 'scene')}, the "
                "fewest of that tier, and "
                if self.scenes is not None
                else ""
            )
            return (
                f"{self.name} was moved from {self.from_tier} to {self.to_tier} to make "
                f"room for {self.displaced_by}: the {self.from_tier} tier was at its "
                f"cap{at}, {seen}{self.displaced_by} is seen more than twice as often. "
                + production
            )
        why = (
            f"the {self.from_tier} tier was over its cap of {self.cap}"
            if self.cap is not None
            else f"the {self.from_tier} tier was over its cap"
        )
        seen = (
            f", and {self.name} is in {self.scenes} {_plural(self.scenes, 'scene')}, among "
            "the fewest of that tier"
            if self.scenes is not None
            else ""
        )
        return (
            f"{self.name} was moved from {self.from_tier} to {self.to_tier}: {why}{seen}. "
            + production
        )


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _cast_names(quality: dict | None) -> dict[str, str]:
    """Every character id the run's cast records name, to their names: a
    displacement names its counterpart by id only."""
    names: dict[str, str] = {}
    for key in ("cast_promotions", "cast_demotions"):
        for item in _list((quality or {}).get(key)):
            if isinstance(item, dict) and item.get("character_id") and item.get("name"):
                names[str(item["character_id"])] = str(item["name"])
    return names


def demotions(quality: dict | None) -> list[Demotion] | None:
    """`cast_demotions`, as sentences; None when the report predates them."""
    recorded = (quality or {}).get("cast_demotions")
    if not isinstance(recorded, list):
        return None
    names = _cast_names(quality)
    out = []
    for item in recorded:
        if not isinstance(item, dict):
            continue
        by = item.get("displaced_by")
        out.append(
            Demotion(
                character_id=str(item.get("character_id") or ""),
                name=str(item.get("name") or item.get("character_id") or "A cast member"),
                from_tier=str(item.get("from_tier") or "?"),
                to_tier=str(item.get("to_tier") or "?"),
                scenes=_count(item.get("scenes")),
                cap=_count(item.get("cap")),
                displaced_by=names.get(str(by), str(by)) if by else None,
            )
        )
    return out


@dataclass(frozen=True)
class Promotion:
    """A cast member gate 10 moved up a tier by their share of the scenes,
    and what that changes (PRD 6.8, 8.2) — or, from `validate`, one it
    would move on the bundle's own counts and did not (`noted`)."""

    character_id: str
    name: str
    from_tier: str
    to_tier: str
    scenes: int | None
    of_scenes: int | None
    #: The share at which the tier is earned, as a fraction.
    share: float | None
    cap: int | None
    #: The names (else ids) of those it took the place of.
    displaced: list[str] = field(default_factory=list)
    #: `validate`'s note rather than the run's move.
    noted: bool = False

    @property
    def sentence(self) -> str:
        counted = (
            f"in {self.scenes} of {self.of_scenes} {_plural(self.of_scenes, 'scene')}"
            + (f" ({self.scenes / self.of_scenes:.0%})" if self.of_scenes else "")
            if self.scenes is not None and self.of_scenes is not None
            else "seen often"
        )
        floor = (
            f", at least the {self.share:.0%} of the scenes a {self.to_tier} character "
            "is seen in"
            if self.share is not None
            else ""
        )
        cap = f" of {self.cap}" if self.cap is not None else ""
        if self.displaced and self.noted:
            room = (
                f", in place of {' and '.join(self.displaced)}, since the "
                f"{self.to_tier} tier is at its cap{cap}"
            )
        elif self.displaced:
            room = (
                f"; the {self.to_tier} tier was at its cap{cap}, so "
                f"{' and '.join(self.displaced)} moved down a tier to make room"
            )
        else:
            room = "" if self.noted else f", within the {self.to_tier} cap{cap}"
        drawn = TIER_DRAWN.get(self.to_tier)
        production = (
            f"a {self.to_tier} character {drawn}"
            if drawn
            else f"them as a {self.to_tier} character"
        )
        if self.noted:
            return (
                f"{self.name} is {self.from_tier} in this script but {counted}{floor}"
                f"{room}: by this script's own scenes the cast check would make them "
                f"{self.to_tier}. validate changes no tier, so production draws them "
                f"as the {self.from_tier} character the script says."
            )
        return (
            f"{self.name} was moved from {self.from_tier} to {self.to_tier}: "
            f"{self.name} is {counted}{floor}{room}. Production draws {production}."
        )


def promotions(
    record: dict | None, *, key: str = "cast_promotions", names: Mapping[str, str] | None = None
) -> list[Promotion] | None:
    """`cast_promotions` (the run's, from `quality_report.json`) or, with
    `key="cast_promotable"`, `validate`'s note from `validation_report.json`,
    as sentences; None when the report predates them."""
    recorded = (record or {}).get(key)
    if not isinstance(recorded, list):
        return None
    known = {**_cast_names(record), **(names or {})}
    out = []
    for item in recorded:
        if not isinstance(item, dict):
            continue
        share = item.get("share")
        out.append(
            Promotion(
                character_id=str(item.get("character_id") or ""),
                name=str(item.get("name") or item.get("character_id") or "A cast member"),
                from_tier=str(item.get("from_tier") or "?"),
                to_tier=str(item.get("to_tier") or "?"),
                scenes=_count(item.get("scenes")),
                of_scenes=_count(item.get("of_scenes")),
                share=float(share)
                if isinstance(share, (int, float)) and not isinstance(share, bool)
                else None,
                cap=_count(item.get("cap")),
                displaced=[known.get(str(d), str(d)) for d in _list(item.get("displaced"))],
                noted=key == "cast_promotable",
            )
        )
    return out


@dataclass(frozen=True)
class LooksCarried:
    """One character whose looks a bundle had to choose among (PRD 8.3):
    `quality_report.json`'s `looks`, as `appearance.looks_report` writes it."""

    character_id: str
    name: str
    rule: str
    recorded: int | None
    carried: list[str]
    dropped: list[str]
    scenes: int | None
    behind: int | None
    most_behind: int | None

    @property
    def sentence(self) -> str:
        carried = " ".join(self.carried) or "none"
        dropped = " ".join(self.dropped)
        recorded = (
            f"{self.recorded} {_plural(self.recorded, 'look')} are recorded by this bundle's "
            "end"
            if self.recorded is not None
            else "More looks are recorded than a bundle carries"
        )
        if self.rule == "absent":
            return (
                f"{self.name} is in no scene here. {recorded}, more than a bundle carries, "
                f"so it carries only the latest, {carried}: the look a scene added by hand "
                "would draw."
            )
        text = (
            f"{self.name}: {recorded}, more than a bundle carries, so it carries {carried}"
            + (f" and not {dropped}" if dropped else "")
            + "."
        )
        if self.rule == "span":
            return text + (
                " Those are every look in force during this bundle, so no scene is drawn "
                "behind the story."
            )
        if self.behind:
            most = self.most_behind or 1
            scenes = f" of {self.scenes}" if self.scenes is not None else ""
            return text + (
                f" {self.behind}{scenes} {_plural(self.scenes or self.behind, 'scene')} "
                f"showing them {'is' if self.behind == 1 else 'are'} drawn behind the story, "
                f"at most {most} {_plural(most, 'change')} behind — where a look was not "
                "carried, the one before it is drawn, never one that has not happened yet."
            )
        return text + " No scene is drawn behind the story."


def looks_carried(quality: dict | None) -> list[LooksCarried] | None:
    """`looks`, as sentences; None when the report predates the record."""
    recorded = (quality or {}).get("looks")
    if not isinstance(recorded, list):
        return None

    def number(value: object) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    out = []
    for item in recorded:
        if not isinstance(item, dict):
            continue
        out.append(
            LooksCarried(
                character_id=str(item.get("character_id") or ""),
                name=str(item.get("name") or item.get("character_id") or "A cast member"),
                rule=str(item.get("rule") or "selected"),
                recorded=number(item.get("recorded")),
                carried=[str(v) for v in _list(item.get("carried"))],
                dropped=[str(v) for v in _list(item.get("dropped"))],
                scenes=number(item.get("scenes")),
                behind=number(item.get("behind")),
                most_behind=number(item.get("most_behind")),
            )
        )
    return out


def compaction(quality: dict | None) -> str | None:
    """`compactions` in a sentence; None when the report predates the record."""
    count = (quality or {}).get("compactions")
    if not isinstance(count, int) or isinstance(count, bool):
        return None
    if count <= 0:
        return (
            "The continuity record fit its prompt budget throughout, so it was never "
            "compacted: every chapter was written against the whole record."
        )
    return (
        f"The continuity record outgrew its prompt budget, so it was compacted {count} "
        f"{_plural(count, 'time')}: the chapters written after that saw its oldest facts "
        "as merged summaries rather than line by line. continuity.json keeps every fact "
        "as written, and tiers, deaths, open questions and looks are never merged."
    )


@dataclass
class Reconciliation:
    """The reconciliation audit of arcs written in parallel (PRD 6.9)."""

    #: False for a story written one chapter at a time: nothing to reconcile.
    ran: bool
    arcs: list[str] = field(default_factory=list)
    #: `(arc, why)`.
    not_reconciled: list[tuple[str, str]] = field(default_factory=list)
    rewritten: list[str] = field(default_factory=list)
    #: On this bundle's chapters, and on others (another part's).
    unresolved: list[Contradiction] = field(default_factory=list)
    unresolved_elsewhere: list[Contradiction] = field(default_factory=list)

    @property
    def sentence(self) -> str:
        if not self.ran:
            return (
                "Written one chapter at a time, so no arcs were written side by side and "
                "there was nothing to reconcile."
            )
        if self.arcs:
            text = (
                f"Arcs written side by side were each checked against the arcs before "
                f"them: {', '.join(self.arcs)}."
            )
        else:
            text = (
                "Arcs were written side by side, and none was checked against the arcs "
                "before it."
            )
        if self.rewritten:
            text += (
                f" {', '.join(self.rewritten)} {'was' if len(self.rewritten) == 1 else 'were'} "
                "rewritten for a contradiction with an earlier arc."
            )
        if self.arcs and not (self.unresolved or self.unresolved_elsewhere):
            text += " No contradiction was left unresolved."
        return text


def reconciliation(quality: dict | None, chapters: Sequence[str] = ()) -> Reconciliation | None:
    """`reconciliation`, split by `chapters`; None when the report predates it."""
    quality = quality or {}
    if "reconciliation" not in quality:
        return None
    record = quality.get("reconciliation")
    if not isinstance(record, dict):
        return Reconciliation(ran=False)
    mine = set(chapters)
    out = Reconciliation(
        ran=True,
        arcs=[str(a) for a in _list(record.get("arcs"))],
        rewritten=[str(c) for c in _list(record.get("rewritten"))],
    )
    for item in _list(record.get("not_reconciled")):
        if isinstance(item, dict):
            out.not_reconciled.append(
                (
                    str(item.get("arc_id") or "an arc"),
                    str(item.get("reason") or "no reason given"),
                )
            )
    for item in _list(record.get("unresolved")):
        if not isinstance(item, dict):
            continue
        found = Contradiction(
            chapter=str(item.get("chapter_id") or "") or None,
            scene=str(item.get("scene_id") or "") or None,
            claim=str(item.get("claim") or ""),
            conflicts_with=str(item.get("conflicts_with") or ""),
            suggested_fix=str(item.get("suggested_fix") or ""),
        )
        here = not mine or found.chapter in mine
        (out.unresolved if here else out.unresolved_elsewhere).append(found)
    return out


@dataclass(frozen=True)
class Regeneration:
    """One `mnp-story regen-chapter`, kept or discarded (PRD 11.2)."""

    chapter: str | None
    at: datetime | None
    kept: bool
    reason: str
    spent_usd: float | None
    notes: str

    @property
    def sentence(self) -> str:
        when = [_stamp(self.at)] if self.at else []
        if self.spent_usd is not None:
            when.append(f"${self.spent_usd:,.2f}")
        head = (
            f"{self.chapter or 'A chapter'} was written again with mnp-story regen-chapter"
            + (f" ({', '.join(when)})" if when else "")
        )
        if self.kept:
            return head + " and kept: the chapter as it stands is the new one."
        why = f" — {self.reason} —" if self.reason else ""
        return head + f" and discarded{why} so the draft before it stands."


def regenerations(
    quality: dict | None, chapters: Sequence[str] = ()
) -> tuple[list[Regeneration], list[Regeneration]] | None:
    """`regenerated`, oldest first, split into this bundle's chapters and
    others'; None when the report predates the record."""
    recorded = (quality or {}).get("regenerated")
    if not isinstance(recorded, list):
        return None
    mine = set(chapters)
    here: list[Regeneration] = []
    elsewhere: list[Regeneration] = []
    for item in recorded:
        if not isinstance(item, dict):
            continue
        spent = item.get("spent_usd")
        found = Regeneration(
            chapter=str(item.get("chapter_id") or "") or None,
            at=_when(item.get("at")),
            kept=item.get("kept") is True,
            reason=str(item.get("reason") or ""),
            spent_usd=float(spent)
            if isinstance(spent, (int, float)) and not isinstance(spent, bool)
            else None,
            notes=str(item.get("notes") or ""),
        )
        (here if not mine or found.chapter in mine else elsewhere).append(found)
    return here, elsewhere


# -- continuity ------------------------------------------------------------------


@dataclass(frozen=True)
class Note:
    chapter: str | None
    kind: str
    text: str


@dataclass
class Continuity:
    #: Notes on the chapters of this bundle, grouped by chapter in order.
    here: list[tuple[str, list[Note]]] = field(default_factory=list)
    #: Notes on chapters in other parts of the story.
    elsewhere: list[tuple[str, list[Note]]] = field(default_factory=list)
    #: Notes that name no chapter.
    general: list[Note] = field(default_factory=list)

    @property
    def count(self) -> int:
        return sum(len(n) for _, n in self.here) + len(self.general)

    @property
    def elsewhere_count(self) -> int:
        return sum(len(n) for _, n in self.elsewhere)


NOTE_KINDS = {
    "continuity": "Continuity",
    "record": "Continuity record",
    "contradiction": "Unresolved contradiction",
    "minor": "Minor contradiction",
    "names": "Names",
    "progression": "Power progression",
    "rewrite": "Rewrite",
}

_NOTE = re.compile(r"^(?P<ch>ch_\d+)(?P<ledger> ledger)?:\s*(?P<text>.*)$", re.S)


def _kind(text: str, ledger: bool) -> str:
    if ledger:
        return "record"
    lowered = text.lower()
    # The audit's minor findings (`ch_NN: minor contradiction [0003] …`): a
    # contradiction kept and reported, never rewritten (PRD 6.7) — not a
    # continuity note, whose claim text may say anything, so first.
    if lowered.startswith("minor contradiction"):
        return "minor"
    # Before "unresolved contradiction": a discarded rewrite names the
    # contradictions of the draft that was thrown away, not of the prose that
    # ships ("gate rewrite discarded, it leaves 2 unresolved contradiction(s);
    # the previous draft stands").
    if "gate rewrite" in lowered or lowered.startswith("rewrite"):
        return "rewrite"
    if "unresolved contradiction" in lowered:
        return "contradiction"
    if "dropped unknown names" in lowered:
        return "names"
    if "planned crossing" in lowered:
        return "progression"
    return "continuity"


def continuity(quality: dict | None, chapters: Sequence[str] = ()) -> Continuity:
    """The run's warnings — the audit's continuity notes and the record's
    corrections — by chapter.

    The report carries the whole story's warnings in every part, so those on
    this bundle's chapters come first and the rest are kept apart. A minor
    contradiction is left out when the report lists them in detail
    (`minor_contradictions`, shown by `minor_contradictions` with its claim,
    what it contradicts and the fix): the warning is the same finding in a
    line.
    """
    out = Continuity()
    mine = set(chapters)
    detailed = isinstance((quality or {}).get("minor_contradictions"), list)
    groups: dict[str, list[Note]] = {}
    for warning in _list((quality or {}).get("warnings")):
        text = str(warning)
        match = _NOTE.match(text)
        if not match:
            out.general.append(Note(None, "continuity", text))
            continue
        chapter = match["ch"]
        body = match["text"].strip()
        kind = _kind(body, bool(match["ledger"]))
        if kind == "minor" and detailed:
            continue
        groups.setdefault(chapter, []).append(Note(chapter, kind, body))
    for chapter in sorted(groups, key=_chapter_order):
        target = out.here if not mine or chapter in mine else out.elsewhere
        target.append((chapter, groups[chapter]))
    return out


def _chapter_order(chapter: str) -> tuple[int, str]:
    digits = re.sub(r"\D", "", chapter)
    return (int(digits) if digits else 0, chapter)


# -- originality -----------------------------------------------------------------

OVERLAPS: dict[str, tuple[str, str]] = {
    "none": (
        "No resemblance",
        "The audit found no resemblance to any specific published work.",
    ),
    "tropes_only": (
        "Genre conventions only",
        "It shares only the conventions of its genre, which is expected and fine.",
    ),
    "structural": (
        "Structural resemblance",
        "Its shape resembles a specific published work. Shape is not expression, so "
        "this is your call: read the overlaps below before you publish.",
    ),
    "specific_expression": (
        "Specific expression",
        "It reproduces specific expression from a published work. A run fails on this; "
        "do not publish it as it stands.",
    ),
    # What bundle.json records when the originality audit did not run
    # (`--no-originality-audit`): not a finding.
    "not_checked": (
        "Not audited",
        "The originality audit did not run for this story, so there is no verdict on "
        "its resemblance to published works.",
    ),
}


def overlap(value: str | None) -> tuple[str, str]:
    if value is None:
        return "Not audited", "No originality audit verdict is recorded."
    return OVERLAPS.get(
        value,
        (value.replace("_", " ").capitalize(), f"The audit recorded {value!r}."),
    )


__all__ = [
    "CATALOGUE",
    "TIER_DRAWN",
    "Continuity",
    "Contradictions",
    "Demotion",
    "Finding",
    "GateReport",
    "GateView",
    "LookNote",
    "LooksCarried",
    "Promotion",
    "Reconciliation",
    "Regeneration",
    "audit_coverage",
    "budget",
    "compaction",
    "continuity",
    "contradictions",
    "demotions",
    "fmt_seconds",
    "gate_report",
    "look_note",
    "look_notes",
    "looks_carried",
    "minor_contradictions",
    "names_checked",
    "not_judged_sentence",
    "overlap",
    "promotions",
    "reconciliation",
    "regenerations",
    "same_moment",
    "translate_finding",
    "translate_gate",
    "verdict_sentence",
    "verdict_title",
]
