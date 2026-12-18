"""`mnp-story` — Stage 1 command line. PRD section 11.2.

Every command of Stage 1: price a run (`estimate`), buy the blueprint and arc
outline for review (`outline`), buy the prose through the quality gates
(`generate`, which continues a reviewed outline under `--resume`), write one
chapter again (`regen-chapter`), re-audit a bundle (`audit`), and check, show
and describe a bundle without spending (`validate`, `show`, `schema`). Every
paid command shows its price and asks first, has a free `--dry-run`, and
with no terminal spends nothing without `--yes` (`_confirm_spend`).

Settings come from flags, then a `--config` file (PRD section 3), then the
defaults. Which flag sets which key is one table, `config.FLAG_KEYS`, that
`generate`, `outline` and `estimate` resolve through and `schema` publishes.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from mnp_core.infra.costs import CostTracker
from mnp_core.infra.env import load_env
from mnp_core.infra.errors import (
    BudgetExceededError,
    BundleError,
    ConfigError,
    MnpError,
    StoryStructureError,
    exit_code_for,
)
from mnp_core.infra.files import write_text as write_file
from mnp_core.infra.help_text import LiteralHelpTyper
from mnp_core.infra.lock import StoryLock, StoryLocked
from mnp_core.infra.lock import probe as probe_lock
from mnp_core.infra.logs import emit
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.bundle import (
    CONTRACT_FILES,
    STORY_INDEX,
    BundleManifest,
    StoryIndex,
    check_bundle_id,
    describe_error,
    read_manifest,
    validation_problem,
)
from mnp_core.models.parts import enclosing_story
from mnp_core.models.script import Script
from rich.console import Console
from rich.table import Table
from typer.core import TyperGroup

from mnp_story import __version__, appearance
from mnp_story.appearance import FIRST_CHAPTER, looks_report
from mnp_story.bible import generate_bible
from mnp_story.bundle import BUNDLE_FILES, gate_settings_for, gate_stats, write_story
from mnp_story.checkpoint_view import describe_checkpoint
from mnp_story.config import (
    ALIASES,
    FLAG_KEYS,
    NEGATING_KEYS,
    Config,
    check_values,
    load_config,
    parse_arc_range,
    unhonoured_keys,
)
from mnp_story.config import (
    SCHEMA as CONFIG_SCHEMA,
)
from mnp_story.duration import (
    DurationPlan,
    check_plan,
    format_duration,
    parse_duration,
    plan_duration,
)
from mnp_story.estimate import (
    MEASURED_BACKEND,
    MEASURED_EFFORT,
    MEASURED_MODEL,
    RunEstimate,
    assume_for,
    estimate_outline,
    estimate_passes,
    estimate_run,
)
from mnp_story.gates import GATE_POLICIES, GateConfig, load_banned_phrases
from mnp_story.heartbeat import ASIDE_STAGES, BeatingProvider, Heartbeat, unit_seconds
from mnp_story.ledger import Ledger, normalise_scene_id
from mnp_story.models import Outline, StoryBible
from mnp_story.originality import ProtectedNames, check_premise
from mnp_story.outline import generate_outline
from mnp_story.providers.llm.base import (
    DISABLED_PROVIDERS,
    KNOWN_MODELS,
    PRICE_TABLES,
    available_providers,
    check_provider,
    get_provider,
    unknown_models,
    unpriced_models,
)
from mnp_story.providers.llm.claude_cli import EFFORT_LEVELS
from mnp_story.recheck import AuditPlan, audit_bundle, plan_audit
from mnp_story.regen import (
    MAX_NOTES,
    REGEN_REPAIRS,
    RegenOutcome,
    RegenTarget,
    locate,
    run_regen,
)
from mnp_story.runner import (
    CEILING_REASON,
    DEFAULT_EFFORT,
    DEFAULT_MODEL,
    DEFAULT_MODELS,
    NO_REPAIR_POLICIES,
    RunBudget,
    StoryRunner,
    WorkLeft,
    _clamp_arcs,
    agreement_gap,
    default_models_for,
    default_regenerations,
    work_left,
)
from mnp_story.state import (
    STATE_FILE,
    Agreement,
    StoryState,
    assumed_usd_of,
    fingerprint,
    open_checkpoint,
)
from mnp_story.state import identity as state_identity
from mnp_story.validate import (
    GateOverrides,
    part_bundles,
    resolve_gates,
    run_gate_settings,
    sibling_bundles,
    story_parts,
    validate_story,
)


def _force_utf8_output() -> None:
    """A Windows console defaults to cp1252 and raises UnicodeEncodeError on
    anything outside it. Story text is full of dashes and curly quotes, so set
    the stream encoding once instead of policing every output string."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


_force_utf8_output()
# PRD 3.1: environment sits above package defaults in the precedence chain, so
# `.env` has to be read before any provider looks for a key. A real environment
# variable still wins; a missing file is not an error.
load_env()


class _Commands(TyperGroup):
    """Click's own usage errors, in the form `--json` and `--log-json` promise.

    A flag Click rejects — `--parts abc`, `--bogus` — fails before the
    command body runs, so it never reached `_refuse`: `estimate --json
    --parts abc` exited 2 with nothing on stdout and a Rich box on stderr, and
    a supervisor parsing either stream had nothing to parse. Without either
    flag the error is left to Click, whose usage line suits a person better.
    """

    def parse_args(self, ctx, args):
        ctx.meta["mnp_story.argv"] = list(args)
        return super().parse_args(ctx, args)

    def invoke(self, ctx):
        try:
            return super().invoke(ctx)
        except KeyboardInterrupt as exc:
            _ended_unexpectedly(exc)
        except Exception as exc:
            # By name: Typer vendors its own Click, so `click.UsageError` is
            # not the class it raises (see `typed` in `generate`).
            names = {k.__name__ for k in type(exc).__mro__}
            if "UsageError" in names:
                argv = ctx.meta.get("mnp_story.argv", [])
                as_json, log_json = "--json" in argv, "--log-json" in argv
                if not (as_json or log_json):
                    raise
                _begin(ctx.invoked_subcommand or "", as_json=as_json, log_json=log_json)
                _refuse(exc.format_message())
            if names & {"Exit", "Abort", "ClickException"}:
                raise
            _ended_unexpectedly(exc)
        finally:
            _stop_heartbeat()
            _release_story()


def _ended_unexpectedly(exc: BaseException) -> NoReturn:
    """Every other way a command can end, in the form its readers expect.

    Only `MnpError` was caught around a run, so a Ctrl-C, a pydantic
    `ValidationError`, a `TypeError` or an `OSError` left a `--log-json`
    stream ending in a `progress` record — a supervisor could not tell the
    run from one still going, and lost its final spend — and a `--json`
    caller an empty stdout. Now each ends as a `run.error` with the spend so
    far and its exit code (130 for Ctrl-C, PRD 10.1), and the JSON error
    object under `--json`. A person at a terminal still gets the traceback
    for anything unexpected; an interrupt is one line.
    """
    code = exit_code_for(exc)
    name = type(exc).__name__
    if isinstance(exc, MnpError):
        detail = str(exc)
    elif isinstance(exc, KeyboardInterrupt):
        detail = "interrupted"
    else:
        detail = f"unexpected {name}: {exc}".strip()
    if not _MODE.command:
        _raise_redacted(exc)
    # Plain output keeps the traceback of a genuine bug, which is worth more
    # to whoever reads it than a line; `run.error` is a no-op there anyway.
    unexpected = not isinstance(exc, (MnpError, KeyboardInterrupt))
    if unexpected and not (_MODE.as_json or _MODE.log_json):
        _raise_redacted(exc)
    _report_error(name, name, detail, code)
    raise typer.Exit(code)


def _raise_redacted(exc: BaseException) -> NoReturn:
    """A genuine bug's traceback, for a person — with no secret in it (NFR4).

    Re-raised as it is when redaction would change nothing, so a test or a
    debugger still sees the exception itself; otherwise the cleaned
    traceback is written to stderr and the command exits with its code,
    since the interpreter's own would print the key in full.
    """
    import traceback

    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    clean = _redacted(text)
    if clean == text:
        raise exc
    sys.stderr.write(clean)
    sys.stderr.flush()
    raise typer.Exit(exit_code_for(exc))


class _LiteralArgs(LiteralHelpTyper):
    """The console script, with every argument taken as typed.

    On Windows Click expands `~`, `$VAR`, `%VAR%` and globs in `sys.argv`
    unless told not to, so a premise mentioning `$API_TOKEN` reached the
    model — and `script.json` — with the token's value in it, while the
    web's review and `argv.json` showed the literal text: the premise that
    ran was not the premise reviewed. No shell was asked to expand anything,
    and this program does not either. The console script (`mnp_story.cli:app`)
    calls this object, so the fix is here rather than in `main`.

    Its help is shown as typed too (`LiteralHelpTyper`): a `[default: ...]`
    in an option's help was read as Rich markup and dropped.
    """

    def __call__(self, *args, **kwargs):
        kwargs.setdefault("windows_expand_args", False)
        return super().__call__(*args, **kwargs)


app = _LiteralArgs(
    cls=_Commands,
    add_completion=False,
    no_args_is_help=True,
    help="Generate a long-form story bundle from a premise.",
)
console = Console()
err = Console(stderr=True)

#: Used by the `outline` review command. The full-run defaults live in
#: mnp_story.runner.DEFAULT_MODELS, which covers all six passes.
OUTLINE_MODELS = dict.fromkeys(("bible", "outline", "audit"), DEFAULT_MODEL)

#: What `--log-level` takes, in any case. Checked in `_begin` and published by
#: `schema` as the option's choices: `--log-level bogus` reached `logging`
#: unchecked and ended as "unexpected ValueError", exit 1.
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


def _setup_logging(level: str, *, as_json: bool = False) -> None:
    """Rich for a terminal somebody is watching, JSON for a file something
    else has to read. Both go to stderr, so stdout stays the report.

    `--log-json` also turns on the event stream. Progress otherwise exists
    only as Rich output on stdout, which left `--log-json` carrying warnings
    and errors but not the stage-by-stage progress a supervising process
    needs — so the one consumer the flag exists for could not follow a run
    without parsing formatted terminal output (PRD 12.7, NFR19).
    """
    from mnp_core.infra.logs import enable_events
    from mnp_core.infra.redaction import RedactingFilter

    if as_json:
        from mnp_core.infra.logs import JsonFormatter

        handler: logging.Handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JsonFormatter())
    else:
        from rich.logging import RichHandler

        handler = RichHandler(console=err, show_path=False, rich_tracebacks=False)

    # PRD 10.6: on the handler, so every record that reaches it is cleaned,
    # whichever logger it came from. Built here, after `load_env`, so a key
    # that only lives in `.env` is known to it.
    handler.addFilter(RedactingFilter())
    enable_events(as_json)

    logging.basicConfig(
        level=level.upper(),
        format="%(message)s",
        datefmt="[%X]",
        handlers=[handler],
        force=True,
    )


#: Version of the `--json` payloads. Bumped when a field changes meaning or
#: disappears; adding one is not a break. A consumer that pins this is doing
#: the right thing — these are a contract now, not debug output.
#:
#: 2: `estimate.usd` and friends became `estimate.low` / `estimate.high`,
#: because one number was the low end of a range the confirmation quotes the
#: high end of; and `show --what bible|outline` wrap the stored model under
#: `bible` / `outline`, so the version on top is this one and not the model's.
REPORT_SCHEMA = 2


@dataclass
class _Mode:
    """What this invocation's output streams are for.

    Set once per command by `_begin`. Kept here rather than threaded through
    every helper because the failure paths are many and scattered, and each
    one printed Rich text regardless — so a `--log-json` run ended in a
    plain-text line its supervisor could not parse, and a `--json` failure
    left stdout empty.
    """

    #: `--json`: stdout is one JSON object and nothing else.
    as_json: bool = False
    #: `--log-json`: stderr is one JSON object per line and nothing else.
    log_json: bool = False
    command: str = ""
    #: The run's spend, once it has a tracker: what a `run.error` reports
    #: however the run ends (`_ended_unexpectedly`).
    costs: CostTracker | None = None
    #: The run's heartbeat, stopped before any terminal event.
    heartbeat: Heartbeat | None = None
    #: The story's writer lock (`_hold_story`), released when the command ends.
    story_lock: StoryLock | None = None


_MODE = _Mode()


def _release_story() -> None:
    """Let the story's writer lock go: the command has ended. The operating
    system would at exit anyway; in-process callers (tests) need it now."""
    if _MODE.story_lock is not None:
        _MODE.story_lock.release()
        _MODE.story_lock = None


def _hold_story(folder: Path) -> None:
    """One writer per story folder (`mnp_core.infra.lock`), for the rest of
    this command: taken before anything is read that the command will write
    over, so before any checkpoint write or paid call. A second writer — a
    terminal run, a run mnp-web started, the Edit screen saving — is refused,
    exit 2, naming the holder. Dry runs never take it."""
    if _MODE.story_lock is not None:
        return
    try:
        lock = StoryLock(folder, command=f"mnp-story {_MODE.command}").acquire()
    except StoryLocked as exc:
        _report_error("error", "StoryLocked", str(exc), exc.exit_code, lock=exc.as_json())
        raise typer.Exit(exc.exit_code) from None
    except MnpError as exc:
        _fail(exc)
    _MODE.story_lock = lock


def _print_preflight(preflight, folder: Path) -> None:
    """A paid command's dry run, in this invocation's rendering, with who is
    writing its story now: `lock`, the writer lock's `probe` — read-only, and
    taken by nobody here, since a dry run writes nothing."""
    lock = probe_lock(folder)
    if _MODE.as_json:
        _print_json({**preflight.as_json(), "lock": lock})
        return
    preflight.report()
    note = _lock_note(folder)
    if note:
        from rich.markup import escape

        console.print()
        console.print(f"[yellow]writing[/]  {escape(note)}", soft_wrap=True)


def _lock_note(folder: Path) -> str:
    """For a dry run, which takes no lock: who is writing the story now, or ''."""
    held = probe_lock(folder)
    if not held["held"] or held["this_process"]:
        return ""
    who = held["command"] or "another process"
    return (
        f"{who}"
        + (f" (pid {held['pid']})" if held["pid"] is not None else "")
        + " is writing this story now; the run would be refused until it ends"
    )


def _stop_heartbeat() -> None:
    """No heartbeat may follow `run.finish` or `run.error` (NFR18)."""
    if _MODE.heartbeat is not None:
        _MODE.heartbeat.stop()
        _MODE.heartbeat = None


def _begin(
    command: str,
    *,
    log_level: str = "WARNING",
    as_json: bool = False,
    log_json: bool = False,
) -> None:
    """Every command starts here, so one command's mode cannot leak into the next.

    Under `--json` the console is silenced outright rather than each print
    being guarded: a progress line that slipped onto stdout would make the
    payload unparseable, and the one that slips is always the one nobody
    thought to guard.
    """
    _stop_heartbeat()
    _release_story()
    _MODE.as_json = as_json
    _MODE.log_json = log_json
    _MODE.command = command
    _MODE.costs = None
    console.quiet = as_json
    level = str(log_level).upper()
    known = level in LOG_LEVELS
    _setup_logging(level if known else "WARNING", as_json=log_json)
    if not known:
        _refuse(f"--log-level must be one of {', '.join(LOG_LEVELS)}, not {log_level!r}")


def _report_error(label: str, error: str, detail: str, exit_code: int, **context) -> None:
    """One failure, in every form this invocation's readers expect.

    The `run.error` event always (a no-op unless `--log-json`), the JSON
    error object under `--json`, and the Rich line only when stderr is not
    promised to be JSON — including failures before `run.start`, which used
    to leave a supervisor with no record at all.

    The heartbeat stops first, so nothing follows the error; and a run that
    has a tracker reports its spend so far whoever raised.

    Every rendering is redacted (NFR4, `_redacted`), not only the event: the
    log handler's filter cleaned `run.error`, but the JSON error object and
    the plain line printed the exception's text as it was, so a key a
    provider echoed back in an error reached stdout and stderr in full.
    """
    _stop_heartbeat()
    if _MODE.costs is not None:
        context = {**_spend(_MODE.costs), **context}
    detail = _redacted(detail)
    context = _redacted(context)
    emit(
        "run.error",
        f"{error}: {detail}",
        command=_MODE.command,
        error=error,
        detail=detail,
        exit_code=exit_code,
        **context,
    )
    if _MODE.as_json:
        _print_json(
            {
                "schema_version": REPORT_SCHEMA,
                "error": error,
                "detail": detail,
                "exit_code": exit_code,
                **context,
            }
        )
    if not _MODE.log_json:
        # Not wrapped by Rich: a path in the message split across lines can
        # neither be copied nor searched for. Plain `Text`, never markup:
        # parsed, Rich reads the redaction marker — or any `[...]` in a path
        # — as a tag and drops it, and escaping it instead doubled a
        # trailing backslash: "no folder at stories\x\" read "stories\x\\".
        from rich.text import Text

        err.print(Text.assemble((label, "bold red"), ": ", detail), soft_wrap=True)


def _redacted(value):
    """`value` with every secret the environment holds, and every secret-shaped
    token, replaced (`mnp_core.infra.redaction`, the log handler's redactor).

    Built per call rather than once: `load_env` may run after import, and a
    key that only lives in `.env` has to be known to it. Errors are rare, so
    the cost is nothing.
    """
    from mnp_core.infra.redaction import Redactor

    return Redactor.from_env().redact_obj(value)


def _fail(exc: BaseException, **context) -> NoReturn:
    """Report an expected failure as one clear line, not a traceback."""
    name = type(exc).__name__
    _report_error(name, name, str(exc), exit_code_for(exc), **context)
    raise typer.Exit(exit_code_for(exc))


def _refuse(message: str) -> NoReturn:
    """A usage error: a bad or conflicting flag, caught before anything runs."""
    _report_error("error", "UsageError", message, 2)
    raise typer.Exit(2)


def _say_error(markup: str, plain: str, **fields) -> None:
    """A closing error line that is not a failure to run — a verdict.

    Under `--log-json` it goes through the JSON logger instead of Rich, so
    the stream stays one object per line to the end.
    """
    if _MODE.log_json:
        logging.getLogger(__name__).error(plain, extra=fields)
    else:
        err.print()
        err.print(markup)


def _spend(costs: CostTracker) -> dict[str, object]:
    """Spend, for events and payloads. `unknown_cost_calls` says how partial it
    is, and `assumed_usd` what the ceiling assumes they cost (never part of
    `spent_usd`, which is what providers reported)."""
    return {
        "spent_usd": round(costs.total_usd, 4),
        "calls": costs.calls,
        "failed_calls": costs.failed_calls,
        "unknown_cost_calls": costs.unknown_cost_calls,
        "assumed_usd": round(costs.assumed_usd, 4),
    }


def _spend_line(costs: CostTracker) -> str:
    """The same, for a person. A timed-out call's cost is unknowable, so say
    so, and say what the ceiling assumes it cost."""
    line = f"${costs.total_usd:.2f} over {costs.calls} calls"
    if costs.unknown_cost_calls and costs.assumed_usd:
        line += (
            f" plus about ${costs.assumed_usd:.2f} assumed for "
            f"{costs.unknown_cost_calls} call(s) of unknown cost"
        )
    elif costs.unknown_cost_calls:
        line += f" ({costs.unknown_cost_calls} of unknown cost)"
    return line


def _print_json(payload: object) -> None:
    """The whole of stdout, and nothing else on it.

    Deliberately not `console.print_json`: Rich highlights, wraps to the
    terminal width, and will happily emit ANSI when it thinks it is talking
    to a terminal. Every one of those makes the output unparseable at the
    exact moment somebody runs the command interactively to see what it
    produces.
    """
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def _plan_json(plan) -> dict:
    out = {
        "target_duration_s": plan.target_duration_s,
        "narration_s": round(plan.narration_s, 2),
        "assembly_overhead_s": round(plan.assembly_overhead_s, 2),
        "estimated_final_s": round(plan.estimated_final_s, 2),
        "words_per_minute": plan.words_per_minute,
        "chapter_count": plan.chapter_count,
        "scenes_per_chapter": plan.scenes_per_chapter,
        "total_scenes": plan.total_scenes,
        "total_words": plan.total_words,
        "words_per_chapter": plan.words_per_chapter,
        "parts": plan.parts,
    }
    # Always present, even for one part, so a consumer reads one field
    # rather than branching on the part count.
    out["story_duration_s"] = plan.story_duration_s
    out["story_chapter_count"] = plan.story_chapter_count
    out["story_words"] = plan.story_words
    return out


def _run_json(run: RunEstimate, arcs: int | None) -> dict:
    return {
        "usd": round(run.usd, 2),
        "calls": run.calls,
        "seconds": round(run.seconds),
        "wall_clock": run.wall_clock,
        "arcs": arcs,
        # Chapter regenerations already inside the figures, not added on top.
        "regenerations": run.regenerations,
        "lines": [
            {
                "pass": line.pass_name,
                "calls": line.calls,
                "usd": round(line.usd, 4),
                "seconds": round(line.seconds),
                # `measured`, or how an unmeasured pass was priced: compaction
                # is `derived` from token arithmetic, the reconciliation audit
                # `approximated` by the measured audit call (`estimate.BASIS`).
                "basis": line.basis,
            }
            for line in run.lines
        ],
    }


@dataclass(frozen=True)
class RunShape:
    """Everything that moves a run's price, parsed and checked once.

    Shared by `estimate` and `generate --dry-run` so the free command and the
    pre-flight cannot disagree. They did: `estimate` took only the duration,
    so `--duration 3h --parts 3 --through-part 1` quoted $84 for a run that
    costs about $29, and a form showing the right number for
    `--no-audit` or another model would have had to reimplement the
    estimate — the boundary violation PRD 12.3 forbids.
    """

    plan: DurationPlan
    #: Already clamped to what the story can hold.
    arcs: tuple[int, int]
    provider: str
    models: dict[str, str]
    effort: str
    through_part: int | None
    run_audit: bool
    run_originality: bool
    #: Arcs written at once. Above 1 the reconciliation audit runs once per
    #: arc after the first (PRD 6.9), so it moves the price too.
    chapter_workers: int = 1

    def price(self, left: WorkLeft | None = None) -> tuple[RunEstimate, RunEstimate]:
        """Both ends of the arc range. Arcs only move the chapter-outline calls
        and, in parallel, the reconciliation audits.

        `left`, for a resume, is what its checkpoint does not hold, and only
        that is priced: a resume buys none of the passes it holds and none of
        the chapters it has.
        """
        if left is not None:
            where = dict(backend=self.provider, models=self.models, effort=self.effort)
            return (
                estimate_passes(left.counts(0), **where),
                estimate_passes(left.counts(1), **where),
            )
        kwargs = dict(
            backend=self.provider,
            run_audit=self.run_audit,
            run_originality=self.run_originality,
            through_part=self.through_part,
            models=self.models,
            effort=self.effort,
            chapter_workers=self.chapter_workers,
        )
        lo, hi = self.arcs
        return (
            estimate_run(self.plan, arcs=lo, **kwargs),
            estimate_run(self.plan, arcs=hi, **kwargs),
        )

    def left(self, state: StoryState) -> WorkLeft:
        """What a run of this shape still buys from `state`."""
        return work_left(
            state,
            self.plan,
            self.arcs,
            through_part=self.through_part,
            run_audit=self.run_audit,
            run_originality=self.run_originality,
            chapter_workers=self.chapter_workers,
        )

    def gap(self, state: StoryState) -> str:
        """Why a resume of this shape from `state` needs confirming, or ''."""
        return agreement_gap(
            state,
            self.plan,
            self.arcs,
            through_part=self.through_part,
            run_audit=self.run_audit,
            run_originality=self.run_originality,
        )

    @property
    def model(self) -> str | None:
        """The one model every pass uses, or None when they differ."""
        names = set(self.models.values())
        return names.pop() if len(names) == 1 else None


def _run_shape(
    *,
    duration: str,
    parts: int,
    chapter_length: str,
    wpm: int,
    arcs: str,
    provider: str,
    model: str,
    effort: str,
    through_part: int,
    no_audit: bool,
    no_originality_audit: bool,
    allow_unknown_model: bool,
    audit_model: str = "",
    fits: bool = True,
    chapter_workers: int = 1,
) -> RunShape:
    """Parse and check the price-moving options. Raises; never prints.

    `fits` holds the plan to what the bundle contract and the outline can
    hold (`check_plan`) here. A resume passes False and checks it against
    its checkpoint's outline instead, which may be known (`_plan_fits`).
    """
    requested = parse_arc_range(arcs)
    plan = plan_duration(
        parse_duration(duration),
        words_per_minute=wpm,
        chapter_target_s=parse_duration(chapter_length),
        parts=parts,
    )
    if fits:
        check_plan(plan)
    # Priced as given, a negative part priced negative chapters; a part past
    # the last is a typo on a form, not a request for everything.
    if not 0 <= through_part <= plan.parts:
        raise ConfigError(
            f"--through-part must be 0 (every part) or 1-{plan.parts}, not {through_part}"
        )
    check_provider(provider)
    effort = _effort_for(provider, effort)
    _check_effort(provider, effort)

    models = default_models_for(provider)
    if model:
        models = dict.fromkeys(models, model)
    if audit_model:
        # Both audits: the blueprint's originality audit and each chapter's
        # consistency audit, which `outline --audit-model` already meant.
        models["audit"] = audit_model
    _check_models(models, allow_unknown_model)
    return RunShape(
        plan=plan,
        # The same clamping the run applies, so the arcs priced are the arcs
        # the outline will be asked for.
        arcs=_clamp_arcs(requested, plan.story_chapter_count, floor=plan.parts),
        provider=provider,
        models=models,
        effort=effort,
        through_part=through_part or None,
        run_audit=not no_audit,
        run_originality=not no_originality_audit,
        # Below 1 means sequential, as the runner reads it.
        chapter_workers=max(1, chapter_workers),
    )


def _check_models(models: dict[str, str], allow_unknown_model: bool) -> None:
    """Refuse a model id this pipeline has never been run against.

    A typo here is not rejected by the provider — it is answered, badly and
    cheaply, by whatever the backend falls back to. Better to stop. One
    check for every command that calls a model (PRD 12.7 item 7): `outline`
    and `audit` used to skip it, so `outline --model` with a typo passed its
    dry run and was paid for.
    """
    strangers = unknown_models(models)
    if strangers and not allow_unknown_model:
        raise ConfigError(
            f"never run against {', '.join(strangers)}. "
            f"Known: {', '.join(sorted(KNOWN_MODELS))}. Pass "
            "--allow-unknown-model to proceed anyway."
        )


def _check_priced(provider: str, models: dict[str, str], max_cost: float) -> None:
    """Refuse a ceiling that no call of this run could ever reach.

    A backend that works out each call's cost from a price table of its own
    (`anthropic`) books a model it has no row for at $0: `--allow-unknown-model`
    let such a model through, and the run then spent without limit under a
    ceiling its pre-flight said held — the web's mandatory one included.
    Refused in every paid command and its `--dry-run`, after the ceiling is
    known (a resume's may be its checkpoint's). With no ceiling the run may
    go ahead; its calls are counted as of unknown cost (`Usage.partial`).
    """
    unpriced = unpriced_models(provider, models)
    if unpriced and max_cost:
        raise ConfigError(
            f"the {provider!r} backend works out what each call cost from its own "
            f"price table, which has no price for {', '.join(unpriced)}: every call "
            f"would be booked at $0, so the ${max_cost:.2f} ceiling could never stop "
            f"the run. Use a model it prices ({', '.join(sorted(PRICE_TABLES[provider]))}), "
            "or the default 'claude_cli' backend, which is told each call's cost."
        )


class _Flags:
    """Flag, then `--config` file, then the default in the signature.

    Whether a flag was typed comes from Click, not from comparing it to its
    default — `--parts 1` against a file saying 3 is a deliberate override,
    and value-comparison would silently let the file win. Shared by every
    command that reads `--config`, through the one table `schema` publishes
    (`FLAG_KEYS`), so a key cannot be honoured by one and ignored by another
    that takes the same flag.
    """

    def __init__(self, ctx: typer.Context, settings: Config) -> None:
        self.ctx = ctx
        self.settings = settings
        self.resolved: dict[str, object] = {}

    def typed(self, name: str) -> bool:
        # Compared by name, not by enum identity. Typer vendors its own copy
        # of Click, so `click.core.ParameterSource` is a different class from
        # the one this context hands back and `==` is always False — which
        # silently disabled every override rather than failing loudly.
        source = self.ctx.get_parameter_source(name)
        return getattr(source, "name", "") == "COMMANDLINE"

    def __call__(self, value, name: str):
        block, key = FLAG_KEYS[name]
        resolved = self.settings.pick(value, on_cli=self.typed(name), block=block, key=key)
        self.resolved[name] = resolved
        return resolved

    def negated(self, value: bool, name: str) -> bool:
        """A `--no-*` flag, or its key set `false` in the file."""
        return bool(value) or self.settings.negates(name)

    def named(self, name: str) -> bool:
        """Set on the command line or in the file, rather than defaulted."""
        return self.typed(name) or self.settings.get(*FLAG_KEYS[name]) is not None

    #: Flags refused by a check of their own, in the words it has always used:
    #: a bad `--arcs` is a usage error, `--effort` and `--gate-failure` name
    #: their choices where they are used, and `--wpm` and `--parts` are the
    #: plan's, which says what a bundle holds (`check_plan`, `plan_duration`).
    OWN_CHECKS = frozenset({"arcs", "effort", "gate_failure", "wpm", "parts"})

    def check(self) -> None:
        """The flags typed here, held to the ranges the file is (`check_values`).
        The file's own values were checked when it was read."""
        check_values(
            {
                n: v
                for n, v in self.resolved.items()
                if self.typed(n) and n not in self.OWN_CHECKS
            }
        )


def _settings(ctx: typer.Context, config: Path | None) -> _Flags:
    try:
        return _Flags(ctx, load_config(config))
    except MnpError as exc:
        _fail(exc)


def _read_premise(premise: str, premise_file: Path | None) -> str:
    """`--premise`, or the file `--premise-file` names, or a refusal.

    A missing or undecodable file was a traceback outside every handler:
    nothing on stdout under `--json`, a Rich box on a `--log-json` stderr.

    Both at once is refused: the file used to win silently, so a premise
    typed to replace a file's was never the one written. A byte-order mark is
    not part of the premise (`utf-8-sig`); kept, it reached the prompt and
    made a resume from a `-p` of the same text refuse as a changed premise.
    """
    if premise_file and premise.strip():
        _refuse("give --premise or --premise-file, not both")
    if premise_file:
        try:
            premise = premise_file.read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeDecodeError) as exc:
            _fail(ConfigError(f"--premise-file {premise_file} cannot be read: {exc}"))
    if not premise.strip():
        _refuse("give --premise or --premise-file")
    return premise


#: Device names Windows reserves in every directory, with or without an
#: extension (`nul`, `NUL.txt`), and the characters it refuses in a name.
#: The console handles and the superscript ports are reserved too; the web's
#: own check (`mnp_web.commands.RESERVED_NAMES`) refused them and this did not.
_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"{port}{n}" for port in ("com", "lpt") for n in (*"123456789", "¹", "²", "³")}
)
_INVALID_CHARS = set('<>:"/\\|?*') | {chr(c) for c in range(32)}


def _folder_problem(path: Path) -> str:
    """Why `path` cannot hold a bundle that moves between machines, or ''.

    A bundle is copied from where it was written to where it is produced
    (NFR12), so its folder must be a name every system can create. On
    Windows `mkdir nul` "succeeds" and creates nothing and `draft..` creates
    `draft`; the first write inside either fails — after the blueprint was
    paid for, since nothing is written sooner. Checked by name, so the dry
    run refuses it for free.
    """
    for part in Path(path).parts[1 if Path(path).anchor else 0 :]:
        if problem := _name_problem(part):
            return problem
    return ""


def _name_problem(part: str) -> str:
    """Why one path component cannot be a folder name everywhere, or ''."""
    if part in ("", ".", ".."):
        return ""
    bad = sorted({c for c in part if c in _INVALID_CHARS})
    if bad:
        shown = ", ".join(repr(c) for c in bad)
        return f"folder name {part!r} contains {shown}, which Windows refuses in a name"
    if part != part.rstrip(". "):
        return (
            f"folder name {part!r} ends in a dot or a space, which Windows drops, "
            "so the folder written is not the one named"
        )
    if part.split(".", 1)[0].rstrip(" ").lower() in _RESERVED_NAMES:
        return f"folder name {part!r} is a device name Windows reserves; it cannot hold files"
    return ""


def _shown_premise(premise: str) -> str:
    """The premise for a dry run's report, as received: every character a
    literal, never Rich markup."""
    from rich.markup import escape

    return escape(premise)


def _check_folder(bundle: Path) -> None:
    problem = _folder_problem(bundle)
    if problem:
        _refuse(f"--output {bundle}: {problem}. Choose another name.")
    if bundle.exists() and not bundle.is_dir():
        # Found out otherwise only when the first paid pass writes into it.
        _refuse(f"--output {bundle} is a file, not a folder. Choose another --output.")
    outer = enclosing_story(bundle)
    if outer is not None:
        # A story inside a story is one nobody finds again: the Library never
        # walks a story's inside, a part folder gains a phantom bundle, and
        # `validate` of the outer story meets the inner one as a stray.
        _refuse(
            f"--output {bundle} is inside {outer.folder}, which is {outer.what} "
            f"(it holds {outer.marker}). A story is not written inside another "
            "story, nor into one of its parts: choose a folder beside it."
        )


#: The end of the range `_confirm_spend` quotes. Named in the payload so a
#: form can show the same figure the terminal prompt would have.
CONFIRMATION_QUOTES = "high"


def _price_json(
    shape: RunShape,
    low: RunEstimate,
    high: RunEstimate,
    left: WorkLeft | None = None,
) -> dict:
    """The estimate as `estimate --json` and `generate --dry-run --json` report it.

    `left` for a resume, whose figures are only what its checkpoint does not
    hold (`scope.remaining_only`), and whose arc count is the outline's once
    there is one.
    """
    arcs = left.arcs if left is not None else shape.arcs
    return {
        "backend": shape.provider,
        "model": shape.model,
        "models": dict(shape.models),
        "effort": shape.effort or None,
        # False when the figures were measured on another configuration and
        # are extrapolated. A consumer showing a cost to a person should say so.
        "measured": low.measured,
        "scope": {
            "through_part": shape.through_part,
            "chapters_priced": low.chapters,
            "audit": shape.run_audit,
            "originality_audit": shape.run_originality,
            "remaining_only": left is not None,
            # Above 1, the reconciliation audit's calls are in the figures.
            "chapter_workers": shape.chapter_workers,
        },
        "low": _run_json(low, arcs[0]),
        "high": _run_json(high, arcs[1]),
        "confirmation_uses": CONFIRMATION_QUOTES,
    }


def _price_facts(shape: RunShape, low: RunEstimate, high: RunEstimate) -> list[str]:
    """The same facts as `_price_json`, as lines for a person.

    One list for both human renderings, so the terminal cannot quietly carry
    less than the payload does.
    """
    model = shape.model or ", ".join(f"{name} {m}" for name, m in shape.models.items())
    lines = [
        f"[dim]backend[/]  {shape.provider} · {model}"
        + (f" · effort {shape.effort}" if shape.effort else "")
    ]
    if round(low.usd) != round(high.usd):
        lines.append(
            f"[dim]range[/]    ${low.usd:.0f} to ${high.usd:.0f} over "
            f"{shape.arcs[0]}-{shape.arcs[1]} arcs; the spend prompt quotes "
            f"${high.usd:.0f}"
        )
    if shape.through_part:
        lines.append(
            f"[dim]scope[/]    prose for part {shape.through_part} of "
            f"{shape.plan.parts} ({low.chapters} chapters); the blueprint, "
            "outline and all chapter plans cover the whole story"
        )
    skipped = [
        label
        for label, on in (
            ("consistency audit", shape.run_audit),
            ("originality audit", shape.run_originality),
        )
        if not on
    ]
    if skipped:
        lines.append(f"[dim]skips[/]    {' and '.join(skipped)}")
    # `scope.chapter_workers`, which the payload always carried and this did not.
    if shape.chapter_workers > 1:
        # Whether the figures price any reconciliation is theirs to say: none
        # under --no-audit (`estimate.reconcile_calls`), or with one arc.
        reconciles = sum(line.calls for line in high.lines if line.pass_name == "reconcile")
        if reconciles:
            priced = "a reconciliation audit per arc after the first is in the figures"
        elif not shape.run_audit:
            priced = "no reconciliation audit, the consistency audit being off"
        else:
            priced = "no reconciliation audit is in the figures"
        lines.append(f"[dim]workers[/]  {shape.chapter_workers} arcs written at once; {priced}")
    else:
        lines.append("[dim]workers[/]  1: arcs written in order, no reconciliation audit")
    lines.append(_measured_note(shape.provider, low.measured))
    unmeasured = _unmeasured_note(high)
    if unmeasured:
        lines.append(unmeasured)
    return lines


#: How each unmeasured pass was priced, in words (`estimate.BASIS`).
_BASIS_WORDS = {
    "derived": "derived from token arithmetic",
    "approximated": "approximated by the measured audit call",
}


def _unmeasured_note(run: RunEstimate) -> str:
    """Which lines of a price no measured run has made, for a person; the
    JSON says the same per line as `basis`."""
    said = [
        f"{line.pass_name} ({line.calls} call(s), {_BASIS_WORDS.get(line.basis, line.basis)})"
        for line in run.lines
        if line.basis != "measured"
    ]
    if not said:
        return ""
    return f"[dim]unmeasured[/] {'; '.join(said)}: no measured run has made them yet."


def _measured_note(provider: str, measured: bool, *, repairs: bool = True) -> str:
    """Whether the figures were measured on this configuration, for a person.

    The JSON carries the same fact as `measured`; this is its sentence, shared
    by every rendering that shows a price.
    """
    if measured:
        return (
            f"[dim]measured on {MEASURED_BACKEND} with {MEASURED_MODEL} at effort "
            f"{MEASURED_EFFORT}"
            + (", including the regenerations an ordinary run spends" if repairs else "")
            + ".[/]"
        )
    if provider != MEASURED_BACKEND:
        why = f"the {provider!r} figures are derived from token arithmetic"
    else:
        why = (
            f"the figures were measured on {MEASURED_MODEL} at effort "
            f"{MEASURED_EFFORT}, and this run uses a different model or "
            "effort; effort alone can move the time fourfold"
        )
    return f"[yellow]note[/]     {why}. Treat them as a rough guide."


def _progress(
    stage: str, detail: str, costs: CostTracker | None = None, **position: object
) -> None:
    """One progress beat, to a person and to a parser.

    Both, always, rather than one or the other by mode: the console line is
    dropped by Rich when nothing is attached to stdout, and the event is
    dropped unless `--log-json` asked for it, so neither costs anything when
    it is not wanted. Branching here instead would mean the two streams
    could carry different events, which is the bug the event stream exists
    to avoid.

    Given the run's `costs`, both carry the spend so far: a supervisor shows
    spend against the ceiling while the run goes (PRD 12.5), and has no
    other way to learn it before `run.finish` than to compute it.

    `position` is where the pass is, when it has one — `index` of `total`,
    with `arc_id`, `chapter_id`, `part` or `round` — as fields, so a Run
    screen's "chapter 3 of 10" is read from the event rather than parsed
    back out of `detail`, which is prose.
    """
    spent = f"  [dim]{_spend_so_far(costs)}[/]" if costs is not None and costs.calls else ""
    console.print(f"[dim]{stage:16}[/] {detail}{spent}")
    spend = _spend(costs) if costs is not None else {}
    emit("progress", f"{stage}: {detail}", stage=stage, detail=detail, **position, **spend)
    if _MODE.heartbeat is not None:
        # A compaction is reported inside the chapter it runs for, and the
        # heartbeat goes on saying the chapter (`ASIDE_STAGES`).
        if stage in ASIDE_STAGES:
            _MODE.heartbeat.aside(stage)
        else:
            _MODE.heartbeat.at(stage, detail, **position)


def _heartbeat_say(message: str, fields: dict[str, object]) -> None:
    """One heartbeat, to a person and to a parser (both, as `_progress`)."""
    finish = fields.get("projected_finish")
    when = f" · finish ~{str(finish)[11:16]} UTC" if finish else ""
    call = f"{fields['call_s']}s into a call" if fields.get("in_call") else "between calls"
    assumed = float(fields.get("assumed_usd") or 0)
    # What the ceiling assumes for calls of unknown cost, as the event says
    # and as `_spend_so_far` puts it.
    extra = f" (+${assumed:.2f} assumed)" if assumed else ""
    console.print(
        f"[dim]{'heartbeat':16} {fields.get('detail') or fields.get('stage')} — {call}"
        f" · ${float(fields.get('spent_usd') or 0):.2f} spent{extra}{when}[/]"
    )
    emit("heartbeat", message, **fields)


def _beating(backend, costs: CostTracker, *, planned_s: float, units: dict[str, float]):
    """This run's heartbeat (NFR18), and `backend` marked for it.

    Every provider call then counts as in flight on the heartbeat, in both
    write paths. Started with `run.start` (`_start_heartbeat`), a beat then
    follows at least every `HEARTBEAT_S` seconds until the run's terminal
    event (`_stop_heartbeat`).
    """
    _stop_heartbeat()
    _MODE.heartbeat = Heartbeat(
        costs=costs, say=_heartbeat_say, planned_s=planned_s, units=units
    )
    return BeatingProvider(backend, _MODE.heartbeat)


def _start_heartbeat() -> None:
    """After `run.start`, so nothing precedes it."""
    if _MODE.heartbeat is not None:
        _MODE.heartbeat.start()


def _spend_so_far(costs: CostTracker) -> str:
    """`$2.31 spent of $20.00`: the running total against the ceiling, with
    what it assumes for calls of unknown cost, which it counts too."""
    text = f"${costs.total_usd:.2f} spent"
    if costs.assumed_usd:
        text += f" (+${costs.assumed_usd:.2f} assumed)"
    return text + (f" of ${costs.max_usd:.2f}" if costs.max_usd else "")


def _spend_event(costs: CostTracker, stage: str) -> None:
    """One billed call, on the event stream: a `CostTracker.on_call` listener.

    `progress` carries the spend at every pass boundary, but a chapter is
    three calls and ten minutes, so between boundaries a supervisor's figure
    was up to a chapter stale — the chapter a ceiling is most likely to be
    crossed in. This is the same total, call by call. A person watching the
    terminal gets it on the progress line, a pass at a time; a line per call
    would bury the passes it annotates.
    """
    emit(
        "spend",
        f"{stage or 'call'}: {_spend_line(costs)}",
        stage=stage or None,
        max_cost=costs.max_usd or None,
        **_spend(costs),
    )


def _slug(text: str, limit: int = 40) -> str:
    import re

    base = re.sub(r"[^a-z0-9]+", "_", text.casefold()).strip("_")
    if len(base) <= limit:
        return base or "story"
    return base[:limit].rsplit("_", 1)[0] or base[:limit]


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Through a temporary file no link can sit at, moved over the target and
    # retried while a reader (mnp-web) holds it open on Windows.
    write_file(path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def _plan_line(plan) -> str:
    """One line describing what will be written, per part and in total."""
    per_part = (
        f"{plan.chapter_count} chapters, {plan.total_scenes} scenes, "
        f"{plan.total_words:,} words -> {format_duration(plan.estimated_final_s)}"
    )
    if plan.parts <= 1:
        return per_part
    return (
        f"{plan.parts} parts x ({per_part})\n"
        f"{' ' * 9}whole story: {plan.story_chapter_count} chapters, "
        f"{plan.story_words:,} words -> {format_duration(plan.story_duration_s)}"
    )


_NAMES_HELP = (
    "Protected-names list. Omit to discover one: $MNP_PROTECTED_NAMES, then "
    "config/protected_names.local.txt, then the packaged list."
)


def _as_path(value: object) -> Path | None:
    """Config gives strings where flags give Paths. Callers want Paths.

    An empty string is unset, not the current directory. `Path("")` is
    `Path(".")`, so a config key left blank to mean "use the default" would
    otherwise resolve to a directory and be reported as a missing file —
    and, worse, would count as a path the operator asked for, suppressing
    the discovery that the blank was meant to invoke.
    """
    if value is None or isinstance(value, Path):
        return value
    text = str(value).strip()
    return Path(text) if text else None


_EFFORT_HELP = (
    f"Reasoning effort: low | medium | high | xhigh | max. [default: {DEFAULT_EFFORT}]"
)

#: Backends that take `--effort`. Both pin it: `claude_cli` would otherwise
#: inherit the operator's own Claude Code setting, and the Claude API would
#: apply its default, `medium` on Opus 5.5 — neither what was measured.
_EFFORT_PINNED = frozenset({"claude_cli", "anthropic"})
#: Backends that take `--effort` when it is given. `antigravity_cli` takes
#: it without pinning it: its Gemini model ids carry their thinking level in
#: their names (`gemini-3.8-flash-high`).
_EFFORT_BACKENDS = _EFFORT_PINNED | {"antigravity_cli", "codex_cli"}


def _effort_for(provider: str, effort: str) -> str:
    """`--effort` as given, else the default where it is honoured.

    Pinned rather than left to the backend, which would otherwise apply
    whatever the operator's own Claude Code is set to — an interactive
    `xhigh` made every story call four times slower for the same output —
    or, on the Claude API, the model's own default.
    """
    return effort or (DEFAULT_EFFORT if provider in _EFFORT_PINNED else "")


def _check_effort(provider: str, effort: str) -> None:
    """`--effort` refused where it would be ignored, and a typo refused anywhere.

    Checked without building a provider, so `estimate` — which never builds
    one — refuses exactly what `generate` would.
    """
    if not effort:
        return
    if provider not in _EFFORT_BACKENDS:
        raise ConfigError(
            f"--effort applies to the {', '.join(sorted(_EFFORT_BACKENDS))} backends, "
            f"not {provider!r}"
        )
    if effort not in EFFORT_LEVELS:
        raise ConfigError(f"effort must be one of {', '.join(EFFORT_LEVELS)}, not {effort!r}")


def _backend(provider: str, *, timeout: int, effort: str):
    """The provider, refused if disabled and with `--effort` checked."""
    check_provider(provider)
    _check_effort(provider, effort)
    kwargs: dict[str, object] = {"timeout_s": float(timeout)}
    if effort:
        kwargs["effort"] = effort
    return get_provider(provider, **kwargs)


# Options that move the price. Declared once and used by both `estimate` and
# `generate`, so the free command and the pre-flight take the same flags with
# the same meaning — PRD 12.5's live form estimate asks `estimate` for exactly
# what `generate` will be run with.
DurationOpt = Annotated[str, typer.Option(help="Runtime of ONE part.")]
PartsOpt = Annotated[
    int, typer.Option(help="Split the story across this many videos. Each runs --duration.")
]
ThroughPartOpt = Annotated[
    int,
    typer.Option(help="Write prose only up to this part. Plans all of them. 0 = all."),
]
ChapterLengthOpt = Annotated[str, typer.Option(help="Target chapter length.")]
WpmOpt = Annotated[int, typer.Option(help="Narration rate.")]
ArcsOpt = Annotated[str, typer.Option(help="Arc count range, e.g. 5-8.")]
ProviderOpt = Annotated[
    str,
    typer.Option(
        help="LLM backend, the one account a run bills: claude_cli (the Claude "
        "Code CLI), codex_cli (Codex login), antigravity_cli (the "
        "Antigravity CLI, agy, billed to your Antigravity login; default model "
        "gemini-3.8-flash-high; not yet measured) or anthropic (the Claude API, "
        "billed per token to your API credentials; needs the anthropic extra; "
        "not yet measured). `mnp-story providers` says which can be used now."
    ),
]
ModelOpt = Annotated[str, typer.Option(help="Override every pass.")]
EffortOpt = Annotated[str, typer.Option(help=_EFFORT_HELP)]
NoAuditOpt = Annotated[
    bool, typer.Option("--no-audit", help="Skip the per-chapter consistency audit.")
]
NoOriginalityOpt = Annotated[
    bool,
    typer.Option(
        "--no-originality-audit",
        help="Skip the blueprint originality audit. The premise guard and name gate still run.",
    ),
]
AllowUnknownOpt = Annotated[
    bool,
    typer.Option(
        "--allow-unknown-model",
        help="Proceed with a model this pipeline has never been run against.",
    ),
]
AuditModelOpt = Annotated[
    str,
    typer.Option(
        help="Model for the audits: the blueprint's originality audit and each "
        "chapter's consistency audit. Overrides --model for them."
    ),
]
ChapterWorkersOpt = Annotated[
    int,
    typer.Option(
        help="Arcs to write concurrently. 1 keeps full continuity; more is "
        "faster, weakens it, and adds a reconciliation audit per arc after the first."
    ),
]
ConfigOpt = Annotated[
    Path | None,
    typer.Option(
        help="YAML defaults, the file generate reads: the keys this command "
        "takes. Flags override it; it overrides built-ins."
    ),
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable, on stdout alone.")]
YesOpt = Annotated[
    bool,
    typer.Option(
        "--yes",
        "-y",
        help="Confirm the spend without being asked. Required with no terminal.",
    ),
]
DryRunOpt = Annotated[
    bool,
    typer.Option("--dry-run", help="Pre-flight: check everything, spend nothing."),
]
LogJsonOpt = Annotated[
    bool,
    typer.Option(
        "--log-json",
        help="Stderr becomes one JSON object per line: progress, warnings, errors.",
    ),
]
LogLevelOpt = Annotated[
    str,
    typer.Option(
        help="Module log verbosity: " + ", ".join(LOG_LEVELS[:-1]) + f" or {LOG_LEVELS[-1]}."
    ),
]


@app.command()
def estimate(
    ctx: typer.Context,
    duration: DurationOpt = "3h",
    parts: PartsOpt = 1,
    through_part: ThroughPartOpt = 0,
    chapter_length: ChapterLengthOpt = "12m",
    wpm: WpmOpt = 150,
    arcs: ArcsOpt = "5-8",
    provider: ProviderOpt = "claude_cli",
    model: ModelOpt = "",
    audit_model: AuditModelOpt = "",
    effort: EffortOpt = "",
    no_audit: NoAuditOpt = False,
    no_originality_audit: NoOriginalityOpt = False,
    allow_unknown_model: AllowUnknownOpt = False,
    chapter_workers: ChapterWorkersOpt = 1,
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Print the plan and the price for a run. Makes no API calls.

    Takes every option that moves the price, with the meaning `generate`
    gives it, so this quotes the run that will actually be bought — and the
    `--config` file `generate` reads, so a preset's price is its own.
    """
    _begin("estimate", as_json=as_json)
    flags = _settings(ctx, config)
    duration = flags(duration, "duration")
    parts = flags(parts, "parts")
    chapter_length = flags(chapter_length, "chapter_length")
    wpm = flags(wpm, "wpm")
    arcs = flags(arcs, "arcs")
    provider = flags(provider, "provider")
    model = flags(model, "model")
    audit_model = flags(audit_model, "audit_model")
    effort = flags(effort, "effort")
    no_originality_audit = flags.negated(no_originality_audit, "no_originality_audit")
    try:
        flags.check()
        shape = _run_shape(
            duration=duration,
            parts=parts,
            chapter_length=chapter_length,
            wpm=wpm,
            arcs=arcs,
            provider=provider,
            model=model,
            effort=effort,
            through_part=through_part,
            no_audit=no_audit,
            no_originality_audit=no_originality_audit,
            allow_unknown_model=allow_unknown_model,
            audit_model=audit_model,
            chapter_workers=chapter_workers,
        )
    except MnpError as exc:
        _fail(exc)
    except ValueError:
        _refuse(f"--arcs must be a range such as 5-8, not {arcs!r}")
    plan = shape.plan
    low, high = shape.price()

    if as_json:
        _print_json(
            {
                "schema_version": REPORT_SCHEMA,
                "plan": _plan_json(plan),
                "estimate": _price_json(shape, low, high),
            }
        )
        return

    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_row("target", format_duration(plan.target_duration_s))
    table.add_row("narration", format_duration(plan.narration_s))
    table.add_row(
        "assembly overhead",
        f"{plan.assembly_overhead_s:+.0f}s  (padding + title cards, less crossfades)",
    )
    table.add_row("projected final", format_duration(plan.estimated_final_s))
    table.add_row("", "")
    table.add_row("chapters", str(plan.chapter_count))
    table.add_row("scenes", f"{plan.total_scenes}  ({plan.scenes_per_chapter}/chapter)")
    table.add_row("words", f"{plan.total_words:,}  ({plan.words_per_chapter:,}/chapter)")
    if plan.parts > 1:
        table.add_row("", "")
        table.add_row("parts", f"{plan.parts} videos of the above")
        table.add_row("whole story", format_duration(plan.story_duration_s))
        table.add_row("", f"{plan.story_chapter_count} chapters, {plan.story_words:,} words")

    # The same shape `--dry-run` prices, so the free command and the
    # pre-flight can never quote different numbers for the same run.
    table.add_row("", "")
    table.add_row("est. cost", f"${low.usd:.0f}  over {low.calls} calls")
    table.add_row("est. time", low.wall_clock)
    console.print(table)
    for line in _price_facts(shape, low, high):
        console.print(line)


#: What an outline costs on the defaults, from the figures `estimate` quotes
#: (`estimate_outline`). The help used to say "roughly a dollar" against a
#: measured $0.58, and a typed figure drifts the first time a run is measured.
_OUTLINE_PRICE = estimate_outline()
_OUTLINE_COST = (
    f"${_OUTLINE_PRICE.usd:.2f} and {max(1, round(_OUTLINE_PRICE.seconds / 60))} minutes"
)

_OUTLINE_HELP = f"""Generate the story bible and arc outline, for review before any spend.

    This is the cheap half of the cheap half: about {_OUTLINE_COST} on
    the defaults for the shape of the whole story, read in ten minutes,
    against many times that to write its prose (`mnp-story estimate` prices
    both).

    `--dry-run` runs every guard this command runs before its first paid
    call, and the premise guard the bible pass would, then prices the run
    and stops; with `--json` that pre-flight is one object on stdout. The
    run shows its price and asks first; with no terminal it needs `--yes`.

    `--config` is the file `generate` reads, so a preset shapes the outline
    reviewed here as it will shape the story written from it.
    """


@app.command(help=_OUTLINE_HELP)
def outline(
    ctx: typer.Context,
    premise: Annotated[str, typer.Option("--premise", "-p", help="One-line premise.")] = "",
    premise_file: Annotated[
        Path | None, typer.Option(help="Read the premise from a file.")
    ] = None,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Bundle directory.")
    ] = None,
    duration: Annotated[str, typer.Option(help="Runtime of ONE part.")] = "3h",
    parts: Annotated[
        int,
        typer.Option(help="Plan across this many videos. Each runs --duration."),
    ] = 1,
    chapter_length: ChapterLengthOpt = "12m",
    wpm: WpmOpt = 150,
    arcs: Annotated[str, typer.Option(help="Arc count range, e.g. 5-8.")] = "5-8",
    provider: ProviderOpt = "claude_cli",
    model: Annotated[str, typer.Option(help="Model for bible and outline.")] = "",
    audit_model: Annotated[
        str, typer.Option(help="Model for the blueprint's originality audit.")
    ] = "",
    protected_names: Annotated[Path | None, typer.Option(help=_NAMES_HELP)] = None,
    no_name_gate: Annotated[
        bool,
        typer.Option(
            "--no-name-gate",
            help="Run without a protected-names list. Deliberate, not default.",
        ),
    ] = False,
    no_originality_audit: NoOriginalityOpt = False,
    allow_unknown_model: AllowUnknownOpt = False,
    timeout: Annotated[int, typer.Option(help="Per-call timeout, seconds.")] = 300,
    effort: EffortOpt = "",
    max_cost: Annotated[float, typer.Option(help="USD ceiling; 0 = unlimited.")] = 0.0,
    config: ConfigOpt = None,
    dry_run: DryRunOpt = False,
    yes: YesOpt = False,
    as_json: JsonOpt = False,
    log_json: LogJsonOpt = False,
    log_level: LogLevelOpt = "WARNING",
) -> None:
    # The help is `_OUTLINE_HELP`, whose price is computed, not typed.
    _begin("outline", log_level=log_level, as_json=as_json, log_json=log_json)

    premise = _read_premise(premise, premise_file)
    flags = _settings(ctx, config)
    duration = flags(duration, "duration")
    parts = flags(parts, "parts")
    chapter_length = flags(chapter_length, "chapter_length")
    wpm = flags(wpm, "wpm")
    arcs = flags(arcs, "arcs")
    provider = flags(provider, "provider")
    model = flags(model, "model")
    audit_model = flags(audit_model, "audit_model")
    timeout = flags(timeout, "timeout")
    effort = flags(effort, "effort")
    max_cost = flags(max_cost, "max_cost")
    protected_names = _as_path(flags(protected_names, "protected_names"))
    no_name_gate = flags.negated(no_name_gate, "no_name_gate")
    no_originality_audit = flags.negated(no_originality_audit, "no_originality_audit")

    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M")
    bundle = output or Path("stories") / f"{_slug(premise)}_{stamp}"
    _check_folder(bundle)

    defaults = default_models_for(provider)
    bible_model = model or defaults["bible"]
    outline_model = model or defaults["outline"]
    audit = audit_model or defaults["audit"]
    effort = _effort_for(provider, effort)
    models = {"bible": bible_model, "outline": outline_model, "audit": audit}

    try:
        flags.check()
    except MnpError as exc:
        _fail(exc)
    try:
        requested = parse_arc_range(arcs)
    except ValueError:
        _refuse(f"--arcs must be a range such as 5-8, not {arcs!r}")
    try:
        plan = plan_duration(
            parse_duration(duration),
            words_per_minute=wpm,
            chapter_target_s=parse_duration(chapter_length),
            parts=parts,
        )
        # What `generate` will hold the story to, refused here for free: the
        # outline of a plan no bundle can hold is paid for and never used.
        check_plan(plan)
        # The same clamping the full run applies, so the outline reviewed here
        # is the outline `generate` will actually ask for.
        arc_range = _clamp_arcs(requested, plan.story_chapter_count, floor=plan.parts)
        _check_models(models, allow_unknown_model)
        _check_priced(provider, models, max_cost)
        names = ProtectedNames.load(protected_names, required=not no_name_gate)
        backend = _backend(provider, timeout=timeout, effort=effort)
    except MnpError as exc:
        _fail(exc)

    # An outline writes a checkpoint, and so starts over on one already in
    # -o — replaced, like the outline files. Not one holding chapters: those
    # are paid for, and once it is replaced they can never be resumed.
    state_path = bundle / ".work" / STATE_FILE
    # One writer per story folder, before the checkpoint is read (`generate`).
    if not dry_run:
        _hold_story(bundle)
    written = _chapters_held(state_path)
    if written:
        _refuse(
            f"{state_path} holds a run with {written} chapter(s) written; an "
            "outline here would replace its checkpoint and they could no longer "
            "be resumed. Use another --output, continue it with `generate "
            "--resume`, or delete the checkpoint to start over."
        )

    # Every guard above has run — premise, arc range, duration, protected
    # names, provider, effort, the checkpoint — so this is the pre-flight
    # `generate --dry-run` is, for the command a browser's first paid action
    # is (PRD 12.6). The premise guard normally runs inside the bible pass,
    # the first paid call, so it is called here: a blocked premise should
    # fail for free.
    if dry_run:
        try:
            check_premise(premise, names)
        except MnpError as exc:
            _fail(exc)
        preflight = _OutlineDryRun(
            plan=plan,
            arcs=arc_range,
            provider=provider,
            models=models,
            effort=effort,
            run_originality=not no_originality_audit,
            bundle=bundle,
            max_cost=max_cost,
            name_gate=not no_name_gate,
            premise=premise,
        )
        _print_preflight(preflight, bundle)
        return

    # Asked like every paid command, and refused with nobody to answer
    # unless `--yes` (`_confirm_spend`): cheap is not free.
    if not yes:
        _confirm_spend(
            estimate_outline(
                provider, run_originality=not no_originality_audit, models=models, effort=effort
            ),
            losses=(
                [
                    (
                        f"starts over on the checkpoint in {state_path}, replaced at "
                        "this outline's first checkpoint",
                        False,
                    )
                ]
                if state_path.is_file()
                else []
            ),
        )

    costs = CostTracker(max_usd=max_cost, on_call=_spend_event, assume=assume_for(provider))
    retry = RetryConfig()

    # The checkpoint `generate --resume` continues (PRD 6.9): the reviewed
    # blueprint and arc outline, the spend, and an agreement that covers
    # only them, so the prose is confirmed when it is bought. Its identity is
    # the one `generate` computes, and it records the models of the two
    # passes it holds; the others are chosen when the story is written.
    state = StoryState(
        fingerprint=fingerprint(premise, plan, None, arc_range),
        identity=state_identity(premise, plan, arc_range),
        premise=premise,
        agreed=Agreement(scope="outline", audit=False, max_cost=max_cost),
    )
    held = {"bible": bible_model, "outline": outline_model}
    # Whether the checkpoint in -o is this outline's to write: none was
    # there, or this run has saved its own. Until then a failure leaves the
    # one there alone — an interrupted `generate`'s blueprint, outline and
    # plans, which a confirmed run bought — rather than replacing it with
    # an outline that never got as far as a blueprint.
    owned = not state_path.is_file()

    def checkpoint() -> None:
        nonlocal owned
        state.record_models(held)
        state.save(state_path, costs=costs)
        owned = True

    def spend_failed(_costs: CostTracker, _stage: str) -> None:
        # In memory the state only ever holds finished passes, so it is
        # always safe to save whole — once it is this run's to save.
        if owned:
            checkpoint()

    costs.on_failure = spend_failed
    _MODE.costs = costs

    console.print(f"[dim]premise[/]  {premise}")
    console.print(f"[dim]plan[/]     {_plan_line(plan)}\n")
    backend = _beating(
        backend,
        costs,
        planned_s=estimate_outline(
            provider, run_originality=not no_originality_audit, models=models, effort=effort
        ).seconds,
        units=unit_seconds(backend=provider, run_originality=not no_originality_audit),
    )
    # Before the first paid call, as for `generate`, so a supervisor has a
    # record of what it started even if the bible pass dies.
    emit(
        "run.start",
        f"outline {plan.story_chapter_count} chapters into {bundle}",
        command="outline",
        bundle=str(bundle),
        premise=premise,
        chapters=plan.story_chapter_count,
        chapters_per_part=plan.chapter_count,
        parts=plan.parts,
        provider=provider,
        models=models,
        effort=effort or None,
        max_cost=max_cost or None,
    )
    _start_heartbeat()

    result = None
    try:
        _progress("bible", "world, cast, power system", costs)
        result = generate_bible(
            premise,
            provider=backend,
            model=bible_model,
            audit_model=audit,
            protected=names,
            costs=costs,
            retry=retry,
            run_audit=not no_originality_audit,
        )
        state.record_bible(result)
        checkpoint()
        _report_bible(result)
        costs.checkpoint(where="bible")

        _progress("outline", "arcs, escalation, threads", costs)
        outline_result = generate_outline(
            result.bible,
            plan,
            provider=backend,
            model=outline_model,
            costs=costs,
            retry=retry,
            arcs_range=arc_range,
        )
        state.outline = outline_result.outline
        state.stage = "outline"
        checkpoint()
        _report_outline(outline_result, plan)
    except BaseException as exc:
        # The spend, whatever stopped it — a failed call is spend — and a
        # blueprint the ceiling stopped after, which is paid for; keep both.
        # Not over another run's checkpoint before this one has its own.
        try:
            if owned:
                checkpoint()
            else:
                logging.getLogger(__name__).warning(
                    "%s holds another run's checkpoint, left as it was; this "
                    "outline's spend before its first checkpoint is not recorded",
                    state_path,
                )
        except Exception:
            logging.getLogger(__name__).exception("could not record the spend")
        if result is not None:
            _write_bible_only(bundle, result)
        if isinstance(exc, MnpError):
            _fail(exc, bundle=str(bundle), **_spend(costs))
        raise

    _write_bundle(bundle, premise, plan, result, outline_result, costs)
    _stop_heartbeat()

    console.print(f"\n[bold green]OK[/]  {bundle}   {_spend_line(costs)}")
    console.print(
        "[dim]review story_bible.json and outline.json, then write the story from "
        "them — it shows the price of the prose first:\n"
        f"  mnp-story generate ... -o {bundle} --resume[/]"
    )
    emit(
        "run.finish",
        f"outline — {bundle}",
        command="outline",
        bundle=str(bundle),
        title=result.bible.title,
        arcs=len(outline_result.outline.arcs),
        chapters=outline_result.outline.total_chapters,
        parts=plan.parts,
        warnings=len(result.warnings),
        exit_code=0,
        **_spend(costs),
    )
    if as_json:
        _print_json(
            {
                "schema_version": REPORT_SCHEMA,
                "bundle": str(bundle),
                "plan": _plan_json(plan),
                "bible": _bible_json(result),
                "outline": _outline_json(outline_result, plan),
                **_spend(costs),
                "costs": costs.summary(),
                "exit_code": 0,
            }
        )


def _bible_json(result) -> dict:
    """What `_report_bible` prints, as data. The whole model is in story_bible.json."""
    b = result.bible
    verdict = result.originality
    return {
        "title": b.title,
        "hook": b.hook,
        "tiers": list(b.power_system.tiers),
        "cost_of_power": b.power_system.cost_of_power,
        "cast": [
            {"character_id": c.character_id, "name": c.name, "role": c.role}
            for c in b.characters
        ],
        "originality": (
            {"overlap_type": verdict.overlap_type, "risk": verdict.risk} if verdict else None
        ),
        "warnings": list(result.warnings),
    }


def _outline_json(result, plan) -> dict:
    """What `_report_outline` prints, as data: arcs, the part split, the threads."""
    o = result.outline
    part_of_arc: dict[str, int] = {}
    split_error = None
    parts: list[dict] = []
    if plan.parts > 1:
        try:
            for number, arcs in enumerate(o.assign_parts(plan.parts), start=1):
                for arc in arcs:
                    part_of_arc[arc.arc_id] = number
                parts.append(
                    {
                        "number": number,
                        "ends_on": arcs[-1].title,
                        "chapters": sum(a.chapter_count for a in arcs),
                        "arcs": [a.arc_id for a in arcs],
                    }
                )
        except ValueError as exc:
            split_error = str(exc)
    return {
        "total_chapters": o.total_chapters,
        "repaired": result.attempts > 1,
        "arcs": [
            {
                "arc_id": arc.arc_id,
                "title": arc.title,
                "tier_start": arc.tier_start,
                "tier_end": arc.tier_end,
                "stakes_start": arc.stakes_start,
                "stakes_end": arc.stakes_end,
                "chapter_count": arc.chapter_count,
                "part": part_of_arc.get(arc.arc_id),
            }
            for arc in o.arcs
        ],
        "parts": parts,
        "split_error": split_error,
        "threads": [
            {
                "thread_id": t.thread_id,
                "importance": t.importance,
                "question": t.question,
                "opened_in_arc": t.opened_in_arc,
                "must_close_by_arc": t.must_close_by_arc,
                "closes_in_part": part_of_arc.get(o.arc_id_for(t.must_close_by_arc)),
            }
            for t in o.thread_registry
        ],
    }


def _report_bible(result) -> None:
    b = result.bible
    console.print(f"[bold]{b.title}[/]")
    console.print(f"  [dim]hook[/]   {b.hook}")
    console.print(f"  [dim]ladder[/] {' < '.join(b.power_system.tiers)}")
    console.print(f"  [dim]cost[/]   {b.power_system.cost_of_power}")
    console.print("  [dim]cast[/]   " + ", ".join(f"{c.name} ({c.role})" for c in b.characters))
    if result.originality:
        verdict = result.originality
        colour = {"tropes_only": "green", "none": "green"}.get(verdict.overlap_type, "yellow")
        console.print(
            f"  [dim]origin[/] [{colour}]{verdict.overlap_type}[/] (risk {verdict.risk})"
        )
    for warning in result.warnings:
        console.print(f"  [yellow]warn[/]   {warning}")


def _report_outline(result, plan=None) -> None:
    o = result.outline
    parts = getattr(plan, "parts", 1) or 1
    console.print(
        f"\n[bold]{len(o.arcs)} arcs, {o.total_chapters} chapters[/]"
        + (f" across {parts} parts" if parts > 1 else "")
        + ("  [yellow](repaired)[/]" if result.attempts > 1 else "")
    )

    # Which part each arc falls in. This is the whole reason to review a
    # multi-part outline: the split is decided here, on arc boundaries, and
    # it is far cheaper to reject now than after the prose is bought.
    part_of_arc: dict[str, int] = {}
    if parts > 1:
        try:
            for number, arcs in enumerate(o.assign_parts(parts), start=1):
                for arc in arcs:
                    part_of_arc[arc.arc_id] = number
        except ValueError as exc:
            console.print(f"  [yellow]warn[/]   cannot split: {exc}")

    table = Table(box=None, pad_edge=False, header_style="dim")
    if part_of_arc:
        table.add_column("part")
    table.add_column("arc")
    table.add_column("title")
    table.add_column("tier")
    table.add_column("stakes")
    table.add_column("ch", justify="right")
    previous = None
    for arc in o.arcs:
        cells = [
            arc.arc_id,
            arc.title,
            f"{arc.tier_start} -> {arc.tier_end}",
            f"{arc.stakes_start}->{arc.stakes_end}",
            str(arc.chapter_count),
        ]
        if part_of_arc:
            number = part_of_arc.get(arc.arc_id)
            # Name the part once per group, so the cuts are visible at a glance.
            cells.insert(0, f"part {number}" if number != previous else "")
            previous = number
        table.add_row(*cells)
    console.print(table)

    if part_of_arc:
        for number, arcs in enumerate(o.assign_parts(parts), start=1):
            chapters = sum(a.chapter_count for a in arcs)
            console.print(
                f"  [dim]part {number}[/] ends on [bold]{arcs[-1].title}[/] "
                f"[dim]({chapters} chapters, {len(arcs)} arc(s))[/]"
            )

    for thread in o.thread_registry:
        closes_in = part_of_arc.get(o.arc_id_for(thread.must_close_by_arc))
        where = f", part {closes_in}" if closes_in else ""
        console.print(
            f"  [dim]{thread.importance:5}[/] {thread.question} "
            f"[dim](arc {thread.opened_in_arc} -> by {thread.must_close_by_arc}"
            f"{where})[/]"
        )


def _chapters_held(state_path: Path) -> int:
    """How many chapters the checkpoint at `state_path` holds; 0 when there is
    none, or none that reads — that one `outline` replaces, as it always has."""
    if not state_path.is_file():
        return 0
    try:
        state = StoryState.model_validate_json(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    return len(state.chapters)


def _write_bible_only(bundle: Path, bible_result) -> None:
    """The blueprint alone, when the outline never came: it is paid for."""
    bundle.mkdir(parents=True, exist_ok=True)
    _write_json(bundle / "story_bible.json", bible_result.bible.model_dump(mode="json"))
    _write_json(bundle / "originality_report.json", bible_result.report())


def _write_bundle(bundle, premise, plan, bible_result, outline_result, costs) -> None:
    bundle.mkdir(parents=True, exist_ok=True)
    _write_json(bundle / "story_bible.json", bible_result.bible.model_dump(mode="json"))
    _write_json(bundle / "outline.json", outline_result.outline.model_dump(mode="json"))
    _write_json(bundle / "originality_report.json", bible_result.report())
    _write_json(
        bundle / "plan.json",
        {
            "premise": premise,
            "target_duration_s": plan.target_duration_s,
            "words_per_minute": plan.words_per_minute,
            "chapter_count": plan.chapter_count,
            "scenes_per_chapter": plan.scenes_per_chapter,
            "total_scenes": plan.total_scenes,
            "total_words": plan.total_words,
            "assembly_overhead_s": plan.assembly_overhead_s,
            "estimated_final_s": plan.estimated_final_s,
            # Every figure above is one part's. Without these a reader could
            # not tell a one-hour story from one hour of a three-part one.
            "parts": plan.parts,
            "story_chapter_count": plan.story_chapter_count,
            "costs": costs.summary(),
            "generated_at": datetime.now(UTC).isoformat(),
        },
    )


def _plan_fits(plan: DurationPlan, state: StoryState | None) -> None:
    """`check_plan` for a run from `state`: against its outline's split once
    it has one, since that is what the bundles will hold; else the plan's.

    A held outline is refused only for what cannot fit (`held=True`): one an
    earlier build accepted and started buying must stay resumable."""
    outline = state.outline if state is not None else None
    if outline is None:
        check_plan(plan)
        return
    try:
        split = outline.assign_parts(plan.parts)
    except ValueError:
        check_plan(plan)
        return
    check_plan(
        plan, part_chapters=[sum(a.chapter_count for a in arcs) for arcs in split], held=True
    )


def _banned_phrases(path: Path | None) -> tuple[str, ...]:
    """The banned-phrase list; an explicit path that is not a file is a
    `ConfigError`, never an empty list (`gates.load_banned_phrases`)."""
    return load_banned_phrases(path)


@app.command()
def generate(
    ctx: typer.Context,
    premise: Annotated[str, typer.Option("--premise", "-p", help="One-line premise.")] = "",
    premise_file: Annotated[
        Path | None, typer.Option(help="Read the premise from a file.")
    ] = None,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Bundle directory.")
    ] = None,
    duration: DurationOpt = "3h",
    parts: PartsOpt = 1,
    through_part: ThroughPartOpt = 0,
    chapter_length: ChapterLengthOpt = "12m",
    wpm: WpmOpt = 150,
    arcs: ArcsOpt = "5-8",
    provider: ProviderOpt = "claude_cli",
    model: ModelOpt = "",
    audit_model: AuditModelOpt = "",
    max_principal: Annotated[int, typer.Option(help="Cap on principal cast members.")] = 5,
    allow_unknown_model: AllowUnknownOpt = False,
    chapter_workers: ChapterWorkersOpt = 1,
    config: Annotated[
        Path | None,
        typer.Option(help="YAML defaults. Flags override it; it overrides built-ins."),
    ] = None,
    protected_names: Annotated[Path | None, typer.Option(help=_NAMES_HELP)] = None,
    no_name_gate: Annotated[
        bool,
        typer.Option(
            "--no-name-gate",
            help="Run without a protected-names list. Deliberate, not default.",
        ),
    ] = False,
    banned_phrases: Annotated[
        Path | None, typer.Option(help="Banned-phrases list. Omit for the packaged one.")
    ] = None,
    no_audit: NoAuditOpt = False,
    no_originality_audit: NoOriginalityOpt = False,
    resume: Annotated[
        bool,
        typer.Option("--resume", help="Continue an interrupted run in --output."),
    ] = False,
    force: Annotated[
        bool,
        typer.Option("--force", help="Overwrite a finished bundle in --output."),
    ] = False,
    gate_failure: Annotated[
        str,
        typer.Option(
            help="Gate policy: regenerate (rewrite within the budget) | warn "
            "(report only, no repairs) | fail (any gate failure aborts: no "
            "repairs, and no part written after the first that fails). "
            "Structural gates fail the run regardless."
        ),
    ] = "regenerate",
    max_regenerations: Annotated[
        int | None,
        typer.Option(
            help="Chapter rewrites for the whole story, every kind. "
            "[default: 0.55 per chapter, rounded up, at least 6]"
        ),
    ] = None,
    max_gate_rounds: Annotated[
        int, typer.Option(help="Gate-then-rewrite rounds per part before the verdict stands.")
    ] = 3,
    duration_tolerance: Annotated[
        float,
        typer.Option(
            help="How far a part's projected narration may miss its target, as a "
            "fraction, before the duration gate fails it."
        ),
    ] = GateConfig.duration_tolerance,
    timeout: Annotated[
        int, typer.Option(help="Per-call timeout. Chapter prose needs room.")
    ] = 900,
    effort: EffortOpt = "",
    max_cost: Annotated[float, typer.Option(help="USD ceiling; 0 = unlimited.")] = 0.0,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Pre-flight: check everything, spend nothing."),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="With --dry-run: the whole pre-flight as JSON on stdout."),
    ] = False,
    yes: YesOpt = False,
    log_level: LogLevelOpt = "WARNING",
    log_json: LogJsonOpt = False,
) -> None:
    """Generate a complete story bundle, ready for mnp-produce.

    The expensive half of the cheap half. Read `transcript.txt` before
    committing to production, and `--dry-run` before committing to this.
    """
    _begin("generate", log_level=log_level, as_json=as_json, log_json=log_json)

    # A run's stdout is a progress report for a person, and a run that
    # printed one JSON object at the end would leave its supervisor blind
    # for hours. The machine-readable form of a real run is the event stream.
    if as_json and not dry_run:
        _refuse(
            "--json reports a --dry-run; follow a real run with --log-json, "
            "which streams progress and the outcome as JSON on stderr"
        )

    premise = _read_premise(premise, premise_file)

    # Without --output the bundle directory carries a timestamp, so a second
    # invocation would look in a directory the first one never wrote to and
    # silently start over. Refusing here costs a retyped flag; not refusing
    # costs the whole run again.
    if resume and output is None:
        _refuse(
            "--resume needs --output to say which run to continue; without it "
            "the bundle directory is timestamped and a second run would start "
            "from scratch"
        )

    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M")
    bundle = output or Path("stories") / f"{_slug(premise)}_{stamp}"
    state_path = bundle / ".work" / STATE_FILE
    _check_folder(bundle)

    # Checked before anything else is loaded, because it is the only guard
    # here protecting something irreplaceable. A finished bundle is hours of
    # work and real money, and overwriting one because a directory name was
    # reused has no undo. A half-finished directory is not a collision — that
    # is what --resume is for.
    finished = (bundle / "script.json").is_file() or any(bundle.glob("part_*/script.json"))
    if finished and not (resume or force):
        _refuse(
            f"{bundle} already holds a finished bundle. Use --resume to "
            "continue an interrupted run, --force to overwrite it, or choose "
            "another --output."
        )

    # A resume skips the cost confirmation for whatever its run already
    # agreed to (`StoryState.agreed`). With no checkpoint there is no such
    # run: the runner would start from nothing, and a mistyped -o became a
    # whole new story bought without a prompt. Refused rather than treated as
    # a fresh run, because a fresh run was not what was asked for — and
    # dropping --resume gets one, confirmation included.
    if resume and not state_path.is_file():
        _refuse(
            f"--resume found no checkpoint at {state_path}, so there is no run "
            "there to continue. Check --output, or drop --resume to start a new "
            "run (which shows its cost first)."
        )

    # Precedence: flag, then file, then the default in the signature, every
    # key through FLAG_KEYS (`_Flags`) — the table `schema` publishes is the
    # one this resolves, so a flag missing from it fails here, not silently.
    # The file's values were typed and range-checked as it was read.
    flags = _settings(ctx, config)
    duration = flags(duration, "duration")
    parts = flags(parts, "parts")
    chapter_length = flags(chapter_length, "chapter_length")
    wpm = flags(wpm, "wpm")
    arcs = flags(arcs, "arcs")
    provider = flags(provider, "provider")
    model = flags(model, "model")
    audit_model = flags(audit_model, "audit_model")
    timeout = flags(timeout, "timeout")
    effort = flags(effort, "effort")
    max_cost = flags(max_cost, "max_cost")
    gate_failure = flags(gate_failure, "gate_failure")
    max_gate_rounds = flags(max_gate_rounds, "max_gate_rounds")
    max_principal = flags(max_principal, "max_principal")
    max_regenerations = flags(max_regenerations, "max_regenerations")
    duration_tolerance = flags(duration_tolerance, "duration_tolerance")
    # YAML hands back strings where the flags hand back Paths, and
    # `_banned_phrases` calls `.is_file()` on whatever it is given.
    banned_phrases = _as_path(flags(banned_phrases, "banned_phrases"))
    protected_names = _as_path(flags(protected_names, "protected_names"))
    no_name_gate = flags.negated(no_name_gate, "no_name_gate")
    no_originality_audit = flags.negated(no_originality_audit, "no_originality_audit")

    if gate_failure not in GATE_POLICIES:
        _refuse(
            f"--gate-failure must be one of {', '.join(GATE_POLICIES)}, not {gate_failure!r}"
        )

    try:
        # The flags typed here, to the ranges the file is held to: a count
        # or a ceiling out of range is refused before anything runs.
        flags.check()
        shape = _run_shape(
            duration=duration,
            parts=parts,
            chapter_length=chapter_length,
            wpm=wpm,
            arcs=arcs,
            provider=provider,
            model=model,
            effort=effort,
            through_part=through_part,
            no_audit=no_audit,
            no_originality_audit=no_originality_audit,
            allow_unknown_model=allow_unknown_model,
            audit_model=audit_model,
            # A resume is held to its checkpoint's outline, below.
            fits=not resume,
            chapter_workers=chapter_workers,
        )
    except MnpError as exc:
        _fail(exc)
    except ValueError:
        _refuse(f"--arcs must be a range such as 5-8, not {arcs!r}")
    plan, models, effort = shape.plan, shape.models, shape.effort
    try:
        names = ProtectedNames.load(protected_names, required=not no_name_gate)
        # Here, before the dry run returns: a mistyped list is refused in the
        # free pre-flight, never discovered as a gate that checked nothing.
        phrases = _banned_phrases(banned_phrases)
        backend = _backend(provider, timeout=timeout, effort=effort)
    except MnpError as exc:
        _fail(exc)
    # Sized to the whole story unless set, so the dry run, the banner and the
    # runner all quote the one number the run will actually hold to.
    if max_regenerations is None:
        max_regenerations = default_regenerations(plan.story_chapter_count)

    # One writer per story folder, from before the checkpoint is read to the
    # end of the run: a second `generate` on the folder — a terminal's, or
    # one mnp-web started — would write its checkpoint over this one's and
    # hold its own ceiling against the same spend. A dry run writes nothing.
    if not dry_run:
        _hold_story(bundle)

    # The checkpoint a resume continues, through every check the runner
    # makes before it reuses one — identity, the model of each pass it
    # holds, the write mode — so the pre-flight cannot pass a checkpoint the
    # run refuses, and so a resume is priced from what it holds.
    held: StoryState | None = None
    if resume:
        try:
            held = open_checkpoint(
                state_path,
                premise=premise,
                plan=plan,
                models=models,
                arcs_range=shape.arcs,
                chapter_workers=chapter_workers,
            )
            # Against what its outline holds, when it holds one: the plan's
            # tolerance would refuse a story whose outline fits, stranding the
            # checkpoint, and pass one whose outline does not.
            _plan_fits(plan, held)
        except MnpError as exc:
            _fail(exc)

    # The ceiling a resume runs under is the one its run agreed, unless one
    # is named here: a resume without --max-cost ran with none at all.
    # Named on the command line or in --config, it replaces the old one —
    # raising it and resuming is the recovery from a ceiling stop.
    ceiling_inherited = False
    named = flags.named("max_cost")
    if held is not None and held.agreed is not None and not named:
        max_cost = held.agreed.max_cost
        ceiling_inherited = True
    try:
        _check_priced(provider, models, max_cost)
    except MnpError as exc:
        _fail(exc)

    # What this invocation buys, and whether it needs a confirmation. A new
    # run always does. A resume does only for what its run did not agree to
    # (`agreement_gap`) — the next part, every remaining part, an audit
    # agreed off, the prose after an outline — and is priced for what its
    # checkpoint does not hold.
    left = shape.left(held) if held is not None else None
    _, high = shape.price(left)
    gap = shape.gap(held) if held is not None else ""
    confirmation = {
        "required": held is None or bool(gap),
        "usd": round(high.usd, 2),
        "calls": high.calls,
        "reason": gap or None,
    }
    # Under --force, the earlier story's files this run would not write over,
    # removed when it has written its own; a resume of such a run removes
    # the ones its checkpoint still lists (`StoryState.force_cleanup`).
    force_cleanup: list[str] | None = None
    if force and not resume:
        removes = _stale_outputs(bundle, plan, shape.through_part)
        force_cleanup = [_rel(bundle, p) for p in removes]
    else:
        removes = _pending_removals(bundle, held)
    # What a new run replaces before it has bought anything that could stand
    # in for it: the checkpoint of a run that stopped here. Said before the
    # money goes, and refused unattended when it holds paid chapters.
    replaced_chapters = _chapters_held(state_path) if not resume else 0
    replaces_checkpoint = not resume and state_path.is_file()

    # Every guard above has run by now — premise, collision, checkpoint,
    # config, duration, arc range, provider, models, protected names — so a
    # dry run is a real pre-flight and not just arithmetic. The premise guard
    # is the one that normally lives inside the bible pass, so it is called
    # explicitly here: an un-generatable premise should fail in a free
    # command, not a paid one.
    if dry_run:
        try:
            check_premise(premise, names)
        except MnpError as exc:
            _fail(exc)
        preflight = _DryRun(
            shape=shape,
            bundle=bundle,
            resume=resume,
            max_cost=max_cost,
            max_regenerations=max_regenerations,
            name_gate=not no_name_gate,
            checkpoint=(
                _checkpoint_facts(held, ceiling_inherited=ceiling_inherited)
                if held is not None
                else None
            ),
            left=left,
            confirmation=confirmation,
            removes=tuple(removes),
            replaced_chapters=replaced_chapters,
            premise=premise,
            kept_parts=tuple(sorted(held.parts_gated)) if held is not None else (),
            regenerations_used=held.regenerations_used if held is not None else 0,
            gate_policy=gate_failure,
        )
        _print_preflight(preflight, bundle)
        return

    # The same projection the dry run prints, shown before the money goes. A
    # resume within what its run agreed is not asked again — a prompt is the
    # last thing an unattended restart needs — and one beyond it is asked
    # exactly as a new run is. Where nobody can answer, neither is taken as
    # a yes (`_confirm_spend`): `--yes` says it is meant.
    losses: list[tuple[str, bool]] = []
    if removes:
        losses.append(
            (
                f"deletes {len(removes)} file(s) the previous story left "
                f"({_grouped(bundle, removes)}) once the new story is written "
                "(--force)",
                # A resume's were confirmed with the run that listed them.
                not resume,
            )
        )
    if replaces_checkpoint:
        losses.append(
            (
                f"starts over on the checkpoint in {state_path}"
                + (
                    f", which holds {replaced_chapters} paid chapter(s)"
                    if replaced_chapters
                    else ""
                )
                + ": replaced at this run's first checkpoint, it can no longer "
                "be resumed (--resume continues it instead)",
                bool(replaced_chapters),
            )
        )
    if not yes and (confirmation["required"] or any(refuse for _, refuse in losses)):
        # What the ceiling already counts: the checkpoint's reported spend
        # and the price it assumed for calls of unknown cost.
        assumed = assumed_usd_of(held.costs) if held is not None else 0.0
        spent = (
            float((held.costs or {}).get("total_usd", 0.0)) + assumed
            if held is not None
            else 0.0
        )
        _confirm_spend(
            high,
            reason=gap,
            unattended_needs_yes=held is not None and bool(gap),
            ceiling_note=(
                f"the ${max_cost:.2f} ceiling"
                + (" (the checkpoint's)" if ceiling_inherited else "")
                + " stops it sooner"
                + (f": ${spent:.2f} is already spent" if spent else "")
                + (
                    f" (about ${assumed:.2f} of it assumed for calls of unknown cost)"
                    if assumed
                    else ""
                )
                + ". Name a higher --max-cost to let it finish."
                if max_cost and spent + high.usd > max_cost
                else ""
            ),
            losses=losses,
        )

    costs = CostTracker(max_usd=max_cost, on_call=_spend_event, assume=assume_for(provider))
    _MODE.costs = costs

    console.print(f"[dim]premise[/]  {premise}")
    console.print(f"[dim]plan[/]     {_plan_line(plan)}")
    console.print(
        f"[dim]budget[/]   {max_regenerations} regenerations, "
        f"{max_gate_rounds} gate rounds"
        + (f", ${max_cost:.2f} ceiling" if max_cost else "")
        + (" (the checkpoint's)" if ceiling_inherited and max_cost else "")
        + chr(10)
    )
    if removes:
        console.print(
            f"[dim]removes[/]  {len(removes)} file(s) the previous story left that "
            "this run does not write, once it has written its own\n"
        )

    # NFR18: a heartbeat at least every minute from here to the run's end,
    # projected from what this invocation was priced at.
    backend = _beating(
        backend,
        costs,
        planned_s=high.seconds,
        units=unit_seconds(
            backend=provider,
            run_audit=shape.run_audit,
            run_originality=shape.run_originality,
        ),
    )
    runner = StoryRunner(
        provider=backend,
        plan=plan,
        models=models,
        costs=costs,
        retry=RetryConfig(),
        budget=RunBudget(
            max_total_regenerations=max_regenerations,
            max_gate_rounds=max_gate_rounds,
        ),
        gate_config=GateConfig(
            banned_phrases=phrases,
            protected_names=names.as_tuple(),
            allowed_names=names.allowlist,
            duration_tolerance=duration_tolerance,
            max_principal=max_principal,
        ),
        protected=names,
        arcs_range=shape.arcs,
        gate_policy=gate_failure,
        chapter_workers=chapter_workers,
        through_part=shape.through_part,
        # Always checkpointed, only read back with --resume: a run that was
        # never checkpointed cannot be resumed retroactively, and one small
        # JSON write per chapter is free against a run measured in hours.
        state_path=state_path,
        resume=resume,
        on_progress=lambda stage, detail, **at: _progress(stage, detail, costs, **at),
        force_cleanup=force_cleanup,
    )

    # Emitted before the first paid call so a supervisor can record what it
    # started even if the run dies in the bible pass.
    emit(
        "run.start",
        f"generate {plan.story_chapter_count} chapters"
        + (f" in {plan.parts} parts" if plan.parts > 1 else "")
        + f" into {bundle}",
        command="generate",
        bundle=str(bundle),
        premise=premise,
        # The whole story. `plan.chapter_count` is one part's, so a two-part
        # run announced "generate 5 chapters" and went on to write ten.
        chapters=plan.story_chapter_count,
        chapters_per_part=plan.chapter_count,
        parts=plan.parts,
        through_part=shape.through_part,
        resume=resume,
        provider=provider,
        models=models,
        effort=effort or None,
        max_cost=max_cost or None,
        # True when `max_cost` is the checkpoint's, not one named here.
        ceiling_inherited=ceiling_inherited,
        # What this invocation was priced at: all of it for a new run, only
        # what the checkpoint does not hold for a resume.
        estimate_usd=round(high.usd, 2),
        # Files `--force` removes once this run has written its story: the
        # previous story's, which this one does not write over. `run.finish`
        # says which went (`removed`).
        removes=[_rel(bundle, p) for p in removes],
    )
    _start_heartbeat()

    removed: list[Path] = []
    try:
        result = runner.run(
            premise,
            run_audit=shape.run_audit,
            run_originality=shape.run_originality,
        )
        # Now, with the new story paid for and about to be written, and not
        # before its first call: a run that failed, stopped at its ceiling
        # or was interrupted used to leave neither story in the folder.
        if result.force_cleanup is not None:
            removed = _remove_stale(bundle, [bundle / p for p in result.force_cleanup])
        scripts = write_story(
            bundle,
            result,
            plan,
            premise=premise,
            generator=f"mnp-story {__version__}",
            models=models,
            # Holds the checkpoint's spend too after a resume, so the bundle
            # records what the story cost, not what this invocation did.
            costs=costs,
            # What the verdict was reached under, for `validate` to reproduce.
            gate_settings=gate_settings_for(
                runner.gate_config, policy=gate_failure, banned_phrases_file=banned_phrases
            ),
            # Nothing in the folder is a `--force` run's own until it has
            # written its story: a part it gated is not the earlier story's.
            keep_delivered=result.force_cleanup is None,
        )
        runner.cleanup_done()
    except MnpError as exc:
        _fail(exc, bundle=str(bundle), **_spend(costs))
    _stop_heartbeat()
    if removed:
        console.print(
            f"[dim]removed[/]  {len(removed)} file(s) the previous story left that "
            "this run did not write"
        )

    # This invocation's, not the checkpoint's: a resume that finished under a
    # raised ceiling said the ceiling had stopped it.
    ceiling_skips = [s for s in result.skipped_this_run if CEILING_REASON in s]
    _report_story(result, scripts, costs, bundle, ceiling_skips=ceiling_skips)
    emit(
        "run.finish",
        f"{result.gate_verdict} — {bundle}",
        command="generate",
        bundle=str(bundle),
        verdict=result.gate_verdict,
        chapters=len(result.chapters),
        words=result.total_words,
        parts=[p.number for p in result.parts if p.is_written],
        pending_parts=[p.number for p in result.pending_parts],
        # Where `--gate-failure fail` stopped the prose (PRD 6.8): `part`,
        # `withheld` (parts in scope left unwritten) and `reason`; null when
        # it stopped nothing.
        gate_stop=result.gate_stop,
        regenerations=result.regenerations,
        warnings=len(result.warnings),
        # What kept a clean report from a bare pass (`GateReport.not_run`).
        not_checked=_gates_not_run(result),
        # Rules a gate left unjudged for a sample too small, as the console
        # says them; they never moved the verdict.
        not_judged=_gates_not_judged(result),
        # The gate rounds stop at the ceiling rather than raising, so this is
        # the only place a supervisor learns the bundle is less polished than
        # the budget would otherwise have made it.
        ceiling_reached=bool(ceiling_skips) or costs.exceeded,
        skipped_repairs=list(result.skipped_repairs),
        # Cast members moved down a tier to fit the caps (PRD 6.8 gate 10):
        # a change to what production draws, not only to a count.
        # `displaced_by` only on a member a promotion took the place of.
        cast_demotions=[
            d.model_dump(mode="json", exclude_none=True) for d in result.cast_demotions
        ],
        # Cast members moved up a tier by their share of the scenes (PRD 6.8
        # gate 10, 8.2), as `quality_report.json` records them.
        cast_promotions=[p.model_dump(mode="json") for p in result.cast_promotions],
        # Every look after the blueprint's, as the record holds them.
        looks=_story_looks(result),
        # Per part, each character whose looks outnumber what a bundle
        # carries (PRD 8.3): the looks carried and dropped, and the scenes
        # drawn behind the story — as each part's quality_report.json `looks`.
        looks_carried=_looks_carried(result),
        # Compaction passes this invocation made (PRD 6.6); each also came
        # as a `progress` event with stage `compaction`.
        compactions=result.compactions,
        # The reconciliation audit of parallel arcs (PRD 6.9), as
        # quality_report.json records it; null for a sequential run.
        reconciliation=result.reconciliation,
        # What `--force` removed before the new story was written.
        removed=[_rel(bundle, p) for p in removed],
        **_spend(costs),
        # The exit code this invocation is about to use, so a supervisor
        # never has to map a verdict back onto one.
        exit_code=StoryStructureError.exit_code if result.gate_verdict == "fail" else 0,
    )

    # The bundle is written either way: it cost real money and is worth
    # inspecting or hand-editing. But a structural failure must not exit 0,
    # or a script or CI job will happily feed an unshippable story into
    # production. `bundle.json` also records the verdict, so mnp-produce can
    # refuse it independently of this exit code.
    if result.gate_verdict == "fail":
        message = _failure_message(result, bundle, gate_failure)
        _say_error(
            f"[bold red]StoryStructureError[/]: {message}",
            f"StoryStructureError: {message}",
            error="StoryStructureError",
            exit_code=StoryStructureError.exit_code,
            bundle=str(bundle),
        )
        raise typer.Exit(StoryStructureError.exit_code)


def _failure_message(result, bundle: Path, gate_failure: str) -> str:
    """Why a written story exits 11, naming the gates that failed it.

    Under `--gate-failure fail` a soft gate fails the verdict too, with no
    structural failure to name: the message read "structural gates failed
    (unknown)" and sent the operator looking for nothing. `validate
    --strict` already said which; this says the same.
    """
    broken = [
        (p, g.name)
        for p in result.parts
        for g in (p.gates.structural_failures if p.gates else [])
    ]
    # A kept part is reported as its bundle.json records it, with no gates
    # re-run here to name.
    broken += [
        (p, "as its bundle.json records")
        for p in result.parts
        if p.is_written and p.gates is None and p.gate_verdict == "fail"
    ]
    kind = "structural gates"
    if not broken:
        broken = [
            (p, g.name)
            for p in result.parts
            if p.is_written and p.gate_verdict == "fail"
            for g in (p.gates.soft_failures if p.gates else [])
        ]
        kind = f"gates (soft, failing under --gate-failure {gate_failure})"
    if result.is_multipart:
        where = "; ".join(f"part {p.number}: {name}" for p, name in broken)
        target = f"{bundle / 'part_NN'}"
    else:
        where = "; ".join(name for _, name in broken)
        target = str(bundle)
    stop = result.gate_stop
    return (
        f"{kind} failed" + (f" ({where})" if where else "") + ". The bundle was "
        "written for inspection, but it is not shippable. "
        + (f"{stop['reason']}. " if stop else "")
        + f"Fix the script and re-run `mnp-story validate {target}`."
    )


def _confirm_spend(
    run: RunEstimate,
    *,
    reason: str = "",
    unattended_needs_yes: bool = False,
    ceiling_note: str = "",
    losses: list[tuple[str, bool]] = (),
) -> None:
    """Show the bill and wait for a yes. Every paid command asks here:
    `generate`, `outline`, `audit` and `regen-chapter`; `--yes` skips it.

    `run` is the high end of what this invocation buys — the upper arc
    count, so the figure shown is the one least likely to be exceeded, and
    named in the JSON estimate (`confirmation_uses`) so a form quotes the
    same one. For a resume it is only what the checkpoint does not hold,
    and `reason` says why a resume is being asked at all. `ceiling_note`
    says when the ceiling will stop the run before it has spent that — a
    resume that names no ceiling runs under its run's, which was agreed
    for less.

    **With nobody at a terminal, the answer is no.** A pipe, a cron job or a
    CI runner has no one at the keyboard, and a prompt that blocks forever
    on a detached process is worse than no prompt — so on a non-interactive
    stdin nothing is spent without `--yes`, and the refusal (exit 2) names
    it. A new run there used to proceed as if `--yes` had been given: a
    script that meant to price a run, or a wrapper that forgot a flag,
    bought one unasked. Only a resume within what its run agreed to is not
    asked at all (its caller does not come here). `unattended_needs_yes`
    marks a resume that buys more than its run agreed to, so the refusal
    can say that is why: a restart script is exactly what buys the rest of
    a part-at-a-time story unasked.

    `losses` are what the run destroys besides the money, each with whether
    it cannot be undone: `--force` deleting the previous story's files, a
    checkpoint of paid chapters replaced, a hand edit a regenerated chapter
    replaces. They are said before the yes is asked for — the prompt used
    to mention only the price — and the refusal names them.

    **Under `--json` the bill and the question go to stderr.** stdout is the
    payload and nothing else, and `--json` silences the console — so the
    price went unshown while `Continue? [y/N]: ` was written to stdout ahead
    of the JSON. With `--log-json` too, both streams are promised to a
    program: nothing is printed, and with nowhere to ask it is refused.
    """
    both = _MODE.as_json and _MODE.log_json
    # Where a person reads the bill: stdout, unless stdout is the payload.
    say = err if _MODE.as_json else console

    def tell(markup: str = "") -> None:
        if not both:
            say.print(markup)

    if reason:
        tell(f"[yellow]confirm[/]  this resume is not covered: {reason}.")
    for loss, _ in losses:
        tell(f"[yellow]replaces[/] this run {loss}.")
    tell(
        f"[bold]About to spend roughly {_usd(run.usd)}[/] over {run.calls} calls, "
        f"taking about {run.wall_clock}."
    )
    if ceiling_note:
        tell(f"[yellow]ceiling[/]  {ceiling_note}")
    if both and _interactive():
        _refuse(
            f"this run spends about {_usd(run.usd)} over {run.calls} calls"
            + "".join(f"; it {loss}" for loss, _ in losses)
            + ", and --json with --log-json leaves no stream to ask on. Pass --yes "
            "to confirm it, or drop --log-json to be asked on stderr."
        )
    if not _interactive():
        if unattended_needs_yes:
            _refuse(
                f"this resume buys more than its run was confirmed for — {reason} "
                f"— about {_usd(run.usd)} more, and there is nobody here to confirm "
                "it. Pass --yes to confirm it, or run it at a terminal to be asked."
            )
        final = [loss for loss, refuse in losses if refuse]
        if final:
            _refuse(
                f"this run {'; and '.join(final)}, and there is nobody here to "
                "confirm it. Pass --yes to confirm it, or run it at a terminal "
                "to be asked."
            )
        _refuse(
            f"this run spends about {_usd(run.usd)} over {run.calls} calls, and there "
            "is nobody here to confirm it. Pass --yes to confirm it, or run it at a "
            "terminal to be asked; --dry-run prices it for nothing."
        )
    if not typer.confirm("Continue?", default=False, err=_MODE.as_json):
        tell("[dim]nothing spent[/]")
        raise typer.Exit(0)
    tell()


def _interactive() -> bool:
    """Whether somebody is at a terminal to answer `Continue?`."""
    return sys.stdin.isatty()


def _usd(amount: float) -> str:
    """A price for a person: whole dollars from $10, cents below, so an
    outline's $0.58 is not "roughly $1" and one chapter's audit not "$0"."""
    return f"${amount:.0f}" if amount >= 10 else f"${amount:.2f}"


#: What a dry run can have checked by the time it reports, in the order
#: `generate` checks them. Reaching the report means every one that ran
#: passed; a failure exits non-zero with its own error instead. Two run only
#: sometimes (`_DryRun.checks`).
PREFLIGHT_CHECKS = (
    "premise",
    # A name every system can create (`_folder_problem`), not a file, and
    # not inside another story (`_check_folder`).
    "output directory",
    # Typed and range-checked, and the flags typed here held to the same.
    "config",
    "gate policy",
    "duration",
    "arc range",
    "provider",
    "effort",
    "models",
    "protected names",
    "provider resolved",
    # Read, and held to this run's identity, the models of the passes it
    # holds and the write mode — `open_checkpoint`, as the run itself does.
    "checkpoint",
    # Everything the plan can come to fits the bundle contract and the arc
    # outline (`check_plan`): with the duration for a new run, against the
    # checkpoint's outline for a resume.
    "bundle contract",
    "premise guard",
)


def _checkpoint_facts(state: StoryState, *, ceiling_inherited: bool = False) -> dict:
    """What a resume starts from: what its checkpoint holds, the spend it
    carries — which `--max-cost` counts (`StoryState.restore_costs`) — and
    what its run was confirmed for.

    For the pre-flight, so a ceiling a resume would meet before its first
    call — the usual case after a run stopped at it — is visible before
    anything starts. `state` has passed `open_checkpoint` by now; one that
    would not has already failed the pre-flight in the run's own words.
    """
    costs = state.costs or {}
    return {
        "chapters_written": len(state.chapters),
        "spent_usd": round(float(costs.get("total_usd", 0.0)), 4),
        # The price assumed for its calls of unknown cost, which the ceiling
        # counts beside `spent_usd` (for a checkpoint from before it, those
        # calls at the measured average: `assumed_usd_of`).
        "assumed_usd": round(assumed_usd_of(costs), 4),
        "calls": int(costs.get("calls", 0)),
        # The passes it holds, which a resume does not buy again.
        "blueprint": state.bible is not None,
        "outline": state.outline is not None,
        "chapter_plans": len(state.plans),
        # What its run was confirmed for (`StoryState.agreed`); None for a
        # checkpoint an earlier build wrote, which a resume confirms anew.
        "agreed": state.agreed.as_json() if state.agreed is not None else None,
        # Whether this resume runs under the agreed ceiling because it named
        # none of its own.
        "ceiling_inherited": ceiling_inherited,
    }


def _rel(root: Path, path: Path) -> str:
    try:
        return Path(path).relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _grouped(root: Path, paths) -> str:
    """Files for a person: loose ones by name, a folder's as `part_03/ (18 files)`.

    The JSON lists every file; a line naming thirty would say less.
    """
    loose: list[str] = []
    folders: dict[str, int] = {}
    for path in paths:
        rel = _rel(root, path)
        head, sep, _ = rel.partition("/")
        if sep:
            folders[head] = folders.get(head, 0) + 1
        else:
            loose.append(rel)
    return ", ".join(
        [*loose, *(f"{name}/ ({n} file{'s' * (n != 1)})" for name, n in folders.items())]
    )


#: Every part folder `write_story` names.
_PART_DIR = re.compile(r"part_\d{2,}")


def _stale_outputs(bundle: Path, plan: DurationPlan, through_part: int | None) -> list[Path]:
    """Files an earlier story left in `bundle` that this run will not write over.

    For `--force`. It used to lift only the collision guard: re-rolled as two
    parts, a three-part story kept its `part_03/`, validated, with the new
    story's `story_id`; a single bundle turned multi-part kept its root
    `script.json`, which `validate` and `mnp-produce` then read instead of
    the new parts; and every rerun kept the old `validation_report.json` and
    per-chapter sidecars. Only files mnp-story itself writes, and only in
    places it writes them — the bundle files, `validation_report.json`, the
    `.work/` plan and audit sidecars, `story.json`, an outline's `plan.json`,
    in part folders that hold a `bundle.json` — never anything else. What
    this run writes over is `replaces`, not this.

    "mnp-story's" is decided by more than a file name. The root's files only
    when the root is a story mnp-story wrote — a readable `bundle.json`, its
    checkpoint, or a `story.json` — and its `plan.json` only beside an
    outline's files or checkpoint: `--force` into a writer's own folder
    deleted their `outline.json`, `plan.json` and `transcript.txt`. A part
    folder only when its `bundle.json` reads and names this story, and never
    through a link: a `part_01` linked to another story had that story's
    finished bundle deleted, outside `-o` (`_inside`).
    """
    multi = plan.parts > 1
    last = through_part or plan.parts

    def mine(folder: Path, *, bundle_files: bool) -> list[Path]:
        found = [folder / n for n in BUNDLE_FILES] if bundle_files else []
        found.append(folder / "validation_report.json")
        work = folder / ".work"
        found += sorted(work.glob("*.plan.json")) + sorted(work.glob("*.audit.json"))
        return [p for p in found if p.is_file() and _inside(bundle, p)]

    root_manifest = _manifest_or_none(bundle)
    index = _index_or_none(bundle)
    checkpoint = (bundle / ".work" / STATE_FILE).is_file()
    stale: list[Path] = []
    if root_manifest is not None or index is not None or checkpoint:
        stale += mine(bundle, bundle_files=multi)
        if (bundle / "plan.json").is_file() and (
            checkpoint or (bundle / "outline.json").is_file()
        ):
            stale.append(bundle / "plan.json")
        if not multi and index is not None:
            stale.append(bundle / STORY_INDEX)

    # The ids a part of the story in this folder can carry: the index's, the
    # folder's, and — for a folder an earlier build wrote with `-o .` — the
    # one its parts were given then, which the index repeats.
    story_ids = {bundle.resolve().name, *([index.story_id] if index is not None else [])}
    folders = sorted(
        p for p in bundle.glob("part_*") if _PART_DIR.fullmatch(p.name) and p.is_dir()
    )
    for folder in folders:
        if not _inside(bundle, folder):
            continue  # a link out of -o: somebody else's
        manifest = _manifest_or_none(folder)
        if manifest is None or manifest.part.story_id not in story_ids:
            continue  # not a part of this story mnp-story wrote: left alone
        written = multi and int(folder.name.split("_", 1)[1]) <= last
        stale += mine(folder, bundle_files=not written)
    return stale


def _manifest_or_none(folder: Path) -> BundleManifest | None:
    try:
        return read_manifest(folder, program="mnp-story")
    except BundleError:
        return None


def _index_or_none(folder: Path) -> StoryIndex | None:
    try:
        return StoryIndex.model_validate_json(
            (folder / STORY_INDEX).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None


def _inside(bundle: Path, path: Path) -> bool:
    """Whether `path` is inside `bundle` once every link is followed.

    Resolved rather than asked `is_symlink()`: a Windows junction is not a
    symlink to `pathlib`, and the resolved path is what `unlink` reaches.
    """
    try:
        path.resolve().relative_to(bundle.resolve())
    except (OSError, ValueError):
        return False
    return True


def _pending_removals(bundle: Path, held: StoryState | None) -> list[Path]:
    """The files a `--force` run's checkpoint still lists to remove, where
    they still exist: what its resume removes when it writes the story."""
    if held is None or not held.force_cleanup:
        return []
    return [bundle / p for p in held.force_cleanup if (bundle / p).is_file()]


def _remove_stale(bundle: Path, stale: list[Path]) -> list[Path]:
    """Delete `stale` (`_stale_outputs`), then any folder it leaves empty.

    Each path is checked again as it goes, since it may have been listed
    in a checkpoint hours ago: one that is gone is skipped, and one that no
    longer resolves inside the bundle — a folder since replaced by a link —
    is left alone and said so.
    """
    removed = []
    for path in stale:
        if not _inside(bundle, path):
            logging.getLogger(__name__).warning(
                "--force left %s alone: it is not inside %s", path, bundle
            )
            continue
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            _fail(ConfigError(f"--force could not remove {path}: {exc}"))
        removed.append(path)
    for folder in sorted({p.parent for p in removed}, key=lambda p: -len(p.parts)):
        for candidate in (folder, folder.parent):
            if candidate != bundle and candidate.is_dir() and not any(candidate.iterdir()):
                candidate.rmdir()
    return removed


@dataclass(frozen=True)
class _DryRun:
    """The pre-flight's result, rendered for a person or for a parser.

    One object behind both, so `--json` cannot carry a fact the table does
    not, or the other way round — the drift CLAUDE.md warns about.
    """

    shape: RunShape
    bundle: Path
    resume: bool
    max_cost: float
    max_regenerations: int
    name_gate: bool = True
    #: `_checkpoint_facts` for a resume; None for a new run.
    checkpoint: dict | None = None
    #: What a resume still buys (`work_left`); None for a new run, which
    #: buys all of it.
    left: WorkLeft | None = None
    #: Whether the run will need a confirmation, for how much, and why a
    #: resume does — as `generate` computes it before asking.
    confirmation: dict | None = None
    #: What `--force` deletes once the new story is written (`_stale_outputs`),
    #: or what a resume of such a run still has to (`_pending_removals`).
    removes: tuple[Path, ...] = ()
    #: The paid chapters in the checkpoint a new run replaces; 0 for none.
    replaced_chapters: int = 0
    #: The premise as this process received it: what a supervisor compares
    #: with what it sent (argument expansion once put a variable's value here).
    premise: str = ""
    #: Parts an earlier call gated, which this resume leaves exactly as they
    #: are (`StoryState.parts_gated`); empty for a new run.
    kept_parts: tuple[int, ...] = ()
    #: The rewrites the checkpoint's run has spent of its budget: what a
    #: resume's gate rounds may still spend is the rest.
    regenerations_used: int = 0
    #: `--gate-failure`: under `warn` and `fail` the run buys no repair at
    #: all (`runner.NO_REPAIR_POLICIES`), so none is offered as possible.
    gate_policy: str = "regenerate"

    @property
    def buys_repairs(self) -> bool:
        return self.gate_policy not in NO_REPAIR_POLICIES

    def pending_gates(self) -> dict | None:
        """The gate rounds a resume runs again and does not price: parts
        written in full whose rounds were cut short, or that failed under
        `--gate-failure fail` (`WorkLeft.pending_gates`). A round rewrites
        only a chapter a soft gate fails, so it may buy nothing — or up to
        the rewrites the budget has left, priced at the measured per-chapter
        figures as `up_to_usd`; none under `warn` or `fail`, which gate the
        part again for free and rewrite nothing."""
        left = self.left
        if left is None or not left.pending_gates:
            return None
        rewrites = (
            max(0, self.max_regenerations - self.regenerations_used) if self.buys_repairs else 0
        )
        shape = self.shape
        up_to = estimate_passes(
            {
                "chapter": rewrites,
                "ledger": rewrites,
                "audit": rewrites if shape.run_audit else 0,
            },
            backend=shape.provider,
            models=shape.models,
            effort=shape.effort,
        )
        return {
            "parts": list(left.pending_gates),
            "rewrites_left": rewrites,
            "up_to_usd": round(up_to.usd, 2),
        }

    @property
    def spent_usd(self) -> float:
        """Spend the checkpoint reports, on a resume, which the ceiling counts."""
        return float((self.checkpoint or {}).get("spent_usd") or 0.0)

    @property
    def assumed_usd(self) -> float:
        """The price the checkpoint assumed for calls of unknown cost, on a
        resume: the ceiling counts it beside `spent_usd`."""
        return float((self.checkpoint or {}).get("assumed_usd") or 0.0)

    @property
    def counted_usd(self) -> float:
        """Everything the ceiling already counts (`CostTracker.counted_usd`)."""
        return self.spent_usd + self.assumed_usd

    def price(self) -> tuple[RunEstimate, RunEstimate]:
        """What this invocation buys: only what is left, on a resume."""
        return self.shape.price(self.left)

    @property
    def not_checked(self) -> list[str]:
        """Guards this invocation never ran. Listed as passed, `--no-name-gate`
        read as a name gate that had been checked (CLAUDE.md: a gate that did
        not run is not a gate that passed)."""
        return [
            *([] if self.resume else ["checkpoint"]),
            *([] if self.name_gate else ["protected names"]),
        ]

    @property
    def checks(self) -> list[str]:
        return [c for c in PREFLIGHT_CHECKS if c not in self.not_checked]

    @property
    def written_parts(self) -> list[int]:
        """The parts this run writes a bundle for: through `--through-part`,
        else every part, less those an earlier call gated (`kept_parts`)."""
        if self.shape.plan.parts <= 1:
            return []
        last = self.shape.through_part or self.shape.plan.parts
        return [n for n in range(1, last + 1) if n not in self.kept_parts]

    @property
    def writes(self) -> list[str]:
        """Every folder and file this run writes, by name. It said
        `<bundle>/part_NN/`, which a review showed as it was."""
        if self.shape.plan.parts > 1:
            return [f"{self.bundle}/part_{n:02d}/" for n in self.written_parts] + [
                f"{self.bundle}/{STORY_INDEX}"
            ]
        return [f"{self.bundle}/"]

    @property
    def keeps(self) -> list[str]:
        """The part folders a resume leaves exactly as they are: gated by an
        earlier call, neither rewritten nor re-stamped (hand edits survive)."""
        if self.shape.plan.parts <= 1:
            return []
        return [f"{self.bundle}/part_{n:02d}/" for n in self.kept_parts]

    @property
    def replaces(self) -> list[str]:
        """Files already in the bundle directory that this run writes over.

        The collision guard refuses a finished bundle, not an `outline`'s:
        pointed at the folder an outline was reviewed in, `generate` writes
        its own blueprint and arc outline over the ones that were read
        there. Said, as `outline --dry-run` says it. Nothing on a resume,
        whose files are its own run's.

        An unfinished run's checkpoint is one of them: a half-finished
        directory is not a collision, so without `--resume` this run starts
        over and checkpoints over it, and the chapters it held — paid for —
        can no longer be resumed (`checkpoint_replaced`).
        """
        if self.resume:
            return []
        if self.shape.plan.parts > 1:
            last = self.shape.through_part or self.shape.plan.parts
            candidates = [self.bundle / STORY_INDEX] + [
                self.bundle / f"part_{n:02d}" / name
                for n in range(1, last + 1)
                for name in BUNDLE_FILES
            ]
        else:
            candidates = [self.bundle / name for name in BUNDLE_FILES]
        candidates.append(self._state_path)
        return [str(p) for p in candidates if p.is_file()]

    @property
    def _state_path(self) -> Path:
        return self.bundle / ".work" / STATE_FILE

    @property
    def checkpoint_replaced(self) -> bool:
        """Whether this run would start over on top of an unfinished one."""
        return str(self._state_path) in self.replaces

    def ceiling(self, high: RunEstimate) -> dict:
        return {
            "max_cost": self.max_cost or None,
            # Against the high end, as the confirmation is: a projection
            # "under" the ceiling should not be under it only at the low end.
            # On a resume, what the checkpoint has spent — reported and
            # assumed for calls of unknown cost — plus what is left, since
            # the ceiling counts all of it: one that has already spent it is
            # over whatever the estimate says, and stops before it buys
            # anything.
            "projection": (
                None
                if not self.max_cost
                else "over"
                if self.counted_usd >= self.max_cost
                else "under"
                if self.counted_usd + high.usd <= self.max_cost
                else "over"
            ),
            "compared_with": CONFIRMATION_QUOTES,
            # Already counted against it: the checkpoint's spend on a resume.
            "spent_usd": round(self.spent_usd, 4),
            # And the price it assumed for calls of unknown cost.
            "assumed_usd": round(self.assumed_usd, 4),
        }

    def as_json(self) -> dict:
        low, high = self.price()
        return {
            "schema_version": REPORT_SCHEMA,
            "dry_run": True,
            # Named, because `outline --dry-run --json` has the same shape.
            "command": "generate",
            "premise": self.premise,
            "bundle": str(self.bundle),
            "writes": self.writes,
            # Written parts a resume leaves as they are (`kept_parts`).
            "keeps": self.keeps,
            "replaces": self.replaces,
            "removes": [str(p) for p in self.removes],
            "checkpoint_replaced": self.checkpoint_replaced,
            # How many paid chapters the replaced checkpoint holds.
            "checkpoint_replaced_chapters": (
                self.replaced_chapters if self.checkpoint_replaced else 0
            ),
            "resume": self.resume,
            "checkpoint": self.checkpoint,
            "plan": _plan_json(self.shape.plan),
            "estimate": _price_json(self.shape, low, high, self.left),
            "confirmation": self.confirmation,
            "repairs": {
                # None under `warn` or `fail`, which buy no repair (PRD 6.8):
                # the budget is not offered as rewrites the run could make.
                "max_regenerations": self.max_regenerations if self.buys_repairs else 0,
                # The measured figures carry the rewrites an ordinary run
                # spends whatever the policy, so a run that buys none costs
                # less than the price by about these.
                "priced_in": low.regenerations,
                "gate_failure": self.gate_policy,
            },
            # What a resume does again beyond buying chapters: the gate rounds
            # of parts written but never recorded as gated (not in the price:
            # up to `up_to_usd`), and the reconciliation of arcs whose check a
            # later rewrite made stale (in the price, under `reconcile`).
            # Null and empty when there is none — so "nothing left to buy" is
            # never read as "no paid call".
            "pending_gates": self.pending_gates(),
            "stale_reconciliation": list(self.left.stale) if self.left is not None else [],
            "ceiling": self.ceiling(high),
            "checks": self.checks,
            "not_checked": self.not_checked,
            "exit_code": 0,
        }

    def report(self) -> None:
        """What the run would cost, what it would write, and nothing else.

        The arc count is a range the outline picks from, and it only moves
        the chapter-outline calls, so the spread is shown rather than hidden
        behind a single number that would be wrong either way.
        """
        low, high = self.price()
        table = Table(box=None, pad_edge=False, header_style="dim")
        table.add_column("pass")
        table.add_column("calls", justify="right")
        table.add_column("cost", justify="right")
        table.add_column("time", justify="right")
        for line in low.lines:
            table.add_row(
                line.pass_name,
                str(line.calls),
                f"${line.usd:.2f}",
                format_duration(line.seconds),
            )
        table.add_row("", "", "", "")
        # Only when the arc count actually moves the rounded figure. Arcs drive
        # one cheap call each, so the spread is usually pennies and printing
        # "$78 - $78" is noise dressed as precision.
        spread = "" if round(low.usd) == round(high.usd) else f" to ${high.usd:.0f}"
        table.add_row(
            "[bold]total[/]",
            f"[bold]{low.calls}[/]",
            f"[bold]${low.usd:.0f}{spread}[/]",
            f"[bold]{low.wall_clock}[/]",
        )
        console.print(table)
        console.print()

        console.print(f"[dim]premise[/]  {_shown_premise(self.premise)}", soft_wrap=True)
        console.print(f"[dim]plan[/]     {_plan_line(self.shape.plan)}")
        for line in _price_facts(self.shape, low, high):
            console.print(line)
        console.print(f"[dim]writes[/]   {'  and  '.join(self.writes)}")
        if self.keeps:
            console.print(
                f"[dim]keeps[/]    {'  and  '.join(self.keeps)} — gated by an earlier "
                "run, and left exactly as they are: not rewritten, not re-stamped"
            )
        if self.replaces:
            names = ", ".join(
                Path(p).relative_to(self.bundle).as_posix() for p in self.replaces
            )
            console.print(
                f"[yellow]replaces[/] {names} — already there, and overwritten by this run"
            )
        if self.removes:
            console.print(
                f"[yellow]removes[/]  {_grouped(self.bundle, self.removes)} — the "
                "previous story's, which this run does not write over; --force "
                "deletes them once the new story is written"
            )
        if self.checkpoint_replaced:
            console.print(
                "[yellow]restart[/]  .work/ holds an unfinished run's checkpoint"
                + (
                    f" with {self.replaced_chapters} paid chapter(s)"
                    if self.replaced_chapters
                    else ""
                )
                + ": this run starts over and replaces it. --resume continues it instead."
            )
        if self.resume:
            held = self.checkpoint or {}
            holds = [
                label
                for label, on in (
                    ("the blueprint", held.get("blueprint")),
                    ("the arc outline", held.get("outline")),
                    (f"{held.get('chapter_plans')} chapter plan(s)", held.get("chapter_plans")),
                )
                if on
            ]
            console.print(
                "[dim]resume[/]   continues the checkpoint in .work/"
                + (
                    f": {held['chapters_written']} chapter(s) written, "
                    f"${held['spent_usd']:.2f} spent"
                    + (
                        f" plus about ${self.assumed_usd:.2f} assumed for calls of unknown cost"
                        if self.assumed_usd
                        else ""
                    )
                    + ", which the ceiling counts"
                    if held
                    else ""
                )
                + (f"; it holds {', '.join(holds)}" if holds else "")
                + ". The figures above are only what it has left to buy."
            )
        confirmation = self.confirmation or {}
        if self.resume and confirmation.get("required"):
            console.print(
                f"[yellow]confirm[/]  this resume is not covered by its run's "
                f"confirmation — {confirmation.get('reason')} — so it asks for "
                f"${confirmation.get('usd', 0):.0f} first (--yes to confirm it "
                "unattended)"
            )
        elif self.resume:
            console.print("[dim]confirm[/]  none: within what its run was confirmed for")
        else:
            console.print(
                f"[dim]confirm[/]  asks for {_usd(float(confirmation.get('usd') or 0))} "
                "first (--yes to confirm it unattended)"
            )
        # Both numbers, because they can differ: the figures carry the rewrites
        # a measured run spent, and the budget is what this run may spend.
        if self.buys_repairs:
            console.print(
                f"[dim]repairs[/]  up to {self.max_regenerations} chapter regenerations; "
                f"the figures price in about {low.regenerations}"
            )
        else:
            console.print(
                f"[dim]repairs[/]  none: --gate-failure {self.gate_policy} buys no "
                f"rewrite; the figures price in about {low.regenerations}, so the run "
                "should cost less"
                + (
                    ", and the first part to fail its gates stops it"
                    if self.gate_policy == "fail" and self.shape.plan.parts > 1
                    else ""
                )
            )
        pending = self.pending_gates()
        if pending and not self.buys_repairs:
            console.print(
                f"[yellow]gates[/]    part(s) {', '.join(map(str, pending['parts']))} "
                "written but never recorded as gated: gated again, free — "
                f"--gate-failure {self.gate_policy} rewrites nothing"
            )
        elif pending:
            console.print(
                f"[yellow]gates[/]    part(s) {', '.join(map(str, pending['parts']))} "
                "written but never recorded as gated: their gate rounds run again, "
                f"rewriting up to {pending['rewrites_left']} chapter(s) — up to "
                f"{_usd(pending['up_to_usd'])}, not in the figures above"
            )
        if self.left is not None and self.left.stale:
            console.print(
                f"[yellow]reconcile[/] {', '.join(self.left.stale)} checked again: a later "
                "rewrite changed the record they were checked on (priced above)"
            )
        ceiling = self.ceiling(high)
        whose = (
            " (the checkpoint's; name --max-cost to change it)"
            if (self.checkpoint or {}).get("ceiling_inherited")
            else ""
        )
        if ceiling["max_cost"] and self.counted_usd >= self.max_cost:
            assumed = (
                f" (about ${self.assumed_usd:.2f} of it assumed for calls of unknown cost)"
                if self.assumed_usd
                else ""
            )
            console.print(
                f"[dim]ceiling[/]  ${self.max_cost:.2f}{whose} — [red]already spent[/]: "
                f"the checkpoint carries ${self.counted_usd:.2f}{assumed}, so this "
                "resume would stop before its first chapter. Raise --max-cost."
            )
        elif ceiling["max_cost"]:
            verdict = "under" if ceiling["projection"] == "under" else "[red]OVER[/]"
            console.print(
                f"[dim]ceiling[/]  ${self.max_cost:.2f}{whose} — projection is "
                f"{verdict}. Checked before every planning pass and every chapter "
                "and after each chapter; the gate rounds stop at it, and --resume "
                "continues after a raise."
            )
        console.print(f"[dim]checks[/]   {', '.join(self.checks)}: passed")
        if self.not_checked:
            console.print(f"[dim]not run[/]  {', '.join(self.not_checked)}")

        console.print()
        console.print("[bold yellow]DRY RUN[/]  nothing was generated and nothing spent")


#: What `outline --dry-run` can have checked by the time it reports, in the
#: order `outline` checks them. As for `generate`, reaching the report means
#: every one that ran passed.
OUTLINE_PREFLIGHT_CHECKS = (
    "premise",
    # A name every system can create (`_folder_problem`), not a file, and
    # not inside another story (`_check_folder`).
    "output directory",
    # Typed and range-checked, and the flags typed here held to the same.
    "config",
    "arc range",
    "duration",
    # Everything the plan can come to fits the bundle contract and the arc
    # outline (`check_plan`), as `generate` will require.
    "bundle contract",
    "models",
    "protected names",
    "provider",
    "effort",
    "provider resolved",
    # No checkpoint in -o holding chapters, which replacing would strand.
    "checkpoint",
    "premise guard",
)

#: What `outline` writes into its bundle directory (`_write_bundle`). It also
#: writes the checkpoint `generate --resume` continues, `.work/story_state.json`.
OUTLINE_FILES = ("story_bible.json", "outline.json", "originality_report.json", "plan.json")


@dataclass(frozen=True)
class _OutlineDryRun:
    """`outline --dry-run`, rendered for a person or for a parser.

    Shaped like `generate --dry-run --json` — the same `plan`, an `estimate`
    of the same form, `writes`, `ceiling`, `confirmation`, `checks` and
    `not_checked` — so a consumer reads one pre-flight whichever command it
    is about to start. What differs is said, not left out: `repairs` is
    null, because an outline writes no prose to repair; `replaces` lists the
    files already in the directory that the run would overwrite, because
    `outline` has no collision guard to refuse them — a checkpoint among
    them, which it starts over on (`checkpoint_replaced`); and `removes` is
    always empty. `confirmation.required` is true: `outline` asks, as every
    paid command does, and with no terminal needs `--yes`.
    """

    plan: DurationPlan
    #: Already clamped, as the run clamps them.
    arcs: tuple[int, int]
    provider: str
    models: dict[str, str]
    effort: str
    run_originality: bool
    bundle: Path
    max_cost: float
    name_gate: bool = True
    #: The premise as this process received it (`generate`'s dry run too).
    premise: str = ""

    def price(self) -> RunEstimate:
        """One figure: the outline is one call whatever the arc count."""
        return estimate_outline(
            self.provider,
            run_originality=self.run_originality,
            models=self.models,
            effort=self.effort,
        )

    @property
    def model(self) -> str | None:
        names = set(self.models.values())
        return names.pop() if len(names) == 1 else None

    @property
    def not_checked(self) -> list[str]:
        return [] if self.name_gate else ["protected names"]

    @property
    def checks(self) -> list[str]:
        return [c for c in OUTLINE_PREFLIGHT_CHECKS if c not in self.not_checked]

    @property
    def _state_path(self) -> Path:
        return self.bundle / ".work" / STATE_FILE

    @property
    def writes(self) -> list[str]:
        return [str(self.bundle / name) for name in OUTLINE_FILES] + [str(self._state_path)]

    @property
    def replaces(self) -> list[str]:
        candidates = [self.bundle / n for n in OUTLINE_FILES] + [self._state_path]
        return [str(p) for p in candidates if p.is_file()]

    @property
    def checkpoint_replaced(self) -> bool:
        """Whether this outline starts over on top of a run's checkpoint."""
        return self._state_path.is_file()

    def ceiling(self, run: RunEstimate) -> dict:
        return {
            "max_cost": self.max_cost or None,
            "projection": (
                None if not self.max_cost else "under" if run.usd <= self.max_cost else "over"
            ),
            "compared_with": CONFIRMATION_QUOTES,
            # An outline always starts afresh, so it carries no spend.
            "spent_usd": 0.0,
            "assumed_usd": 0.0,
        }

    def as_json(self) -> dict:
        run = self.price()
        return {
            "schema_version": REPORT_SCHEMA,
            "dry_run": True,
            "command": "outline",
            "premise": self.premise,
            "bundle": str(self.bundle),
            "writes": self.writes,
            # `generate`'s shape: an outline starts afresh, so it keeps no part.
            "keeps": [],
            "replaces": self.replaces,
            "removes": [],
            "checkpoint_replaced": self.checkpoint_replaced,
            # Always 0: an outline refuses a checkpoint that holds chapters.
            "checkpoint_replaced_chapters": 0,
            "resume": False,
            "checkpoint": None,
            "plan": _plan_json(self.plan),
            "estimate": {
                "backend": self.provider,
                "model": self.model,
                "models": dict(self.models),
                "effort": self.effort or None,
                "measured": run.measured,
                "scope": {
                    "through_part": None,
                    "chapters_priced": 0,
                    "audit": False,
                    "originality_audit": self.run_originality,
                    "remaining_only": False,
                },
                # Both ends, as `generate` reports them, so a consumer reads
                # one shape; the arc count does not move an outline's price.
                "low": _run_json(run, self.arcs[0]),
                "high": _run_json(run, self.arcs[1]),
                "confirmation_uses": CONFIRMATION_QUOTES,
            },
            # `outline` asks, like every paid command (`_confirm_spend`), and
            # with no terminal needs `--yes`: the figure a supervisor quotes.
            "confirmation": {
                "required": True,
                "usd": round(run.usd, 2),
                "calls": run.calls,
                "reason": None,
            },
            "repairs": None,
            # `generate`'s shape: an outline gates nothing and reconciles nothing.
            "pending_gates": None,
            "stale_reconciliation": [],
            "ceiling": self.ceiling(run),
            "checks": self.checks,
            "not_checked": self.not_checked,
            "exit_code": 0,
        }

    def report(self) -> None:
        run = self.price()
        table = Table(box=None, pad_edge=False, header_style="dim")
        table.add_column("pass")
        table.add_column("calls", justify="right")
        table.add_column("cost", justify="right")
        table.add_column("time", justify="right")
        for line in run.lines:
            table.add_row(
                line.pass_name,
                str(line.calls),
                f"${line.usd:.2f}",
                format_duration(line.seconds),
            )
        table.add_row("", "", "", "")
        table.add_row(
            "[bold]total[/]",
            f"[bold]{run.calls}[/]",
            f"[bold]${run.usd:.2f}[/]",
            f"[bold]{run.wall_clock}[/]",
        )
        console.print(table)
        console.print()

        console.print(f"[dim]premise[/]  {_shown_premise(self.premise)}", soft_wrap=True)
        console.print(f"[dim]plan[/]     {_plan_line(self.plan)}")
        model = self.model or ", ".join(f"{k} {v}" for k, v in self.models.items())
        console.print(
            f"[dim]backend[/]  {self.provider} · {model}"
            + (f" · effort {self.effort}" if self.effort else "")
        )
        console.print(
            f"[dim]arcs[/]     {self.arcs[0]}-{self.arcs[1]}; the outline picks how "
            "many, and the price does not move with it"
        )
        if not self.run_originality:
            console.print("[dim]skips[/]    originality audit")
        console.print(_measured_note(self.provider, run.measured, repairs=False))
        console.print(
            f"[dim]writes[/]   {self.bundle}: {', '.join(OUTLINE_FILES)}, and the "
            ".work/ checkpoint `generate --resume` continues from them"
        )
        if self.replaces:
            console.print(
                f"[yellow]replaces[/] "
                f"{', '.join(_rel(self.bundle, Path(p)) for p in self.replaces)} "
                "— already there, and overwritten by this run"
            )
        if self.checkpoint_replaced:
            console.print(
                "[yellow]restart[/]  .work/ holds a run's checkpoint: this outline "
                "starts over and replaces it"
            )
        ceiling = self.ceiling(run)
        if ceiling["max_cost"]:
            verdict = "under" if ceiling["projection"] == "under" else "[red]OVER[/]"
            console.print(
                f"[dim]ceiling[/]  ${self.max_cost:.2f} — projection is {verdict}. "
                "Checked after the blueprint; a blueprint the ceiling stops after "
                "is kept."
            )
        console.print(
            f"[dim]confirm[/]  asks for {_usd(run.usd)} first (--yes to confirm it unattended)"
        )
        console.print(f"[dim]checks[/]   {', '.join(self.checks)}: passed")
        if self.not_checked:
            console.print(f"[dim]not run[/]  {', '.join(self.not_checked)}")

        console.print()
        console.print("[bold yellow]DRY RUN[/]  nothing was generated and nothing spent")


def _story_looks(result) -> list[dict]:
    """Every look after the blueprint's in the story's record, in cast order.

    Every change the record holds (v2 onwards), whether or not a bundle
    carries it — a bundle carries at most four per character, and
    `_looks_carried` says which — for both of generate's renderings.
    """
    appearances = result.ledger.appearances if result.ledger is not None else {}
    if not appearances:
        return []
    return [
        {
            "character_id": character.character_id,
            "name": character.name,
            "variant_id": look.variant_id,
            "from_chapter": look.from_chapter,
            "scene_id": look.scene_id,
            "appearance_delta": look.appearance_delta,
        }
        for character in result.bible.characters
        for look in appearances.get(character.name, [])
    ]


def _looks_carried(result) -> list[dict]:
    """Per written part, each character whose looks the part had to choose
    among (PRD 8.3): `appearance.looks_report`, as that part's
    quality_report.json records it, with the part's number. Built as
    `write_bundle` builds each part — its chapters and its own record."""
    out: list[dict] = []
    appearances = result.ledger.appearances if result.ledger is not None else {}
    # With v1, no character past the bound anywhere in the story: every
    # part carries all its looks, and there is nothing to say.
    if not any(len(looks) + 1 > appearance.MAX_VARIANTS for looks in appearances.values()):
        return out
    if not result.is_multipart:
        return [
            {"part": 1, **entry}
            for entry in looks_report(result.chapters, result.bible, result.ledger)
        ]
    for part in result.parts:
        if not part.is_written:
            continue
        record = part.ledger or result.ledger
        out += [
            {"part": part.number, **entry}
            for entry in looks_report(part.chapters, result.bible, record)
        ]
    return out


def _looks_lines(carried: list[dict], *, multipart: bool) -> list[str]:
    """One line per character a part draws behind the story or carries only
    some looks of, for a person: the same facts as `run.finish.looks_carried`."""
    lines: list[str] = []
    for entry in carried:
        if entry.get("rule") not in ("span", "selected"):
            continue
        where = f"part {entry['part']}" if multipart else "the bundle"
        behind = entry.get("behind") or 0
        most = entry.get("most_behind") or 0
        drawn = (
            f"{behind} of {entry.get('scenes', 0)} scenes drawn up to {most} "
            f"change{'' if most == 1 else 's'} behind"
            if behind
            else "no scene drawn behind"
        )
        lines.append(
            f"  [yellow]looks[/]      {entry['character_id']}: {entry['recorded']} looks "
            f"recorded, {where} carries {' '.join(entry['carried'])}; {drawn}"
        )
    return lines


def _reconciliation_lines(report: dict | None) -> list[str]:
    """The reconciliation audit's outcome for a person (PRD 6.9): the same
    facts `run.finish.reconciliation` and quality_report.json carry. Nothing
    for a sequential run, which has nothing to reconcile."""
    if report is None:
        return []
    arcs, skipped = report.get("arcs") or [], report.get("not_reconciled") or []
    if not arcs and not skipped:
        return ["  reconcile  one arc written: nothing to reconcile"]
    lines = [
        f"  reconcile  {len(arcs)} arc(s) checked against the arcs before them: "
        f"{len(report.get('rewritten') or [])} chapter(s) rewritten, "
        f"{len(report.get('unresolved') or [])} contradiction(s) unresolved"
    ]
    for item in skipped:
        lines.append(
            f"  [yellow]reconcile[/]  {item.get('arc_id')} not checked: {item.get('reason')}"
        )
    return lines


def _gates_not_run(result) -> list[str]:
    """Every gate the written parts' reports could not run, once each.

    `GateReport.not_run` — today the name gate with no protected-names list —
    is what degrades a clean report to `pass_with_warnings`, so both of
    generate's renderings say it, as `validate`'s `not_checked` does.
    """
    reasons: dict[str, None] = {}
    for part in result.parts:
        if part.is_written and part.gates:
            reasons.update(dict.fromkeys(part.gates.not_run))
    return list(reasons)


def _gates_not_judged(result) -> list[str]:
    """Each rule the written parts' gates left unjudged, per part where there
    are parts (`GateReport.not_judged`: a sample too small for a statistical
    rule). Unlike `_gates_not_run` it never moved the verdict."""
    lines: list[str] = []
    for part in result.parts:
        if part.is_written and part.gates:
            where = f"part {part.number} " if result.is_multipart else ""
            lines += [f"{where}{line}" for line in part.gates.not_judged]
    return lines


def _print_not_judged(gates, *, indent: str = "    ", where: str = "") -> None:
    """Each rule a gate left unjudged, and why, for a person.

    Dim rather than yellow, since it never moves the verdict; said at all
    because a gate that did not run is not a gate that passed, and a short
    part passes its sample-floored rules only by not being judged on them.
    """
    from rich.markup import escape

    for line in gates.not_judged if gates else []:
        console.print(f"{indent}[dim]not judged[/] {escape(where + line)}")


def _report_story(
    result, scripts, costs, bundle: Path, *, ceiling_skips: list[str] = ()
) -> None:
    verdict = result.gate_verdict
    colour = {"pass": "green", "pass_with_warnings": "yellow"}.get(verdict, "red")

    console.print()
    console.print(f"[bold]{result.bible.title}[/]")
    console.print(
        f"  {len(result.outline.arcs)} arcs · {len(result.chapters)} chapters · "
        f"{result.total_words:,} words"
        + (f" · {len(result.parts)} parts" if result.is_multipart else "")
    )
    console.print(f"  gates      [{colour}]{verdict}[/]")

    for part, script in zip([p for p in result.parts if p.is_written], scripts, strict=True):
        if result.is_multipart:
            part_colour = {"pass": "green", "pass_with_warnings": "yellow"}.get(
                part.gate_verdict, "red"
            )
            console.print(
                f"  [bold]part {part.number}[/] {len(script.chapters)} ch · "
                f"{part.total_words:,} words · "
                f"{format_duration(script.plan.estimated_final_s)} · "
                f"[{part_colour}]{part.gate_verdict}[/]"
            )
        for gate in part.gates.results if part.gates else []:
            if not gate.passed:
                mark = "red" if gate.severity.value == "structural" else "yellow"
                where = f"part {part.number} " if result.is_multipart else ""
                console.print(f"    [{mark}]{where}{gate.name}[/]: {gate.findings[0]}")
        where = f"part {part.number} " if result.is_multipart else ""
        _print_not_judged(part.gates, indent="    ", where=where)
    # Why a story with no failed gate is not a bare pass: the verdict alone
    # would read as a blemish nobody can find.
    for reason in _gates_not_run(result):
        console.print(f"  [yellow]not checked[/] {reason}")

    console.print(
        f"  continuity {result.contradictions_fixed} chapter(s) flagged, "
        f"{result.regenerations} regeneration(s)"
    )
    # A new look is a new set of reference art, so it is worth a line of its
    # own; `show --what cast` and script.json carry the descriptions.
    looks = _story_looks(result)
    if looks:
        console.print(
            f"  looks      {len(looks)} change(s) of appearance: "
            + ", ".join(
                f"{look['name']} {look['variant_id']} from {look['from_chapter']}"
                for look in looks[:6]
            )
            + (f" and {len(looks) - 6} more" if len(looks) > 6 else "")
        )
    # A bundle carries at most four looks per character; one who changed
    # more often is drawn behind the story where a look was not carried.
    for line in _looks_lines(_looks_carried(result), multipart=result.is_multipart):
        console.print(line)
    # What the chapters were written against once the record outgrew its
    # prompt (PRD 6.6); each compaction also had a progress line of its own.
    if result.compactions:
        console.print(
            f"  record     compacted {result.compactions} time(s) this run to fit its "
            f"prompt budget ({result.compactions_total} in all); continuity.json keeps "
            "every fact as written"
        )
    # Said for every parallel run, so a report never reads as reconciled when
    # it was not (PRD 6.9).
    for line in _reconciliation_lines(result.reconciliation):
        console.print(line)
    # Its own line, like the ceiling's: a demotion changes what production
    # draws, and eight warnings can push it off the screen.
    names = {c.character_id: c.name for c in getattr(result.bible, "characters", [])}
    capped = [d for d in result.cast_demotions if d.displaced_by is None]
    if capped:
        console.print(
            f"  [yellow]cast[/]       {len(capped)} demoted to fit the "
            "tier caps: "
            + ", ".join(
                f"{d.name} ({d.from_tier} -> {d.to_tier}, {d.scenes} scenes)" for d in capped
            )
        )
    # A promotion too: a principal is drawn from a full reference-sheet set.
    if result.cast_promotions:
        console.print(
            f"  [yellow]cast[/]       {len(result.cast_promotions)} promoted by their "
            "share of the scenes: "
            + ", ".join(
                f"{p.name} ({p.from_tier} -> {p.to_tier}, {p.scenes} of "
                f"{p.of_scenes} scenes"
                + (
                    f", in place of {', '.join(names.get(x, x) for x in p.displaced)}"
                    if p.displaced
                    else ""
                )
                + ")"
                for p in result.cast_promotions
            )
        )
    # Its own line rather than one warning among many: the eight shown can
    # push it off the screen, and it is the one that explains a bundle less
    # polished than its budget would otherwise have made it.
    if ceiling_skips:
        console.print(
            f"  [yellow]ceiling[/]    the --max-cost ceiling stopped the gate rounds; "
            f"{len(ceiling_skips)} rewrite(s) skipped"
        )
    for warning in result.warnings[:8]:
        console.print(f"  [yellow]warn[/] {warning}")
    if len(result.warnings) > 8:
        console.print(f"  [dim]...and {len(result.warnings) - 8} more warnings[/]")

    # Its own line: the parts below are unwritten because the policy stopped
    # the run, not because nobody has asked for them yet (PRD 6.8).
    stop = result.gate_stop
    if stop:
        console.print(f"  [red]stopped[/]    {stop['reason']}")

    console.print()
    console.print(f"[bold green]OK[/]  {bundle}   {_spend_line(costs)}")
    pending = result.pending_parts
    if stop:
        console.print(
            f"[dim]part {stop['part']} failed its gates under --gate-failure fail, which "
            "bought no repair of it. Fix it — by hand and `mnp-story validate`, or with "
            f"`mnp-story regen-chapter` — or let a resume repair it:\n"
            f"  mnp-story generate ... -o {bundle} --resume --gate-failure regenerate\n"
            "which gates it again under that policy before writing the parts after it[/]"
        )
    elif pending:
        nxt = pending[0]
        console.print(
            f"[dim]parts {', '.join(str(p.number) for p in pending)} are planned "
            f"but not yet written in full. Read the finished ones, then:\n"
            f"  mnp-story generate ... -o {bundle} --resume "
            f"--through-part {nxt.number}\n"
            "which shows the price of what it adds and asks before buying it[/]"
        )
    elif result.is_multipart:
        console.print(
            f"[dim]read part_NN/transcript.txt, then one run per part:\n"
            f"  mnp-produce run --story {bundle / 'part_01'}[/]"
        )
    else:
        console.print(f"[dim]read transcript.txt, then: mnp-produce run --story {bundle}[/]")


@app.command()
def validate(
    bundle: Annotated[Path, typer.Argument(help="Bundle directory.")],
    protected_names: Annotated[Path | None, typer.Option(help=_NAMES_HELP)] = None,
    banned_phrases: Annotated[
        Path | None, typer.Option(help="Banned-phrases list. Omit for the packaged one.")
    ] = None,
    duration_tolerance: Annotated[
        float | None,
        typer.Option(
            help="Projected runtime may miss the target by this fraction, for this "
            "validation. [default: the run's setting, else 0.07]"
        ),
    ] = None,
    max_principal: Annotated[
        int | None,
        typer.Option(
            help="Cap on principal cast members, for this validation. "
            "[default: the run's setting, else 5]"
        ),
    ] = None,
    gate_failure: Annotated[
        str | None,
        typer.Option(
            help="Soft-gate policy for this validation: regenerate | warn | fail; "
            "only fail changes a verdict. [default: the run's policy]"
        ),
    ] = None,
    strict: Annotated[
        bool,
        typer.Option(
            "--strict", help="Treat soft-gate warnings as failures (--gate-failure fail)."
        ),
    ] = False,
    renumber: Annotated[
        bool,
        typer.Option(
            "--renumber",
            help="Reallocate scene ids densely from 0001, across every part of a "
            "story root. DESTRUCTIVE: orphans every audio, image and clip already "
            "rendered.",
        ),
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Report without re-stamping.")
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Machine-readable, on stdout alone.")
    ] = False,
    log_level: LogLevelOpt = "WARNING",
) -> None:
    """Re-check a hand-edited bundle, recompute its hashes, and re-stamp it.

    Offline and free. `mnp-produce` refuses a bundle whose `script.json` no
    longer matches the hash its last validation stamped, so this is the
    command that makes editing the prose by hand a supported operation rather
    than a way to break a run.

    Point it at a bundle, or at a multi-part story root to check every part.
    Gate settings default to the ones the run that wrote the bundle used
    (its quality_report.json), so an untouched bundle keeps the run's
    verdict; a flag overrides one for this validation only.
    """
    _begin("validate", log_level=log_level, as_json=as_json)

    if gate_failure is not None and gate_failure not in GATE_POLICIES:
        _refuse(
            f"--gate-failure must be one of {', '.join(GATE_POLICIES)}, not {gate_failure!r}"
        )
    if strict and gate_failure not in (None, "fail"):
        _refuse(f"--strict is --gate-failure fail; it cannot be combined with {gate_failure}")
    # It re-stamps every bundle it checks: one writer per story folder, so
    # not under a run that is writing the story, nor while the Edit screen
    # saves. On the story's root for a part. A dry run writes nothing.
    if not dry_run and bundle.is_dir():
        _hold_story(bundle)

    try:
        # Held to the ranges `generate` holds the same flags and keys to
        # (PRD 3.5), from the same declarations: `--max-principal 0` and
        # `--duration-tolerance 1` were taken here and refused there.
        check_values({"max_principal": max_principal, "duration_tolerance": duration_tolerance})
        overrides = GateOverrides(
            policy="fail" if strict else gate_failure,
            max_principal=max_principal,
            duration_tolerance=duration_tolerance,
            # Refused here if given and not a file, like the list below.
            banned_phrases=banned_phrases,
            # A list asked for and absent is refused; none found by discovery
            # runs the name gate as not checked, never as passed.
            protected_names=ProtectedNames.load(protected_names, required=False),
        )
        outcomes = validate_story(
            bundle,
            overrides=overrides,
            validator=f"mnp-story {__version__}",
            write=not dry_run,
            renumber=renumber,
        )
    except MnpError as exc:
        _fail(exc)

    failed = [(w, r) for w, r in outcomes if r.verdict == "fail"]
    # What a story root held beside its parts and left alone — a backup, a
    # bundle of another story — and a written part no bundle claims: said,
    # never silently skipped. Parts are found by their manifests.
    found = story_parts(bundle)
    ignored = found.ignored if found is not None else []
    missing = found.missing if found is not None else []

    if as_json:
        _print_json(
            {
                "schema_version": REPORT_SCHEMA,
                # A written part that was not there to check keeps the story
                # from a bare pass, as any check that did not run does.
                "verdict": _worst(
                    [r.verdict for _, r in outcomes]
                    + (["pass_with_warnings"] if missing else [])
                ),
                "dry_run": dry_run,
                "bundles": [_validation_json(r, w, dry_run=dry_run) for w, r in outcomes],
                "ignored": [{"path": str(i.folder), "reason": i.reason} for i in ignored],
                "missing_parts": list(missing),
                "exit_code": StoryStructureError.exit_code if failed else 0,
            }
        )
        if failed:
            raise typer.Exit(StoryStructureError.exit_code)
        return

    for note in found.notes if found is not None else []:
        console.print(f"[yellow]note[/]  {note}", soft_wrap=True)
    many = len(outcomes) > 1
    for where, result in outcomes:
        if many:
            console.print(f"\n[bold dim]{_bundle_name(where)}[/]")
        _report_validation(result, where, dry_run=dry_run)

    if failed:
        err.print()
        for where, result in failed:
            # Under --strict a soft gate is what failed, and calling that a
            # structural failure sends the operator looking for the wrong
            # thing — or, when the structural list is empty, for nothing at
            # all: the message read "structural gates failed ()".
            structural = result.gates.structural_failures
            # The policy may be the bundle's recorded one, not a flag typed here.
            kind = (
                "structural gates"
                if structural
                else f"gates (policy {result.gate_policy}, as under --strict)"
            )
            reasons = "; ".join(g.name for g in (structural or result.gates.soft_failures))
            err.print(
                f"[bold red]StoryStructureError[/]: {kind} failed in "
                f"{_bundle_name(where)} ({reasons}). Fix {where / 'script.json'} and "
                "run this again."
            )
        raise typer.Exit(StoryStructureError.exit_code)


def _bundle_name(path: Path) -> str:
    """A bundle's folder name, `.` and `..` resolved: `validate .` inside a
    part used to report failures "in " — the name of `.` is empty."""
    return Path(path).resolve().name or str(path)


#: Worst-first, so a story's verdict is the worst of its parts. Same order
#: `StoryResult.gate_verdict` uses; kept here rather than imported because
#: the report should not depend on the runner to describe a bundle on disk.
_VERDICT_ORDER = ("pass", "pass_with_warnings", "fail")


def _worst(verdicts: list[str]) -> str:
    return max(
        verdicts or ["pass"],
        key=lambda v: _VERDICT_ORDER.index(v) if v in _VERDICT_ORDER else len(_VERDICT_ORDER),
    )


def _validation_json(result, bundle: Path, *, dry_run: bool) -> dict:
    """One bundle's verdict, in the shape §12.5's story screen reads.

    `not_checked` is carried at the same level as the gate results and not
    folded in with them, because a gate that could not run is neither a pass
    nor a failure and flattening the three into two is how a report comes to
    overstate what it checked.
    """
    return {
        "path": str(bundle),
        "title": result.script.title,
        "verdict": result.verdict,
        "restamped": not dry_run,
        "gates": [
            {
                "name": gate.name,
                "passed": gate.passed,
                "severity": gate.severity.value,
                "findings": list(gate.findings),
                # The figures behind the verdict, as validation_report.json
                # carries them: this payload used to drop them.
                "stats": gate_stats(gate),
                "not_judged": list(gate.not_judged),
            }
            for gate in result.gates.results
        ],
        # Every check that could not run: a structural gate's missing
        # evidence, a gate left out of the report (the name gate with no
        # list), a recorded setting not honoured here.
        "not_checked": list(result.not_checked),
        # True when nothing failed and the verdict is still not `pass`,
        # because of what is listed under `not_checked`.
        "degraded": result.degraded,
        "gate_settings": result.gate_settings.model_dump(mode="json"),
        "content": {
            "unchanged": result.unchanged,
            "changed_scenes": list(result.changed_scenes),
            # Which half of each changed scene is stale: its MP3, its image.
            # Every changed scene in both when `hashes_split` is false — a
            # manifest from before the split cannot tell them apart.
            "changed_audio": list(result.changed_audio),
            "changed_images": list(result.changed_images),
            "hashes_split": result.hashes_split,
            "added_scenes": list(result.added_scenes),
            "removed_scenes": list(result.removed_scenes),
            "changed_variants": list(result.changed_variants),
            "style_changed": result.style_changed,
        },
        "renumbered": [{"was": was, "now": now} for was, now in result.renumbered.items()],
        # Citations `--renumber` re-pointed per file, and closures whose
        # scene is gone, cleared rather than left to name another scene.
        "relinked": dict(result.relinked),
        "cleared_citations": list(result.cleared_citations),
        # Scenes whose choice of look production would guess at, or that
        # may be a slip (PRD 8.3). Notes only: they never move the verdict.
        "variant_notes": list(result.variant_notes),
        # Gate 10's promotions on this bundle's own scene counts (PRD 6.8,
        # 8.2): reported, never applied, never in the verdict.
        "cast_promotable": [p.model_dump(mode="json") for p in result.cast_promotable],
        "plan_drift": [
            {"field": field_name, "was": was, "now": now}
            for field_name, was, now in result.plan_drift
        ],
    }


def _id_list(ids: list[str], limit: int = 6) -> str:
    shown = ", ".join(ids[:limit])
    return shown + (f" and {len(ids) - limit} more" if len(ids) > limit else "")


def _report_validation(result, bundle: Path, *, dry_run: bool) -> None:
    """The same facts `_validation_json` carries, for a person."""
    colour = {"pass": "green", "pass_with_warnings": "yellow"}.get(result.verdict, "red")
    console.print(f"[bold]{result.script.title}[/]")
    console.print(f"  gates      [{colour}]{result.verdict}[/]")
    for gate in result.gates.results:
        if not gate.passed:
            mark = "red" if gate.severity.value == "structural" else "yellow"
            console.print(f"    [{mark}]{gate.name}[/]: {gate.findings[0]}")
    _print_not_judged(result.gates)
    for reason in result.not_checked:
        console.print(f"    [yellow]not checked[/]: {reason}")
    if result.degraded:
        console.print(
            "    [yellow]not a pass[/]: nothing failed, but a check above could "
            "not run, and a gate that did not run is not a gate that passed"
        )

    if result.unchanged:
        console.print("  [dim]content[/]   unchanged since the last stamp")
    else:
        if result.changed_scenes:
            console.print(
                f"  [dim]scenes[/]    {len(result.changed_scenes)} changed "
                f"({_id_list(result.changed_scenes)}) — {_what_is_stale(result)}"
            )
        if result.added_scenes:
            console.print(
                f"  [dim]added[/]     {len(result.added_scenes)} scene(s) "
                f"({_id_list(result.added_scenes)}) — new audio, image and clip each"
            )
        if result.removed_scenes:
            console.print(
                f"  [dim]removed[/]   {len(result.removed_scenes)} scene(s) "
                f"({_id_list(result.removed_scenes)}) — their audio, image and clip "
                "are orphaned"
            )
        if result.changed_variants:
            console.print(
                f"  [dim]cast[/]      {len(result.changed_variants)} reference "
                "image(s) stale: " + ", ".join(result.changed_variants[:6])
            )
        if result.style_changed:
            console.print("  [dim]style[/]     changed — every image is stale")
    if result.renumbered:
        console.print(
            f"  [bold red]renumbered[/] {len(result.renumbered)} scene id(s). "
            "Every audio, image and clip keyed on the old ids is orphaned and "
            "will be paid for again."
        )
        moved = sum(result.relinked.values())
        if moved:
            where = ", ".join(f"{n} in {f}" for f, n in result.relinked.items() if n)
            console.print(f"  [dim]relinked[/]  {moved} citation(s) re-pointed ({where})")
        for cleared in result.cleared_citations:
            console.print(
                f"    [red]cleared[/]: {cleared} — its scene is no longer in the "
                "story; cite the scene that answers it"
            )
    for field_name, was, now in result.plan_drift:
        console.print(
            f"  [dim]plan[/]      {field_name}: {_drift_value(was)} -> {_drift_value(now)}"
        )
    for note in result.variant_notes[:6]:
        console.print(f"  [yellow]look[/]      {note}")
    if len(result.variant_notes) > 6:
        console.print(f"  [dim]...and {len(result.variant_notes) - 6} more look notes[/]")
    for promotion in result.cast_promotable:
        console.print(
            f"  [yellow]cast[/]      {promotion.name} is {promotion.from_tier} but in "
            f"{promotion.scenes} of this bundle's {promotion.of_scenes} scenes, at "
            f"least the {promotion.share:.0%} at which gate 10 promotes to "
            f"{promotion.to_tier}; validate changes no tier"
        )

    console.print()
    if dry_run:
        console.print(f"[bold yellow]DRY RUN[/]  {bundle} was not modified")
    else:
        console.print(f"[bold green]OK[/]  re-stamped {bundle}")


def _drift_value(value: object) -> str:
    """A plan figure for a person: seconds to a tenth, as USAGE shows them.

    Printed raw, float arithmetic read `3609.2000000000003 -> 3610.8`. Only
    the console is rounded; `--json` carries the value as it was compared.
    """
    if isinstance(value, float):
        return f"{value:.1f}"
    return str(value)


def _what_is_stale(result) -> str:
    """What the changed scenes cost to produce again, half by half."""
    if not result.hashes_split:
        return (
            "one narration and one image each (this manifest predates per-scene "
            "audio and image hashes, so it cannot say which changed)"
        )
    audio, images = result.changed_audio, result.changed_images
    return ", ".join(
        [
            f"{len(audio)} MP3(s) to re-record ({_id_list(audio)})" if audio else "no MP3",
            f"{len(images)} image(s) to redraw ({_id_list(images)})" if images else "no image",
        ]
    )


@app.command()
def audit(
    bundle: Annotated[Path, typer.Argument(help="Bundle or part directory.")],
    chapters: Annotated[
        str, typer.Option(help="Comma-separated chapter ids. Default: all.")
    ] = "",
    provider: ProviderOpt = "claude_cli",
    model: Annotated[str, typer.Option(help="Model for the audit.")] = "",
    allow_unknown_model: AllowUnknownOpt = False,
    timeout: Annotated[int, typer.Option(help="Per-call timeout, seconds.")] = 300,
    effort: EffortOpt = "",
    max_cost: Annotated[
        float,
        typer.Option(help="USD ceiling, checked between chapters; 0 = unlimited."),
    ] = 0.0,
    dry_run: DryRunOpt = False,
    yes: YesOpt = False,
    as_json: JsonOpt = False,
    log_json: LogJsonOpt = False,
    log_level: LogLevelOpt = "WARNING",
) -> None:
    """Re-run the consistency audit on a bundle. Never regenerates.

    `validate` re-runs the deterministic gates for free. This costs money,
    because it is a model call — the adversarial check that reads prose
    against the continuity record. After a hand edit it is the only thing
    that can tell you the line you rewrote contradicts chapter four.

    Roughly $0.28 a chapter. Use `--chapters` after editing just one. It
    shows the price and asks first; with no terminal it needs `--yes`.
    `--dry-run` reads the bundle, finds the chapters it would audit, prices
    them and runs the gates, and spends nothing; with `--json` that
    pre-flight is one object on stdout.

    Exits 11 on a contradiction, and 9 when `--max-cost` stopped it before
    every chapter was read and nothing read so far contradicts: a defect
    found outranks a check left unfinished, since raising the ceiling cannot
    un-find it. Either way the reports already bought are printed.

    The deterministic gates are re-run first, for free, under the bundle's
    recorded settings, and reported beside the audit (`gates`). They are
    not stamped and do not set the exit code: `validate` re-stamps.
    """
    _begin("audit", log_level=log_level, as_json=as_json, log_json=log_json)
    wanted = [c.strip() for c in chapters.split(",") if c.strip()] or None
    audit_model = model or default_models_for(provider)["audit"]
    effort = _effort_for(provider, effort)

    try:
        # Held to the ranges `generate` holds the same flags to (PRD 3.5),
        # dry run included: `--max-cost -1` was taken here.
        check_values({"timeout": timeout, "max_cost": max_cost})
        # Refused as `generate` refuses it (PRD 12.7 item 7).
        _check_models({"audit": audit_model}, allow_unknown_model)
        _check_priced(provider, {"audit": audit_model}, max_cost)
        backend = _backend(provider, timeout=timeout, effort=effort)
        # Everything before the first call, free: the bundle and its
        # sidecars read, the chapters found, the gates run, each record
        # wound back. The dry run reports it; the run buys it.
        plan = plan_audit(bundle, chapters=wanted)
    except MnpError as exc:
        _fail(exc, bundle=str(bundle))
    price = estimate_passes(
        {"audit": len(plan.chapters)},
        backend=provider,
        models={"audit": audit_model},
        effort=effort,
    )
    if dry_run:
        preflight = _AuditDryRun(
            bundle=bundle,
            plan=plan,
            price=price,
            provider=provider,
            model=audit_model,
            effort=effort,
            max_cost=max_cost,
        )
        if as_json:
            _print_json(preflight.as_json())
        else:
            preflight.report()
        return
    # Nothing is bought for a chapter with nothing to audit it against, so
    # there is nothing to confirm when every chapter asked for is one.
    if plan.chapters and not yes:
        _confirm_spend(
            price,
            ceiling_note=(
                f"the ${max_cost:.2f} ceiling stops it between chapters; the ones it "
                "does not reach are reported as not audited"
                if max_cost and price.usd > max_cost
                else ""
            ),
        )

    costs = CostTracker(max_usd=max_cost, on_call=_spend_event, assume=assume_for(provider))
    _MODE.costs = costs
    # NFR18, as for `generate`: a chapter's audit is a minute or more of
    # silence, and a long `--chapters` list many of them.
    backend = _beating(
        backend,
        costs,
        planned_s=price.seconds,
        units=unit_seconds(backend=provider),
    )
    emit(
        "run.start",
        f"audit {bundle}",
        command="audit",
        bundle=str(bundle),
        chapters=wanted,
        provider=provider,
        models={"audit": audit_model},
        effort=effort or None,
        max_cost=max_cost or None,
        estimate_usd=round(price.usd, 2),
    )
    _start_heartbeat()
    try:
        outcome = audit_bundle(
            bundle,
            provider=backend,
            model=audit_model,
            costs=costs,
            retry=RetryConfig(),
            plan=plan,
            on_progress=lambda stage, detail, **at: _progress(stage, detail, costs, **at),
        )
    except MnpError as exc:
        _fail(exc, bundle=str(bundle), **_spend(costs))
    _stop_heartbeat()

    if not outcome.clean:
        verdict, exit_code = "contradictions", StoryStructureError.exit_code
    elif outcome.stopped_by_ceiling:
        verdict, exit_code = "incomplete", BudgetExceededError.exit_code
    else:
        verdict, exit_code = "clean", 0

    emit(
        "run.finish",
        f"audit {verdict} — {bundle}",
        command="audit",
        bundle=str(bundle),
        verdict=verdict,
        audited=list(outcome.reports),
        skipped=list(outcome.skipped),
        not_audited=list(outcome.not_audited),
        contradictions=outcome.major_count,
        minor_contradictions=outcome.minor_count,
        warnings=outcome.warning_count,
        gate_verdict=outcome.gates.verdict if outcome.gates else None,
        **_spend(costs),
        exit_code=exit_code,
    )
    if as_json:
        _print_json(
            {
                "schema_version": REPORT_SCHEMA,
                "bundle": str(bundle),
                "title": outcome.script.title,
                "verdict": verdict,
                # The deterministic gates on the bundle as it stands: reported,
                # not stamped. Their own verdict; the exit code is the audit's.
                "gates": _gates_json(outcome.gates) if outcome.gates else None,
                "chapters": [
                    {
                        "chapter_id": chapter_id,
                        "clean": report.clean,
                        "contradictions": [
                            finding.model_dump(mode="json") for finding in report.major
                        ],
                        # Reported, never regenerated or counted against the
                        # verdict (PRD 6.7); `contradictions` stays the majors.
                        "minor_contradictions": [
                            finding.model_dump(mode="json") for finding in report.minor
                        ],
                        "warnings": list(report.continuity_warnings),
                    }
                    for chapter_id, report in outcome.reports.items()
                ],
                "skipped": list(outcome.skipped),
                "not_audited": list(outcome.not_audited),
                "contradictions": outcome.major_count,
                "minor_contradictions": outcome.minor_count,
                "warnings": outcome.warning_count,
                **_spend(costs),
                "exit_code": exit_code,
            }
        )
    _report_audit(outcome, bundle, costs, max_cost=max_cost)
    # Why it exits as it does, in words, as `generate` and `regen-chapter`
    # say it: a supervisor reads a non-zero exit with no such line as a crash.
    if exit_code == StoryStructureError.exit_code:
        message = (
            f"the audit found {outcome.major_count} contradiction(s) against the "
            f"continuity record in {bundle}. Its report is above; fix the chapters it "
            "names, then `mnp-story validate` and audit them again."
        )
        _say_error(
            f"[bold red]StoryStructureError[/]: {message}",
            f"StoryStructureError: {message}",
            error="StoryStructureError",
            exit_code=exit_code,
            bundle=str(bundle),
        )
    elif exit_code == BudgetExceededError.exit_code:
        message = (
            f"the audit stopped at the ${max_cost:.2f} ceiling before every chapter was "
            f"read: {', '.join(outcome.not_audited)} not audited, and nothing read so far "
            "contradicts. Audit them with --chapters under a higher --max-cost."
        )
        _say_error(
            f"[bold yellow]BudgetExceededError[/]: {message}",
            f"BudgetExceededError: {message}",
            error="BudgetExceededError",
            exit_code=exit_code,
            bundle=str(bundle),
        )
    if exit_code:
        raise typer.Exit(exit_code)


def _gates_json(result) -> dict:
    """A gate run's verdict, results and what it could not check."""
    return {
        "verdict": result.verdict,
        "gates": [
            {
                "name": gate.name,
                "passed": gate.passed,
                "severity": gate.severity.value,
                "findings": [str(f) for f in gate.findings],
                "stats": gate_stats(gate),
                "not_judged": list(gate.not_judged),
            }
            for gate in result.gates.results
        ],
        "not_checked": list(result.not_checked),
        "degraded": result.degraded,
    }


def _report_gates(result) -> None:
    """The same, for a person: the verdict, each failure, each check not run."""
    colour = {"pass": "green", "pass_with_warnings": "yellow"}.get(result.verdict, "red")
    console.print(f"  gates      [{colour}]{result.verdict}[/]")
    for gate in result.gates.results:
        if not gate.passed:
            mark = "red" if gate.severity.value == "structural" else "yellow"
            console.print(f"    [{mark}]{gate.name}[/]: {gate.findings[0]}")
    _print_not_judged(result.gates)
    for reason in result.not_checked:
        console.print(f"    [yellow]not checked[/]: {reason}")


def _report_audit(outcome, bundle: Path, costs: CostTracker, *, max_cost: float) -> None:
    console.print(f"[bold]{outcome.script.title}[/]")
    if outcome.gates is not None:
        _report_gates(outcome.gates)
        console.print("    [dim](reported only; `validate` re-stamps)[/]")
    console.print(
        f"  {len(outcome.reports)} chapter(s) audited"
        + (f", {len(outcome.skipped)} skipped" if outcome.skipped else "")
    )

    for chapter_id, report in outcome.flagged():
        console.print(f"\n  [bold red]{chapter_id}[/]")
        for finding in report.major:
            console.print(f"    [red]contradiction[/] {finding}")
            if finding.suggested_fix:
                console.print(f"      [dim]fix[/] {finding.suggested_fix}")
    for chapter_id, report in outcome.reports.items():
        # Reported, never regenerated (PRD 6.7), as `--json` reports them.
        for finding in report.minor:
            console.print(f"  [yellow]minor[/] {chapter_id}: {finding}")
            if finding.suggested_fix:
                console.print(f"      [dim]fix[/] {finding.suggested_fix}")
        for note in report.continuity_warnings:
            console.print(f"  [yellow]note[/] {chapter_id}: {note}")

    console.print()
    verdict = (
        "[green]clean[/]"
        if outcome.clean
        else f"[red]{outcome.major_count} contradiction(s)[/]"
    )
    console.print(f"{verdict}   {_spend_line(costs)}")
    if outcome.stopped_by_ceiling:
        console.print(
            f"[yellow]stopped[/] at the ${max_cost:.2f} ceiling; not audited: "
            f"{', '.join(outcome.not_audited)}. Raise --max-cost and re-run with "
            f"--chapters {','.join(outcome.not_audited)}"
        )
    if not outcome.clean:
        console.print(
            "[dim]nothing was regenerated — fix the script by hand, then "
            f"`mnp-story validate {bundle}`[/]"
        )


#: What `audit --dry-run` has checked by the time it reports, in the order
#: `audit` checks them. Reaching the report means every one passed.
AUDIT_PREFLIGHT_CHECKS = (
    "models",
    "provider",
    "effort",
    "provider resolved",
    # `bundle.json` read and held to the script (exit 12 otherwise), and the
    # script to the contract.
    "bundle",
    # `continuity.json` and `story_bible.json` are there: the record and the
    # world rules the audit reads prose against.
    "continuity record",
    "blueprint",
    # Every chapter asked for is in the script.
    "chapters",
    # The deterministic gates, run free and reported (`gates`), not stamped.
    "gates",
)


@dataclass(frozen=True)
class _AuditDryRun:
    """`audit --dry-run`, for a person or a parser (PRD 12.7): the web's
    review of an audit before it confirms one.

    Shaped like the other pre-flights — `estimate`, `confirmation`,
    `ceiling`, `checks`, `not_checked` — with what an audit is: `chapters`,
    the ones a call is bought for; `skipped`, those with nothing to audit
    against; `gates`, the deterministic gates as `audit --json` reports them;
    and `writes: []`, because an audit writes nothing.
    """

    bundle: Path
    plan: AuditPlan
    price: RunEstimate
    provider: str
    model: str
    effort: str
    max_cost: float

    def ceiling(self) -> dict:
        return {
            "max_cost": self.max_cost or None,
            "projection": (
                None
                if not self.max_cost
                else "under"
                if self.price.usd <= self.max_cost
                else "over"
            ),
            "compared_with": CONFIRMATION_QUOTES,
            # An audit carries no checkpoint's spend: its ceiling counts its own.
            "spent_usd": 0.0,
            "assumed_usd": 0.0,
        }

    def as_json(self) -> dict:
        run = self.price
        chapters = self.plan.chapters
        return {
            "schema_version": REPORT_SCHEMA,
            "dry_run": True,
            "command": "audit",
            "bundle": str(self.bundle),
            "title": self.plan.script.title,
            "chapters": chapters,
            "skipped": list(self.plan.skipped),
            # An audit reports and writes nothing (`validate` re-stamps).
            "writes": [],
            "keeps": [],
            "replaces": [],
            "removes": [],
            "checkpoint_replaced": False,
            "checkpoint_replaced_chapters": 0,
            "resume": False,
            "checkpoint": None,
            "estimate": {
                "backend": self.provider,
                "model": self.model,
                "models": {"audit": self.model},
                "effort": self.effort or None,
                "measured": run.measured,
                "scope": {
                    "through_part": None,
                    # The chapters whose audit is priced.
                    "chapters_priced": len(chapters),
                    "audit": True,
                    "originality_audit": False,
                    "remaining_only": False,
                    "chapter_workers": 1,
                },
                "low": _run_json(run, None),
                "high": _run_json(run, None),
                "confirmation_uses": CONFIRMATION_QUOTES,
            },
            # Asked for whenever a call is bought (`_confirm_spend`).
            "confirmation": {
                "required": bool(chapters),
                "usd": round(run.usd, 2),
                "calls": run.calls,
                "reason": None,
            },
            "repairs": None,
            # `generate`'s shape: an audit gates nothing and reconciles nothing.
            "pending_gates": None,
            "stale_reconciliation": [],
            "ceiling": self.ceiling(),
            "gates": _gates_json(self.plan.gates),
            "checks": list(AUDIT_PREFLIGHT_CHECKS),
            "not_checked": [],
            "exit_code": 0,
        }

    def report(self) -> None:
        run = self.price
        console.print(f"[bold]{self.plan.script.title}[/]")
        _report_gates(self.plan.gates)
        console.print("    [dim](reported only; `validate` re-stamps)[/]")
        chapters = self.plan.chapters
        console.print(
            f"  [dim]audits[/]   {len(chapters)} chapter(s)"
            + (f": {_id_list(chapters)}" if chapters else "")
        )
        if self.plan.skipped:
            console.print(
                f"  [dim]skips[/]    {_id_list(self.plan.skipped)} — nothing to audit "
                "against yet (no record, no world rules)"
            )
        console.print(
            f"  [dim]cost[/]     {_usd(run.usd)} over {run.calls} call(s), about "
            f"{run.wall_clock} · {self.provider} · {self.model}"
            + (f" · effort {self.effort}" if self.effort else "")
        )
        console.print("  " + _measured_note(self.provider, run.measured, repairs=False))
        console.print("  [dim]writes[/]   nothing: an audit reports, and `validate` re-stamps")
        ceiling = self.ceiling()
        if ceiling["max_cost"]:
            verdict = "under" if ceiling["projection"] == "under" else "[red]OVER[/]"
            console.print(
                f"  [dim]ceiling[/]  ${self.max_cost:.2f} — projection is {verdict}; "
                "checked between chapters, which it stops without raising"
            )
        if chapters:
            console.print(
                f"  [dim]confirm[/]  asks for {_usd(run.usd)} first (--yes to confirm it "
                "unattended)"
            )
        console.print(f"  [dim]checks[/]   {', '.join(AUDIT_PREFLIGHT_CHECKS)}: passed")
        console.print()
        console.print("[bold yellow]DRY RUN[/]  nothing was audited and nothing spent")


@app.command("regen-chapter")
def regen_chapter(
    bundle: Annotated[
        Path,
        typer.Argument(help="The story's folder, the part holding the chapter, or a bundle."),
    ],
    chapter: Annotated[
        str, typer.Option("--chapter", help="The chapter to write again, e.g. ch_03.")
    ],
    notes: Annotated[
        str,
        typer.Option(
            help=f"What to change, and why, for the prompt: at most {MAX_NOTES} characters."
        ),
    ] = "",
    notes_file: Annotated[
        Path | None, typer.Option(help="Read --notes from a file (UTF-8).")
    ] = None,
    provider: ProviderOpt = "claude_cli",
    effort: EffortOpt = "",
    timeout: Annotated[
        int, typer.Option(help="Per-call timeout. Chapter prose needs room.")
    ] = 900,
    allow_unknown_model: AllowUnknownOpt = False,
    protected_names: Annotated[Path | None, typer.Option(help=_NAMES_HELP)] = None,
    no_name_gate: Annotated[
        bool,
        typer.Option(
            "--no-name-gate",
            help="Run without a protected-names list. Deliberate, not default.",
        ),
    ] = False,
    banned_phrases: Annotated[
        Path | None,
        typer.Option(help="Banned-phrases list. [default: the run's, else the packaged one]"),
    ] = None,
    max_cost: Annotated[
        float,
        typer.Option(
            help="USD ceiling this regeneration's price is held to before the first call; "
            "0 = unlimited. A price above it is refused. A chapter is not stopped halfway, "
            "so its repairs inside the chapter can spend past it (the dry run's "
            "repairs.worst_case_usd)."
        ),
    ] = 0.0,
    dry_run: DryRunOpt = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="With --dry-run: the whole pre-flight as JSON on stdout."),
    ] = False,
    yes: YesOpt = False,
    log_level: LogLevelOpt = "WARNING",
    log_json: LogJsonOpt = False,
) -> None:
    """Write one chapter again, against the record the story held before it.

    A gate rewrite the operator asked for (PRD 11.2): written down the same
    path a gate round rewrites a chapter by — from the record as it stood
    before the chapter in story order, across parts too, with the closing
    scenes of the chapter before it, the threads its arc owes, and what the
    replaced draft put on the record that later chapters were written
    against — then audited, extracted and spliced into the record, keeping
    its scene ids. `--notes` (or `--notes-file`) says what to change; the
    prompt shows it first.

    The replacement is discarded, and the draft kept, exactly when a gate
    rewrite's would be: more unresolved contradictions than the draft, a
    structural gate made worse, a later chapter's record no longer fitting,
    a death, an answer or a change of look taken back that later chapters
    were written with, or a later look moved to another id — and when it
    would change the looks another part is drawn with, since every other
    part is left as it is. There is no flag to keep it anyway: those
    chapters were written against the draft, and keeping it would leave
    them contradicting the story. Exits 5 when it is discarded.

    Kept, the part holding it is re-gated, its bundle written again and
    re-stamped as `generate` would (exit 11 if a structural gate fails), and
    every other part left as it is — a later part whose record cites the
    replaced draft's scenes is named. Needs the story's checkpoint
    (`.work/story_state.json`), and refuses a part whose other chapters — or
    anything outside its chapters: the title, the style, a character or a
    look — were edited by hand, which rewriting from the checkpoint would
    revert. A part written before looks existed is brought up to them, and
    the dry run says how many scene images that re-keys.

    Priced as one chapter — prose, ledger, audit, and a compaction when the
    record is due one — and asked for first; with no terminal it needs
    `--yes`. `--max-cost` is this regeneration's own, checked against its
    price before the first call: a price above it is refused. A chapter is
    not stopped halfway, so the repairs inside it (an audit rewrite, a
    crossing repair) can take the spend past the ceiling, up to the worst
    case the dry run reports. `--dry-run` checks everything and prices it for
    nothing.
    """
    _begin("regen-chapter", log_level=log_level, as_json=as_json, log_json=log_json)
    if as_json and not dry_run:
        _refuse(
            "--json reports a --dry-run; follow a real regeneration with --log-json, "
            "which streams progress and the outcome as JSON on stderr"
        )
    notes = _read_notes(notes, notes_file)
    chapter = chapter.strip()
    try:
        # Held to the ranges `generate` holds the same flags to (PRD 3.5),
        # dry run included, before the folder is read.
        check_values({"timeout": timeout, "max_cost": max_cost})
    except MnpError as exc:
        _fail(exc)
    if not bundle.is_dir():
        _refuse(f"there is no folder at {bundle}")
    # One writer per story folder, before the checkpoint is read: it rewrites
    # the checkpoint and a part's bundle (`generate`). A dry run writes nothing.
    if not dry_run:
        _hold_story(bundle)
    try:
        target = locate(bundle, chapter)
        names = ProtectedNames.load(protected_names, required=not no_name_gate)
        overrides = GateOverrides(banned_phrases=banned_phrases, protected_names=names)
        # The part is re-gated as the run gated it (`run_gate_settings`),
        # with the protected-names list found here.
        config, policy, settings, settings_notes = resolve_gates(
            target.manifest,
            overrides,
            recorded=run_gate_settings(target.folder, target.manifest),
            folder=target.folder,
        )
        effort = _effort_for(provider, effort)
        _check_models(target.pass_models, allow_unknown_model)
        _check_priced(provider, target.pass_models, max_cost)
        backend = _backend(provider, timeout=timeout, effort=effort)
    except MnpError as exc:
        _fail(exc, bundle=str(bundle))
    price = target.price(provider=provider, effort=effort)
    if max_cost and price.usd > max_cost:
        _fail(
            BudgetExceededError(
                f"regen-chapter {chapter} is priced at {_usd(price.usd)}, above the "
                f"${max_cost:.2f} ceiling, and a chapter is not stopped halfway, so it "
                "is not started. Raise --max-cost."
            ),
            bundle=str(target.folder),
        )
    if dry_run:
        preflight = _RegenDryRun(
            target=target,
            price=price,
            provider=provider,
            effort=effort,
            max_cost=max_cost,
            notes=notes,
            name_gate=not no_name_gate,
            policy=policy,
            settings_notes=tuple(settings_notes),
        )
        _print_preflight(preflight, bundle)
        return

    if not yes:
        _confirm_spend(
            price,
            losses=(
                [
                    (
                        f"replaces the hand edits to {chapter} in "
                        f"{target.folder / 'script.json'} with the new chapter",
                        True,
                    )
                ]
                if target.edited_target
                else []
            ),
        )

    costs = CostTracker(max_usd=max_cost, on_call=_spend_event, assume=assume_for(provider))
    _MODE.costs = costs
    # NFR18: a chapter's prose is minutes of silence, as in `generate`.
    backend = _beating(
        backend,
        costs,
        planned_s=price.seconds,
        units=unit_seconds(backend=provider, run_audit=target.run_audit),
    )
    runner = StoryRunner(
        provider=backend,
        plan=target.plan,
        models=target.models,
        costs=costs,
        retry=RetryConfig(),
        # Its own allowance, never the story's regeneration count.
        budget=RunBudget(max_total_regenerations=REGEN_REPAIRS, max_gate_rounds=0),
        gate_config=config,
        protected=names,
        arcs_range=target.arcs_range,
        gate_policy=policy,
        chapter_workers=target.chapter_workers,
        state_path=target.state_path,
        on_progress=lambda stage, detail, **at: _progress(stage, detail, costs, **at),
    )
    emit(
        "run.start",
        f"regen-chapter {chapter} in {target.folder}",
        command="regen-chapter",
        bundle=str(target.folder),
        story=str(target.root),
        chapter_id=chapter,
        part=target.part,
        parts=target.parts,
        notes=notes or None,
        provider=provider,
        models=target.pass_models,
        effort=effort or None,
        max_cost=max_cost or None,
        estimate_usd=round(price.usd, 2),
    )
    _start_heartbeat()
    try:
        outcome = run_regen(
            runner,
            target,
            notes=notes,
            costs=costs,
            overrides=overrides,
            gate_settings=settings,
            generator=f"mnp-story {__version__}",
            settings_notes=settings_notes,
        )
    except MnpError as exc:
        _fail(exc, bundle=str(target.folder), **_spend(costs))
    _stop_heartbeat()

    _report_regen(outcome, costs)
    facts = _regen_json(outcome, costs)
    emit(
        "run.finish",
        f"regen-chapter {chapter}: {facts['outcome']} — {target.folder}",
        command="regen-chapter",
        **facts,
        **_spend(costs),
        exit_code=outcome.exit_code,
    )
    if not outcome.kept:
        message = (
            f"{chapter}'s replacement was discarded: {outcome.done.reason}. The draft "
            "stands, and its bundle was not touched."
        )
        _say_error(
            f"[bold red]discarded[/]: {message}",
            f"StoryGenerationError: {message}",
            error="StoryGenerationError",
            exit_code=outcome.exit_code,
            bundle=str(target.folder),
        )
    elif outcome.exit_code:
        message = (
            f"part {target.part} fails a structural gate with {chapter} replaced. The "
            "bundle was written for inspection, but it is not shippable. Fix the script "
            f"and re-run `mnp-story validate {target.folder}`."
        )
        _say_error(
            f"[bold red]StoryStructureError[/]: {message}",
            f"StoryStructureError: {message}",
            error="StoryStructureError",
            exit_code=outcome.exit_code,
            bundle=str(target.folder),
        )
    if outcome.exit_code:
        raise typer.Exit(outcome.exit_code)


def _read_notes(notes: str, notes_file: Path | None) -> str:
    """`--notes`, or the file `--notes-file` names, as the prompt gets them.

    Both at once is refused, as for the premise, and so is more than
    `MAX_NOTES` characters: a note is a reason and a direction, and past
    that it crowds the chapter's own prompt. A byte-order mark is not part
    of the note (`utf-8-sig`).
    """
    if notes_file and notes.strip():
        _refuse("give --notes or --notes-file, not both")
    if notes_file:
        try:
            notes = notes_file.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            _fail(ConfigError(f"--notes-file {notes_file} cannot be read: {exc}"))
    notes = notes.strip()
    if len(notes) > MAX_NOTES:
        _refuse(
            f"--notes is {len(notes):,} characters, and at most {MAX_NOTES:,} reach the "
            "prompt. Say what to change in fewer words."
        )
    return notes


#: What `regen-chapter --dry-run` has checked by the time it reports, in the
#: order it checks them. Reaching the report means every one that ran passed.
REGEN_PREFLIGHT_CHECKS = (
    # `--notes` read and within `MAX_NOTES`.
    "notes",
    # The path is a folder; a bundle there reads (exit 12 otherwise).
    "bundle",
    # The story's `.work/story_state.json` reads, at a version this build
    # knows, with its run's settings recorded and no `--force` cleanup owed.
    "checkpoint",
    # The chapter is written, and every chapter has its record update.
    "chapter",
    "record",
    # Its part is written in full and has a bundle here, found by manifest.
    "part",
    # The part's bundle holds no hand edit outside the chapter.
    "hand edits",
    "protected names",
    "banned phrases",
    "effort",
    "models",
    "provider resolved",
    # The price is within `--max-cost` (exit 9 otherwise).
    "ceiling",
)


@dataclass(frozen=True)
class _RegenDryRun:
    """`regen-chapter --dry-run`, for a person or a parser (PRD 12.7).

    Shaped like `generate --dry-run --json` — `plan`, `estimate`, `writes`,
    `keeps`, `replaces`, `confirmation`, `repairs`, `ceiling`, `checks`,
    `not_checked` — with what a regeneration adds: the `chapter` it writes
    again and where it sits, the `story` root, the `notes` as received,
    `replaces_edits` (a hand edit to the chapter itself, which the
    replacement discards), and `later_parts`, whose records the replacement
    may leave citing the replaced draft. `checkpoint` is the story's, which
    it continues without resuming: `resume` is false.
    """

    target: RegenTarget
    price: RunEstimate
    provider: str
    effort: str
    max_cost: float
    notes: str = ""
    name_gate: bool = True
    policy: str = "regenerate"
    settings_notes: tuple[str, ...] = ()

    @property
    def not_checked(self) -> list[str]:
        return [
            *([] if self.name_gate else ["protected names"]),
            *self.settings_notes,
        ]

    @property
    def checks(self) -> list[str]:
        skipped = set() if self.name_gate else {"protected names"}
        return [c for c in REGEN_PREFLIGHT_CHECKS if c not in skipped]

    @property
    def writes(self) -> list[str]:
        t = self.target
        out = [f"{t.folder}/"]
        if t.parts > 1:
            out.append(str(t.root / STORY_INDEX))
        out.append(str(t.state_path))
        return out

    @property
    def replaces(self) -> list[str]:
        folder = self.target.folder
        return [str(folder / name) for name in BUNDLE_FILES if (folder / name).is_file()] + [
            str(self.target.state_path)
        ]

    def ceiling(self) -> dict:
        return {
            "max_cost": self.max_cost or None,
            "projection": (
                None
                if not self.max_cost
                else "under"
                if self.price.usd <= self.max_cost
                else "over"
            ),
            "compared_with": CONFIRMATION_QUOTES,
            # Its own agreement: the checkpoint's spend is not counted.
            "spent_usd": 0.0,
            "assumed_usd": 0.0,
        }

    @property
    def repairs(self) -> int:
        """The repairs inside the chapter its allowance permits: none under
        a recorded `--gate-failure warn` or `fail` (`StoryRunner.repairs`)."""
        return 0 if self.policy in NO_REPAIR_POLICIES else REGEN_REPAIRS

    @property
    def worst(self) -> RunEstimate:
        return self.target.worst_case(
            provider=self.provider, effort=self.effort, repairs=self.repairs
        )

    def as_json(self) -> dict:
        t, run, worst = self.target, self.price, self.worst
        models = t.pass_models
        names = set(models.values())
        return {
            "schema_version": REPORT_SCHEMA,
            "dry_run": True,
            "command": "regen-chapter",
            "bundle": str(t.folder),
            "story": str(t.root),
            "chapter": {
                "chapter_id": t.chapter_id,
                "title": t.chapter.title,
                "arc_id": t.chapter.arc_id,
                "part": t.part,
                "parts": t.parts,
                "index": t.position,
                "total": t.total,
                "scene_ids": [s.scene_id for s in t.chapter.scenes],
                "words": t.chapter.word_count,
                # Every id the replacement may take, in the order it takes
                # them: its own, the free numbers before the next chapter,
                # then letter suffixes (PRD 5.3).
                "slot": list(t.slot),
                # The chapter as the checkpoint holds it, hashed: a review of
                # a chapter another regeneration has since replaced is of a
                # chapter that is gone (`RegenTarget.fingerprint`).
                "fingerprint": t.fingerprint,
            },
            "notes": self.notes or None,
            "writes": self.writes,
            "keeps": [f"{folder}/" for _, folder in t.others],
            "replaces": self.replaces,
            "replaces_edits": [t.chapter_id] if t.edited_target else [],
            "removes": [],
            "checkpoint_replaced": False,
            "checkpoint_replaced_chapters": 0,
            "resume": False,
            "checkpoint": _checkpoint_facts(t.state),
            "plan": _plan_json(t.plan),
            "estimate": {
                "backend": self.provider,
                "model": names.pop() if len(names) == 1 else None,
                "models": dict(models),
                "effort": self.effort or None,
                "measured": run.measured,
                "scope": {
                    "through_part": None,
                    "chapters_priced": 1,
                    "audit": t.run_audit,
                    "originality_audit": False,
                    "remaining_only": False,
                    "chapter_workers": t.chapter_workers,
                    # A compaction is due before the chapter's prompt.
                    "compaction": t.compaction_due,
                },
                "low": _run_json(run, None),
                "high": _run_json(run, None),
                "confirmation_uses": CONFIRMATION_QUOTES,
            },
            "confirmation": {
                "required": True,
                "usd": round(run.usd, 2),
                "calls": run.calls,
                "reason": None,
            },
            "repairs": {
                "max_regenerations": self.repairs,
                # Rounded up from the measured average; the price carries the
                # repairs an ordinary chapter makes, no more.
                "priced_in": run.regenerations,
                # Every repair taken: what the ceiling, held to the price
                # before the first call, does not bound.
                "worst_case_usd": round(worst.usd, 2),
                "worst_case_calls": worst.calls,
            },
            # `generate`'s shape: the part is re-gated as part of the price,
            # and nothing is reconciled.
            "pending_gates": None,
            "stale_reconciliation": [],
            "ceiling": self.ceiling(),
            "gate_policy": self.policy,
            "later_parts": [number for number, _ in t.later],
            # Scenes of the part's other chapters whose image hash changes
            # though nothing they draw does: a part written before looks
            # existed gains every scene's look explicitly (PRD 8.3).
            "rekeys_images": len(t.rekeyed_images),
            # Characters whose looks the part carries only some of, chosen
            # over all its chapters (PRD 8.3): a kept replacement may change
            # which, and what the part's other chapters draw. `run.finish`
            # counts what moved (`looks_redrawn`).
            "looks_selected": list(t.looks_selected),
            "checks": self.checks,
            "not_checked": self.not_checked,
            "exit_code": 0,
        }

    def report(self) -> None:
        t, run = self.target, self.price
        table = Table(box=None, pad_edge=False, header_style="dim")
        table.add_column("pass")
        table.add_column("calls", justify="right")
        table.add_column("cost", justify="right")
        table.add_column("time", justify="right")
        for line in run.lines:
            table.add_row(
                line.pass_name,
                str(line.calls),
                f"${line.usd:.2f}",
                format_duration(line.seconds),
            )
        table.add_row("", "", "", "")
        table.add_row(
            "[bold]total[/]",
            f"[bold]{run.calls}[/]",
            f"[bold]${run.usd:.2f}[/]",
            f"[bold]{run.wall_clock}[/]",
        )
        console.print(table)
        console.print()
        where = f", part {t.part} of {t.parts}" if t.parts > 1 else ""
        console.print(
            f"[dim]chapter[/]  {t.chapter_id} ({t.position}/{t.total}{where}): "
            f"{_shown_premise(t.chapter.title)} — {len(t.chapter.scenes)} scenes, "
            f"{t.chapter.word_count:,} words"
        )
        console.print(
            "[dim]notes[/]    "
            + (_shown_premise(self.notes) if self.notes else "none: a fresh draft of the plan"),
            soft_wrap=True,
        )
        models = t.pass_models
        model = (
            next(iter(set(models.values())))
            if len(set(models.values())) == 1
            else (", ".join(f"{k} {v}" for k, v in models.items()))
        )
        console.print(
            f"[dim]backend[/]  {self.provider} · {model}"
            + (f" · effort {self.effort}" if self.effort else "")
        )
        if not t.run_audit:
            console.print("[dim]skips[/]    consistency audit, as its run did")
        if t.compaction_due:
            console.print(
                "[dim]record[/]   past its prompt budget before this chapter: compacted "
                "first (priced in)"
            )
        console.print(_measured_note(self.provider, run.measured))
        unmeasured = _unmeasured_note(run)
        if unmeasured:
            console.print(unmeasured)
        console.print(f"[dim]writes[/]   {'  and  '.join(self.writes)}")
        if t.others:
            console.print(
                f"[dim]keeps[/]    {'  and  '.join(f'{f}/' for _, f in t.others)} — left "
                "exactly as they are"
            )
        if t.edited_target:
            console.print(
                f"[yellow]replaces[/] the hand edits to {t.chapter_id} in "
                f"{t.folder / 'script.json'}"
            )
        if t.later:
            console.print(
                f"[dim]later[/]    part(s) {', '.join(str(n) for n, _ in t.later)} were "
                "written against the draft: each is checked afterwards, and named if "
                "its record now cites scenes the replacement moved"
            )
        if t.rekeyed_images:
            console.print(
                f"[yellow]re-keys[/]  {len(t.rekeyed_images)} scene image(s) of the part's "
                "other chapters: it was written before looks existed, and written again "
                "each scene names its cast's look (PRD 8.3) — nothing they draw changes, "
                "but production redraws them once"
            )
        if t.looks_selected:
            console.print(
                f"[yellow]looks[/]    {', '.join(t.looks_selected)}: the part carries only "
                "some of their looks, chosen over all its chapters (PRD 8.3) — the new "
                "chapter may change which, and so what its other chapters draw; the run "
                "counts the scenes it redraws"
            )
        worst = self.worst
        if self.repairs:
            console.print(
                f"[dim]repairs[/]  up to {self.repairs} inside the chapter, from its own "
                f"allowance — every one taken, {_usd(worst.usd)} over {worst.calls} "
                "calls; the story's regeneration budget is not touched"
            )
        else:
            console.print(
                f"[dim]repairs[/]  none: the run's --gate-failure {self.policy} buys no "
                "rewrite inside the chapter — an audit's contradictions and a missed "
                "crossing are reported, not repaired"
            )
        console.print(
            "[dim]discards[/] the replacement, keeping the draft, as a gate rewrite's "
            "would be: more contradictions, a structural gate worse, a later chapter's "
            "record broken, a death, answer or look taken back or a later look moved — "
            "or another part's looks changed, since every other part is left as it is"
        )
        ceiling = self.ceiling()
        if ceiling["max_cost"]:
            console.print(
                f"[dim]ceiling[/]  ${self.max_cost:.2f} on this regeneration — the price is "
                "under it; its repairs inside the chapter can take the spend past it, up "
                f"to {_usd(worst.usd)}, since a chapter is not stopped halfway"
            )
        console.print(
            f"[dim]confirm[/]  asks for {_usd(run.usd)} first (--yes to confirm it unattended)"
        )
        console.print(f"[dim]checks[/]   {', '.join(self.checks)}: passed")
        if self.not_checked:
            console.print(f"[dim]not run[/]  {'; '.join(self.not_checked)}")
        console.print()
        console.print("[bold yellow]DRY RUN[/]  nothing was generated and nothing spent")


def _regen_json(outcome: RegenOutcome, costs: CostTracker) -> dict:
    """What a regeneration did, as `run.finish` carries it."""
    done, t = outcome.done, outcome.target
    old = [s.scene_id for s in done.old.scenes]
    new = [s.scene_id for s in done.new.scenes]
    return {
        "bundle": str(t.folder),
        "story": str(t.root),
        "chapter_id": done.chapter_id,
        "part": t.part,
        "parts": t.parts,
        "outcome": "kept" if done.kept else "discarded",
        # Why it was discarded (`runner._rejection`), or null.
        "reason": done.reason or None,
        # The part's verdict as its bundle now carries it: re-stamped when
        # kept, untouched when discarded.
        "verdict": outcome.verdict,
        "not_checked": outcome.not_checked,
        # Rules the re-gate left unjudged for a sample too small, as the
        # console says them; they never moved the verdict.
        "not_judged": done.report_after.not_judged if done.kept else [],
        "scene_ids": new if done.kept else old,
        "scenes_added": [s for s in new if s not in old] if done.kept else [],
        "scenes_removed": [s for s in old if s not in new] if done.kept else [],
        "words": {
            "was": done.old.word_count,
            "now": done.new.word_count if done.kept else None,
        },
        # Promised answers whose citing scene moved (`was` -> `now`).
        "closures": list(done.closures),
        # Each later written part, `validate --dry-run`'s verdict before and
        # after, and `changed` when this regeneration moved it.
        "later_parts": list(outcome.later),
        "warnings": list(done.warnings) if done.kept else [],
        "skipped_repairs": list(done.skipped),
        # Scenes of the part's other chapters whose image hash the kept
        # replacement changed, the bundle before against the one written:
        # production redraws each. `looks_redrawn` of them now draw another
        # look (the part's looks are chosen over all its chapters, PRD 8.3);
        # the rest only name the look they drew (a part from before looks).
        "rekeyed_images": len(outcome.rekeyed_images),
        "looks_redrawn": len(outcome.redrawn),
        # Each character whose carried looks changed: `was` -> `now`.
        "looks_carried_changed": list(outcome.carried_changed),
        "ceiling_reached": costs.exceeded,
        # The whole story's spend, this regeneration's included.
        "story_spent_usd": round(outcome.story_costs.total_usd, 4),
        # And the price assumed for the story's calls of unknown cost.
        "story_assumed_usd": round(outcome.story_costs.assumed_usd, 4),
    }


def _report_regen(outcome: RegenOutcome, costs: CostTracker) -> None:
    """The same facts `_regen_json` carries, for a person."""
    facts = _regen_json(outcome, costs)
    done, t = outcome.done, outcome.target
    console.print()
    console.print(f"[bold]{t.chapter_id} — {_shown_premise(done.old.title)}[/]")
    if done.kept:
        console.print("  outcome    [green]kept[/]: the new chapter replaces the draft")
        ids, added, removed = facts["scene_ids"], facts["scenes_added"], facts["scenes_removed"]
        console.print(
            f"  scenes     {len(ids)} ({ids[0]}-{ids[-1]})"
            + (f"; added {_id_list(added)}" if added else "")
            + (f"; given back {_id_list(removed)}" if removed else "")
            + f"; {facts['words']['was']:,} -> {facts['words']['now']:,} words"
        )
        colour = {"pass": "green", "pass_with_warnings": "yellow"}.get(outcome.verdict, "red")
        where = f"part {t.part}" if t.parts > 1 else "bundle"
        console.print(
            f"  {where:10} [{colour}]{outcome.verdict}[/] — re-gated, written again and "
            "re-stamped"
        )
        for gate in done.report_after.results:
            if not gate.passed:
                mark = "red" if gate.severity.value == "structural" else "yellow"
                console.print(f"    [{mark}]{gate.name}[/]: {gate.findings[0]}")
        _print_not_judged(done.report_after)
        for reason in outcome.not_checked:
            console.print(f"    [yellow]not checked[/]: {reason}")
        if facts["looks_redrawn"]:
            console.print(
                f"  [yellow]redrawn[/]    {facts['looks_redrawn']} scene image(s) of other "
                "chapters now draw another look: the part's looks are chosen over all its "
                "chapters (PRD 8.3), and the new chapter moved the choice"
            )
        for moved in facts["looks_carried_changed"]:
            console.print(
                f"  looks      {moved['character_id']}: the part carries "
                f"{' '.join(moved['now'])} (was {' '.join(moved['was'])})"
            )
        named = facts["rekeyed_images"] - facts["looks_redrawn"]
        if named:
            console.print(
                f"  re-keyed   {named} scene image(s) of other chapters now name their "
                "cast's look: the part predates looks (PRD 8.3); nothing they draw changed"
            )
        for moved in done.closures:
            console.print(
                f"  answers    {moved['label']}: {moved['was'] or 'open'} -> "
                f"{moved['now'] or 'open'}"
            )
        for later in outcome.later:
            if later.get("problem"):
                console.print(
                    f"  [yellow]later[/]      part {later['part']}: {later['problem']}"
                )
            elif later["changed"]:
                first = (later.get("findings") or [""])[0]
                console.print(
                    f"  [yellow]later[/]      part {later['part']}: was {later['was']}, now "
                    f"{later['now']}"
                    + (f" ({first})" if first else "")
                    + " — its record was written against the replaced draft; "
                    f"`mnp-story validate {t.root}` re-checks it"
                )
        for warning in done.warnings[:8]:
            console.print(f"  [yellow]warn[/] {warning}")
    else:
        console.print(f"  outcome    [red]discarded[/]: {done.reason}")
        console.print("  [dim]the draft stands; its bundle was not touched[/]")
    for skipped in done.skipped:
        console.print(f"  [yellow]skipped[/]    {skipped}")
    console.print()
    console.print(
        f"[bold {'green' if done.kept else 'yellow'}]"
        f"{'OK' if done.kept else 'DISCARDED'}[/]  {t.folder}   {_spend_line(costs)} "
        f"(the story: ${outcome.story_costs.total_usd:.2f}"
        # And what the story assumes for its calls of unknown cost, which
        # `story_assumed_usd` carries, said as `_spend_so_far` says it.
        + (
            f" (+${outcome.story_costs.assumed_usd:.2f} assumed)"
            if outcome.story_costs.assumed_usd
            else ""
        )
        + ")"
    )
    if done.kept:
        transcript = t.folder / "transcript.txt"
        console.print(f"[dim]read {transcript}[/]")


#: What `show --what` can print.
SHOW_WHAT = (
    "bible",
    "cast",
    "outline",
    "threads",
    "gates",
    "chapter",
    "closures",
    "checkpoint",
)


@app.command()
def show(
    bundle: Annotated[Path, typer.Argument(help="Bundle directory.")],
    what: Annotated[
        str,
        typer.Option(
            help="bible | outline | cast | threads | gates | chapter | closures | checkpoint"
        ),
    ] = "bible",
    chapter: Annotated[
        str, typer.Option(help="With --what chapter: the chapter id, e.g. ch_03.")
    ] = "",
    as_json: JsonOpt = False,
) -> None:
    """Print the bible, outline, cast, threads, gates, a chapter, closures or checkpoint.

    `gates` is the verdict the bundle is stamped with and the report behind
    it, read from disk and never re-run — `validate --dry-run` re-runs them.
    `chapter` prints one chapter's scenes; on a story root it finds the part
    holding it. `closures` is each promised answer the continuity record
    holds and the scene cited as answering it, the citations the thread
    closure gate checks — so an editor can say which scene a cut would leave
    unanswered. `checkpoint` is what the story's `.work/story_state.json`
    holds — whose it is, what it was agreed for, what a resume would buy and
    whether it would ask, the settings to resume it with, and whether the
    bundles here agree with it — read from its content, never its file time;
    `exists: false` where there is none. Nothing here writes.

    Every view reads a bundle through the checks `validate` and `audit` make
    (`_vetted`): a missing or malformed `bundle.json`, a newer
    `bundle_version` or a `bundle_id` its script disagrees with is a
    `BundleError`, exit 12. The blueprint views (`bible`, `cast`, `outline`,
    `threads`) also read an outline written for review, which has no
    `bundle.json`, and on a story root the first part's — every part holds
    the whole story's blueprint and outline.
    """
    _begin("show", as_json=as_json)
    if what not in SHOW_WHAT:
        _refuse(f"--what must be one of {', '.join(SHOW_WHAT)}")
    if what == "chapter" and not chapter:
        _refuse("--what chapter needs --chapter, e.g. --chapter ch_03")
    if chapter and what != "chapter":
        _refuse("--chapter goes with --what chapter")
    if not bundle.is_dir():
        _refuse(f"there is no folder at {bundle}")

    if what == "gates":
        _show_gates(bundle, as_json=as_json)
        return
    if what == "chapter":
        _show_chapter(bundle, chapter, as_json=as_json)
        return
    if what == "closures":
        _show_closures(bundle, as_json=as_json)
        return
    if what == "checkpoint":
        _show_checkpoint(bundle, as_json=as_json)
        return

    name = "story_bible.json" if what in ("bible", "cast") else "outline.json"
    try:
        source = _blueprint_dir(bundle)
    except MnpError as exc:
        _fail(exc)
    target = source / name
    if not target.is_file():
        _refuse(f"nothing to show for --what {what}: there is no {name} in {source}")
    try:
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        # Was "unexpected PermissionError", exit 1.
        _fail(BundleError(f"{target} cannot be read: {getattr(exc, 'strerror', '') or exc}"))
    try:
        if what in ("bible", "cast"):
            data = StoryBible.model_validate_json(text)
            if what == "cast":
                variants = _cast_variants(bundle, data.characters)
                cast = [
                    {
                        "character_id": c.character_id,
                        "name": c.name,
                        "role": c.role,
                        "tier": c.tier,
                        "want": c.want,
                        "flaw": c.flaw,
                        "appearance": c.appearance,
                        "identity_cue": c.identity_cue,
                        # Every look the record holds, v1 the blueprint's,
                        # each with the parts whose bundle carries it (PRD
                        # 8.3: at most four a bundle); empty before any prose.
                        "variants": variants.get(c.character_id, []),
                    }
                    for c in data.characters
                ]
                if as_json:
                    _print_json({"schema_version": REPORT_SCHEMA, "cast": cast})
                    return
                for c in data.characters:
                    console.print(f"[bold]{c.name}[/] ({c.role}/{c.tier})")
                    console.print(f"  want {c.want}")
                    console.print(f"  flaw {c.flaw}")
                    console.print(f"  look {c.appearance}")
                    for look in variants.get(c.character_id, []):
                        if look["variant_id"] == "v1":
                            continue
                        parts = look.get("parts")
                        console.print(
                            f"  {look['variant_id']} from {look['from_chapter']}"
                            + (
                                f" ({look['appearance_delta']})"
                                if look.get("appearance_delta")
                                else ""
                            )
                            + f": {look['appearance']}"
                            + (f" ({NOT_DRAWN})" if parts == [] else "")
                        )
                    console.print()
                return
        else:
            data = Outline.model_validate_json(text)
            if what == "threads":
                threads = [
                    {
                        "thread_id": t.thread_id,
                        "label": t.label,
                        "question": t.question,
                        "importance": t.importance,
                        "opened_in_arc": t.opened_in_arc,
                        "must_close_by_arc": t.must_close_by_arc,
                    }
                    for t in data.thread_registry
                ]
                if as_json:
                    _print_json({"schema_version": REPORT_SCHEMA, "threads": threads})
                    return
                for t in data.thread_registry:
                    console.print(f"[{t.importance}] {t.thread_id}: {t.question}")
                return

        # `bible` and `outline` are the stored models, wrapped like every
        # other payload. Printed bare, the outline carried no schema_version
        # at all and the bible's was its own model's, which would have moved
        # the day the model did — neither is something a consumer can pin.
        if as_json:
            _print_json({"schema_version": REPORT_SCHEMA, what: data.model_dump(mode="json")})
        else:
            console.print_json(data.model_dump_json(indent=2))
    except ValueError as exc:
        # A file that exists and will not parse — a hand edit gone wrong. It
        # was a traceback and an empty stdout, so a caller under `--json` got
        # no answer at all (PRD 12.7 item 6).
        _fail(BundleError(f"{target} does not parse: {describe_error(exc)}"))


def _bundles_at(path: Path) -> list[Path]:
    """The bundle at `path`, or every part of the story rooted there."""
    return part_bundles(path) or [Path(path)]


#: Said of a recorded look no part carries, in `show --what cast`'s console.
NOT_DRAWN = "recorded, not drawn: a bundle carries at most four looks per character"


def _cast_variants(path: Path, characters: Sequence = ()) -> dict[str, list[dict]]:
    """Each character's looks, by character id: every look the record holds,
    each with the parts whose bundle carries it (`parts`).

    The record is the last written part's `continuity.json`, which holds
    every change of look so far (PRD 8.3); a bundle carries at most four per
    character, chosen at assembly, so a recorded look may be carried by no
    part (`parts` empty). v1 is the blueprint's look, as the newest part
    that carries it has it — a hand edit there shows — and the blueprint's
    otherwise. With no `continuity.json` (or one that does not load), the
    looks the last part's `script.json` carries, as before. Empty where
    there is no script yet (an outline for review) or it does not load:
    `show` reports the blueprint either way, and `validate` is what explains
    a broken script.
    """
    bundles = _bundles_at(path)
    last = bundles[-1]
    try:
        script = Script.model_validate_json((last / "script.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    # Which parts carry each look: every part's script, by its own number —
    # a part asked for alone is read with its siblings (found by manifest).
    numbered = [(_part_number(folder, i), folder) for i, folder in enumerate(bundles, start=1)]
    if len(bundles) == 1:
        # Parts in conflict: `validate` explains; this part is read alone.
        with contextlib.suppress(MnpError):
            numbered += sorted(sibling_bundles(last).items())
    carried: dict[str, dict[str, list[int]]] = {}
    newest: dict[str, dict[str, dict]] = {}
    for number, folder in sorted(numbered):
        try:
            mine = Script.model_validate_json((folder / "script.json").read_text("utf-8"))
        except (OSError, ValueError):
            continue
        for character in mine.characters:
            for variant in character.variants:
                carried.setdefault(character.character_id, {}).setdefault(
                    variant.variant_id, []
                ).append(number)
                newest.setdefault(character.character_id, {})[variant.variant_id] = (
                    variant.model_dump(mode="json", exclude_none=True)
                )
    try:
        record = Ledger.model_validate_json(
            (last / "continuity.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        record = None
    if record is None or not characters:
        return {
            c.character_id: [
                {
                    **v.model_dump(mode="json", exclude_none=True),
                    "parts": carried.get(c.character_id, {}).get(v.variant_id, []),
                }
                for v in c.variants
            ]
            for c in script.characters
        }
    out: dict[str, list[dict]] = {}
    for character in characters:
        cid = character.character_id
        parts = carried.get(cid, {})
        first = newest.get(cid, {}).get("v1") or {
            "variant_id": "v1",
            "from_chapter": FIRST_CHAPTER,
            "appearance": character.appearance,
        }
        looks = [{**first, "parts": parts.get("v1", [])}]
        for look in record.appearances.get(character.name) or []:
            entry = {
                "variant_id": look.variant_id,
                "from_chapter": look.from_chapter,
                "appearance": look.appearance,
            }
            if look.appearance_delta:
                entry["appearance_delta"] = look.appearance_delta
            if look.identity_cue:
                entry["identity_cue"] = look.identity_cue
            looks.append({**entry, "parts": parts.get(look.variant_id, [])})
        out[cid] = looks
    return out


def _part_number(folder: Path, fallback: int) -> int:
    """The part a bundle is, by its own manifest; `fallback` when it will not say."""
    try:
        return int(json.loads((folder / "bundle.json").read_text("utf-8"))["part"]["number"])
    except (OSError, ValueError, KeyError, TypeError):
        return fallback


def _vetted(path: Path, *, required: bool = True) -> BundleManifest | None:
    """`path`'s manifest, after the checks `validate` and `audit` make (PRD 11.2).

    Present, well-formed, a `bundle_version` this reader knows, and naming
    the bundle its `script.json` does — a `BundleError` otherwise. `show`
    skipped them for every view but `gates`, so it printed a bundle from a
    newer mnp-story, or one whose manifest was gone, and exited 0.

    The script is only read for its id, not held to the contract: a script
    a hand edit left inconsistent is `validate`'s to repair, and the view
    that needs it says why it does not load. `required=False` lets through
    a folder holding neither contract file — an outline for review — as
    None.
    """
    path = Path(path)
    if not required and not any((path / name).exists() for name in CONTRACT_FILES):
        return None
    manifest = read_manifest(path, program="mnp-story")
    try:
        data = json.loads((path / "script.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return manifest
    script_id = data.get("bundle_id") if isinstance(data, dict) else None
    if isinstance(script_id, str):
        check_bundle_id(path, manifest, Script.model_construct(bundle_id=script_id))
    return manifest


def _blueprint_dir(path: Path) -> Path:
    """Where `show` reads the blueprint and outline of `path`: every part vetted.

    A bundle's own; for a story root, the first part's, since the blueprint
    and outline are generated once and written into every part — the root
    has none of its own once a part is written, and `show <root> --what
    bible` was a raw "[Errno 2]". A folder holding no bundle is read as it
    stands: `mnp-story outline` writes one for review.
    """
    parts = part_bundles(path)
    for part in parts:
        _vetted(part)
    if parts:
        return parts[0]
    _vetted(path, required=False)
    return Path(path)


def _read_report(path: Path, name: str) -> dict | None:
    try:
        data = json.loads((path / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _stamped_gates(path: Path) -> dict:
    """The gate verdict a bundle carries and the report that explains it.

    `validation_report.json` explains the stamp when it was written by the
    validation that set it; `quality_report.json` when the bundle has not
    been re-stamped since the run. Any other report on disk is shown marked
    `current: false` — older than the verdict, never passed off as its
    reasons. `stale` is why the stamp itself cannot be trusted
    (`validation_problem`, a missing `script.json` included), or null.
    """
    manifest = _vetted(path)
    assert manifest is not None
    validation = _read_report(path, "validation_report.json")
    quality = _read_report(path, "quality_report.json")

    def same(a, b) -> bool:
        try:
            first = a if isinstance(a, datetime) else datetime.fromisoformat(str(a))
            second = b if isinstance(b, datetime) else datetime.fromisoformat(str(b))
        except ValueError:
            return False
        for moment in (first, second):
            if moment.tzinfo is None:
                return False
        return abs((first - second).total_seconds()) <= 1.0

    stamped = manifest.validated_at
    source, report, current = None, None, False
    if validation is not None and stamped and same(validation.get("validated_at"), stamped):
        source, report, current = "validation_report.json", validation, True
    elif quality is not None and stamped and same(stamped, manifest.generated_at):
        source, report, current = "quality_report.json", quality, True
    elif validation is not None or quality is not None:
        source = "validation_report.json" if validation is not None else "quality_report.json"
        report = validation if validation is not None else quality

    report = report or {}
    return {
        "path": str(path),
        "bundle_id": manifest.bundle_id,
        "part": {"number": manifest.part.number, "of": manifest.part.of},
        "verdict": manifest.gates.quality,
        "originality": manifest.gates.originality,
        "validated_at": stamped.isoformat() if stamped else None,
        "stale": validation_problem(path, manifest),
        "source": source,
        "current": current,
        "gates": [g for g in report.get("gates") or [] if isinstance(g, dict)],
        "not_checked": [str(r) for r in report.get("gates_not_run") or []],
        "gate_settings": (
            manifest.gate_settings.model_dump(mode="json") if manifest.gate_settings else None
        ),
    }


def _show_gates(bundle: Path, *, as_json: bool) -> None:
    try:
        stamps = [_stamped_gates(b) for b in _bundles_at(bundle)]
    except MnpError as exc:
        _fail(exc)
    if as_json:
        _print_json({"schema_version": REPORT_SCHEMA, "gates": stamps})
        return
    for stamp in stamps:
        colour = {"pass": "green", "pass_with_warnings": "yellow"}.get(stamp["verdict"], "red")
        where = (
            f" (part {stamp['part']['number']} of {stamp['part']['of']})"
            if stamp["part"]["of"] > 1
            else ""
        )
        console.print(f"[bold]{stamp['bundle_id']}[/]{where}")
        console.print(f"  gates      [{colour}]{stamp['verdict']}[/]")
        console.print(f"  originality {stamp['originality']}")
        console.print(f"  validated  {stamp['validated_at'] or 'never'}")
        if stamp["stale"]:
            console.print(f"  [red]stale[/]      {stamp['stale']}")
        if stamp["source"]:
            note = "" if stamp["current"] else " — older than the stamp; may not describe it"
            console.print(f"  [dim]from[/]       {stamp['source']}{note}")
        for gate in stamp["gates"]:
            mark = (
                "green"
                if gate.get("passed")
                else ("red" if gate.get("severity") == "structural" else "yellow")
            )
            first = (gate.get("findings") or [""])[0]
            state = "pass" if gate.get("passed") else "fail"
            console.print(
                f"    [{mark}]{gate.get('name')}[/] {state}" + (f": {first}" if first else "")
            )
            # A report written before gates said so carries none.
            for why in gate.get("not_judged") or []:
                console.print(f"      [dim]not judged[/] {why}")
        for reason in stamp["not_checked"]:
            console.print(f"    [yellow]not checked[/]: {reason}")
        console.print()


def _closures_of(path: Path) -> tuple[list[dict], str | None]:
    """The closed threads `path/continuity.json` records with the scene each
    cites, and why none could be read, when none could."""
    source = path / "continuity.json"
    if not source.is_file():
        return [], None
    try:
        ledger = Ledger.model_validate_json(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], f"{source.name} does not parse: {type(exc).__name__}"
    closures = [
        {
            "thread_id": thread.thread_id or key,
            "label": thread.label,
            "scene_id": normalise_scene_id(thread.resolved_by_scene_id),
            "chapter": thread.resolved_in_chapter,
        }
        for key, thread in ledger.threads.items()
        if thread.status == "closed" and thread.resolved_by_scene_id
    ]
    return closures, None


def _show_closures(bundle: Path, *, as_json: bool) -> None:
    """`show --what closures`: for the bundle, or each part of a story root,
    the promised answers its continuity record closes and the scene each
    cites. Read from `continuity.json`, never re-run: the thread closure
    gate checks exactly these citations against the scenes on disk."""
    entries = []
    for path in _bundles_at(bundle):
        try:
            manifest = _vetted(path)
        except MnpError as exc:
            _fail(exc)
        closures, problem = _closures_of(path)
        entries.append(
            {
                "bundle": str(path),
                "part": manifest.part.number if manifest is not None else None,
                "closures": closures,
                "problem": problem,
            }
        )
    if as_json:
        _print_json({"schema_version": REPORT_SCHEMA, "closures": entries})
        return
    for entry in entries:
        console.print(f"[bold]{entry['bundle']}[/]")
        if entry["problem"]:
            console.print(f"  [red]{entry['problem']}[/]")
        for closure in entry["closures"]:
            console.print(f"  {closure['scene_id']}  answers  {closure['label']}")
        if not entry["closures"] and not entry["problem"]:
            console.print("  [dim]no closed thread recorded[/]")


def _show_checkpoint(folder: Path, *, as_json: bool) -> None:
    """`show --what checkpoint` (`checkpoint_view.describe_checkpoint`): what
    the checkpoint governing `folder` holds, for a person or a parser."""
    view = describe_checkpoint(folder)
    if as_json:
        _print_json({"schema_version": REPORT_SCHEMA, "checkpoint": view})
        return
    from rich.markup import escape

    def say(label: str, text: str) -> None:
        console.print(f"  [dim]{label:10}[/] {escape(text)}", soft_wrap=True)

    console.print(f"[bold]checkpoint[/] {escape(str(view['path']))}")
    lock = view.get("lock") or {}
    if lock.get("held"):
        say(
            "writing",
            (lock.get("command") or "another process")
            + (f" (pid {lock['pid']})" if lock.get("pid") is not None else "")
            + (f" since {lock['since']}" if lock.get("since") else "")
            + " holds this story: any other writer is refused until it ends",
        )
    if not view["exists"]:
        say("none", "no run has checkpointed here; nothing to resume")
        return
    if not view["readable"]:
        say("unreadable", str(view["problem"]))
        return
    agreed = view["agreed"]
    if view["kind"] == "outline":
        say("kind", "an outline's own: agreed for the blueprint and arc outline only")
    elif agreed is not None:
        through = agreed["through_part"]
        say(
            "kind",
            "a prose run's: agreed for "
            + (
                "every part"
                if through is None
                else "part 1"
                if through == 1
                else f"parts 1-{through}"
            )
            + (", with the audit" if agreed["audit"] else ", without the audit")
            + (
                f", ceiling ${agreed['max_cost']:.2f}" if agreed["max_cost"] else ", no ceiling"
            ),
        )
    else:
        say("kind", "an earlier build's: what its run was agreed for is not recorded")
    holds = view["holds"] or {}
    written = holds.get("chapters_written") or []
    say(
        "holds",
        ", ".join(
            [
                *([f"blueprint {holds['title']!r}"] if holds.get("blueprint") else []),
                *([f"arc outline ({holds['arcs']} arcs)"] if holds.get("outline") else []),
                f"{holds.get('chapter_plans', 0)} chapter plan(s)",
                f"{len(written)} chapter(s) written"
                + (f" ({_id_list(written)})" if written else ""),
            ]
        ),
    )
    for part in view["parts"]:
        facts = [part["status"]]
        if part["gated"] is not None:
            facts.append(f"gated {part['gated'] or '(verdict not recorded)'}")
        if part["delivered"]:
            facts.append("delivered")
        say(f"part {part['number']}", ", ".join(facts))
    if holds.get("force_cleanup") is not None:
        say("cleanup", f"--force still owes {len(holds['force_cleanup'])} removal(s)")
    spend = view["spend"] or {}
    say(
        "spend",
        f"${spend.get('spent_usd', 0):.2f} over {spend.get('calls', 0)} calls"
        + (
            f" plus about ${spend['assumed_usd']:.2f} assumed for "
            f"{spend.get('unknown_cost_calls', 0)} call(s) of unknown cost"
            if spend.get("assumed_usd")
            else ""
        ),
    )
    flags = view["resume_flags"]
    if flags:
        say(
            "settings",
            f"--duration {flags['duration']} --parts {flags['parts']} --chapter-length "
            f"{flags['chapter_length']} --wpm {flags['wpm']} --arcs {flags['arcs']} "
            f"--chapter-workers {flags['chapter_workers']}"
            + (f" --model {flags['model']}" if flags["model"] else "")
            + (f" --audit-model {flags['audit_model']}" if flags["audit_model"] else ""),
        )
    if view["models"]:
        say("models", ", ".join(f"{k} {v}" for k, v in view["models"].items()))
    resume = view["resume"] or {}

    def step(work: dict) -> str:
        left = work["work_left"]
        bought = [f"{n} {k}" for k, n in left.items() if n]
        return ("buys " + ", ".join(bought) if bought else "buys nothing") + (
            f"; asks first: {work['reason']}" if work["needs_confirmation"] else ""
        )

    if resume.get("as_agreed"):
        say("resume", "within its agreement " + step(resume["as_agreed"]))
    if resume.get("next"):
        nxt = resume["next"]
        target = "every part" if nxt["through_part"] is None else f"part {nxt['through_part']}"
        say("next", f"the prose of {target} " + step(nxt))
    continuation = view["continuation"]
    say(
        "continues",
        {
            "resume": "generate --resume finishes the run that stopped here",
            "prose": "generate --resume buys the prose of this outline",
            "part": "generate --resume --through-part N buys the next part",
        }.get(continuation, "nothing: there is nothing left to buy here"),
    )
    folder_view = view["folder"] or {}
    for entry in folder_view.get("bundles") or []:
        state = (
            "absent"
            if not entry["present"]
            else entry["problem"]
            or (
                "matches the checkpoint"
                if entry["matches_checkpoint"]
                else f"edited: {_id_list(entry['edited_chapters'])}"
            )
        )
        say(f"bundle {entry['part']}", state)
    files = folder_view.get("outline_files") or {}
    if files:
        say("outline", ", ".join(f"{name} {state}" for name, state in files.items()))
    if folder_view.get("newer_than_bundles") is not None:
        say(
            "newer",
            "the checkpoint was saved after its bundles were written"
            if folder_view["newer_than_bundles"]
            else "the bundles were written after the checkpoint's last save",
        )
    for regen in view["regenerated"]:
        say(
            "regen",
            f"{regen['chapter_id']} {'kept' if regen['kept'] else 'discarded'} "
            f"({str(regen['at'])[:16]}, ${regen['spent_usd']:.2f})"
            + (f": {regen['reason']}" if regen["reason"] else ""),
        )
    if view["problem"]:
        say("note", str(view["problem"]))


def _show_chapter(bundle: Path, chapter_id: str, *, as_json: bool) -> None:
    from mnp_core.models.script import Chapter

    known: list[str] = []
    for where in _bundles_at(bundle):
        script = where / "script.json"
        try:
            _vetted(where)
            if not script.is_file():
                raise BundleError(f"{where}: missing script.json")
            try:
                text = script.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise BundleError(
                    f"{script} cannot be read: {getattr(exc, 'strerror', '') or exc}"
                ) from exc
            try:
                data = json.loads(text)
            except ValueError as exc:
                raise BundleError(f"{script} does not parse: {exc}") from exc
            if not isinstance(data, dict):
                raise BundleError(f"{script} is not a JSON object")
        except MnpError as exc:
            _fail(exc)
        for raw in data.get("chapters") or []:
            if not isinstance(raw, dict):
                continue
            known.append(str(raw.get("chapter_id")))
            if raw.get("chapter_id") != chapter_id:
                continue
            try:
                found = Chapter.model_validate(raw)
            except ValueError as exc:
                _fail(BundleError(f"{script}: {chapter_id} is invalid: {describe_error(exc)}"))
            payload = {"bundle": str(where), **found.model_dump(mode="json", exclude_none=True)}
            if as_json:
                _print_json({"schema_version": REPORT_SCHEMA, "chapter": payload})
                return
            console.print(f"[bold]{found.chapter_id} — {found.title}[/]")
            if found.arc_id:
                console.print(f"  [dim]arc[/] {found.arc_id}   [dim]in[/] {where}")
            for scene in found.scenes:
                cast = ", ".join(scene.characters_in_scene)
                who = f"  [dim]{cast}[/]" if cast else ""
                console.print(f"\n  [bold]{scene.scene_id}[/]{who}")
                console.print(f"  {scene.narration}")
                console.print(f"  [dim]image[/] {scene.image_prompt}")
            if found.cliffhanger:
                console.print(f"\n  [dim]cliffhanger[/] {found.cliffhanger}")
            return
    _refuse(
        f"no chapter {chapter_id!r} in {bundle}"
        + (f"; it has {', '.join(known)}" if known else "")
    )


#: Whether each command can spend money. Declared rather than inferred so a
#: new command has to say, and `test_cli_schema` fails until it does.
COMMAND_COST = {
    "estimate": "free",
    "providers": "free",
    "schema": "free",
    "show": "free",
    "validate": "free",
    "outline": "paid, free under --dry-run",
    "audit": "paid, free under --dry-run",
    "generate": "paid, free under --dry-run",
    "regen-chapter": "paid, free under --dry-run",
}


def _option_choices() -> dict[str, list[str]]:
    """Values an option accepts where its type alone does not say.

    Each is checked in code where the option is used; these are the same
    names that code checks against, not a copy of them.
    """
    return {
        "gate_failure": list(GATE_POLICIES),
        "effort": list(EFFORT_LEVELS),
        "what": list(SHOW_WHAT),
        "log_level": list(LOG_LEVELS),
        # A disabled backend is refused, so it is not a choice; it is listed
        # under `providers` with the reason instead.
        "provider": [p for p in _registered_providers() if p not in DISABLED_PROVIDERS],
    }


def _registered_providers() -> list[str]:
    """Every backend, including ones no command has imported yet.

    Providers register on import, so without this `schema` would list only
    the backends this process happened to have loaded.
    """
    from mnp_story.providers.llm import (  # noqa: F401
        anthropic_sdk,
        antigravity_cli,
        claude_cli,
        codex_cli,
    )

    return available_providers()


def _type_name(param) -> str:
    """A JSON-ish type for a Click parameter, by Click's own type name.

    Compared by name, not by class: Typer's Click types are not always the
    classes `click` exports, which is the same trap `typed()` in `generate`
    documents.
    """
    if getattr(param, "is_flag", False):
        return "boolean"
    name = getattr(param.type, "name", "text")
    for prefix, kind in (
        # "int" in this Click, "integer" and "integer range" in others.
        ("int", "integer"),
        ("float", "number"),
        ("boolean", "boolean"),
        ("choice", "choice"),
        ("path", "path"),
        ("file", "path"),
        ("directory", "path"),
    ):
        if name.startswith(prefix):
            return kind
    return "string"


def _jsonable(value: object) -> object:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (tuple, list)):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return None


def _describe_param(command: str, param, *, reads_config: bool = False) -> dict:
    choices = list(getattr(param.type, "choices", None) or []) or _option_choices().get(
        param.name
    )
    out = {
        "name": param.name,
        "kind": "option" if param.param_type_name == "option" else "argument",
        "flags": list(getattr(param, "opts", [])) + list(getattr(param, "secondary_opts", [])),
        "type": "choice" if choices else _type_name(param),
        "choices": choices or None,
        "default": None if callable(param.default) else _jsonable(param.default),
        "required": bool(param.required),
        "multiple": bool(getattr(param, "multiple", False)),
        "help": getattr(param, "help", None) or "",
    }
    # On every command that reads `--config`: each resolves its flags
    # through the same table (`_Flags`), so the key is the same everywhere.
    if reads_config:
        if param.name in FLAG_KEYS:
            out["config_key"] = ".".join(FLAG_KEYS[param.name])
        elif param.name in NEGATING_KEYS:
            out["config_key"] = ".".join(NEGATING_KEYS[param.name])
            out["config_negates"] = True
    if param.name == "provider":
        out["disabled_choices"] = dict(DISABLED_PROVIDERS)
    return out


def _describe_cli() -> dict:
    """Every command, option and config key, from the definitions themselves."""
    group = typer.main.get_command(app)
    commands = []
    for name in group.list_commands(click_context := typer.Context(group)):
        cmd = group.get_command(click_context, name)
        help_text = (cmd.help or "").strip().split("\n\n")[0].replace("\n", " ")
        reads = any(p.name == "config" for p in cmd.params)
        commands.append(
            {
                "name": name,
                "help": help_text,
                "cost": COMMAND_COST.get(name),
                "reads_config": reads,
                "params": [_describe_param(name, p, reads_config=reads) for p in cmd.params],
            }
        )

    flag_for = {key: name for name, key in FLAG_KEYS.items()}
    negated_by = {key: name for name, key in NEGATING_KEYS.items()}
    unread = unhonoured_keys()
    keys = []
    for block in CONFIG_SCHEMA:
        for key in sorted(CONFIG_SCHEMA[block]):
            where = (block, key)
            # An alias is read as the key it stands for, so it sets that flag.
            meant = ALIASES.get(where, where)
            param = flag_for.get(meant) or negated_by.get(meant)
            keys.append(
                {
                    "block": block,
                    "key": key,
                    "path": f"{block}.{key}",
                    "flag": f"--{param.replace('_', '-')}" if param else None,
                    "param": param,
                    "negates": meant in negated_by,
                    "honoured": where not in unread,
                    # The key this one is another name for, or null.
                    "alias_of": ".".join(meant) if meant != where else None,
                    # The commands that read it: those taking its flag and --config.
                    "read_by": [
                        c["name"]
                        for c in commands
                        if c["reads_config"] and any(p["name"] == param for p in c["params"])
                    ],
                }
            )

    return {
        "schema_version": REPORT_SCHEMA,
        "program": "mnp-story",
        "version": __version__,
        "commands": commands,
        "config": {
            "flag": "--config",
            "read_by": [c["name"] for c in commands if c["reads_config"]],
            "precedence": ["command-line flag", "config file", "built-in default"],
            "keys": keys,
        },
        "defaults": {
            "provider": "claude_cli",
            "model": DEFAULT_MODEL,
            "models": dict(DEFAULT_MODELS),
            "effort": DEFAULT_EFFORT,
        },
        "providers": [
            {
                "name": p,
                "enabled": p not in DISABLED_PROVIDERS,
                "reason": DISABLED_PROVIDERS.get(p),
            }
            for p in _registered_providers()
        ],
        "known_models": sorted(KNOWN_MODELS),
        "effort_levels": list(EFFORT_LEVELS),
    }


@app.command()
def schema(as_json: JsonOpt = False) -> None:
    """Describe every command, option and config key. Makes no API calls.

    The CLI's own definitions, published: what a supervising program such as
    mnp-web (PRD 12.3) builds its forms from, so it never carries a
    hand-copied list of flags that drifts from the CLI it drives.
    """
    _begin("schema", as_json=as_json)
    doc = _describe_cli()
    if as_json:
        _print_json(doc)
        return
    _report_schema(doc)


@app.command()
def providers(as_json: JsonOpt = False) -> None:
    """Say which LLM backends can be used now, and what each bills. No API calls.

    Each backend is built as a run builds it — `claude_cli` finds its binary,
    `anthropic` imports the SDK and resolves its credentials — and nothing
    is sent. A run uses exactly one, chosen with --provider (claude_cli
    unless told otherwise). No secret, and no path to one, is printed.
    """
    _begin("providers", as_json=as_json)
    from mnp_story.providers.llm.readiness import DEFAULT_PROVIDER, describe_providers

    doc = {
        "schema_version": REPORT_SCHEMA,
        "default": DEFAULT_PROVIDER,
        "providers": describe_providers(),
    }
    if as_json:
        _print_json(doc)
        return
    from rich.markup import escape

    for entry in doc["providers"]:
        if not entry["enabled"]:
            state = "[dim]disabled[/]"
        else:
            state = "[green]ready[/]" if entry["ready"] else "[yellow]not ready[/]"
        default = " [dim](default)[/]" if entry["default"] else ""
        console.print(
            f"[bold]{escape(entry['name'])}[/]  {escape(entry['label'])}{default}  {state}"
        )
        console.print(f"    {escape(entry['detail'])}")
        if entry["bills"]:
            console.print(f"    [dim]bills[/] {escape(entry['bills'])}")
        if entry.get("credentials"):
            console.print(f"    [dim]credentials[/] {escape(entry['credentials'])}")


def _report_schema(doc: dict) -> None:
    """The facts `schema --json` carries, for a person (PRD 12.7).

    It used to print the commands and options alone, so a person reading it
    could not see which config keys exist, what each is an alias of, which
    command reads it, the defaults, the backends or the known models — all
    of which the payload carried. Every value is escaped: help text such as
    `[default: the run's setting]` is otherwise read as Rich markup and
    silently dropped.
    """
    from rich.markup import escape

    def dim(text: object) -> str:
        return f"[dim]{escape(str(text))}[/]"

    console.print(f"[bold]{escape(doc['program'])}[/] {escape(str(doc['version']))}\n")
    for command in doc["commands"]:
        reads = "  " + dim("reads --config") if command["reads_config"] else ""
        console.print(
            f"[bold]{escape(command['name'])}[/]  {dim(command['cost'])}{reads}  "
            f"{escape(command['help'])}"
        )
        for p in command["params"]:
            flags = ", ".join(p["flags"]) or p["name"]
            facts = [p["type"]]
            if p["choices"]:
                facts.append(" | ".join(map(str, p["choices"])))
            if p["default"] not in (None, "", False):
                facts.append(f"default {p['default']}")
            if p["required"]:
                facts.append("required")
            if p["multiple"]:
                facts.append("repeatable")
            if p.get("config_key"):
                negates = " (false sets this flag)" if p.get("config_negates") else ""
                facts.append(f"config {p['config_key']}{negates}")
            for name, why in (p.get("disabled_choices") or {}).items():
                facts.append(f"{name} disabled: {why}")
            console.print(f"    {escape(flags)}  " + "  ".join(dim(f) for f in facts))
            if p["help"]:
                console.print(f"        {escape(p['help'])}")
        console.print()

    config = doc["config"]
    console.print(
        f"[bold]config[/]  {escape(config['flag'])}, read by "
        f"{escape(', '.join(config['read_by']))}; precedence: "
        f"{escape(' > '.join(config['precedence']))}"
    )
    for key in config["keys"]:
        facts = []
        if key["flag"]:
            facts.append(f"sets {key['flag']}" + (" when false" if key["negates"] else ""))
        if key["alias_of"]:
            facts.append(f"alias of {key['alias_of']}")
        facts.append(
            f"read by {', '.join(key['read_by'])}" if key["read_by"] else "read by nothing"
        )
        if not key["honoured"]:
            facts.append("accepted but not read")
        console.print(f"    {escape(key['path'])}  " + "  ".join(dim(f) for f in facts))

    defaults = doc["defaults"]
    console.print(
        f"\n[bold]defaults[/]  provider {escape(defaults['provider'])} · model "
        f"{escape(defaults['model'])} · effort {escape(str(defaults['effort']))}"
    )
    console.print(
        "    " + dim(", ".join(f"{name} {model}" for name, model in defaults["models"].items()))
    )
    console.print("[bold]providers[/]")
    for provider in doc["providers"]:
        state = "enabled" if provider["enabled"] else f"disabled: {provider['reason']}"
        console.print(f"    {escape(provider['name'])}  {dim(state)}")
    console.print(f"[bold]known models[/]  {escape(', '.join(doc['known_models']))}")
    console.print(f"[bold]effort levels[/]  {escape(', '.join(doc['effort_levels']))}")


def main() -> None:
    try:
        app()
    except MnpError as exc:  # pragma: no cover - typer normally handles this
        from rich.markup import escape

        err.print(f"[bold red]{type(exc).__name__}[/]: {escape(_redacted(str(exc)))}")
        sys.exit(exit_code_for(exc))


if __name__ == "__main__":
    main()
