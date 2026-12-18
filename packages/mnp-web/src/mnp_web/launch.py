"""Starting a paid run from a browser. PRD 12.4, 12.6.

A form that starts an $80 job is a different object from a form that starts
a search. Before a job is recorded:

1. The request is checked against `schema --json` (`commands.build`), with a
   preset `--config` replaced by a pinned copy (`pinned`), so what is
   reviewed is what runs, however long the run waits for a slot.
2. It must be a run: a command that spends money. The free commands are
   answered synchronously and never become jobs.
3. No other active job may be writing the same bundle.
4. A command that has a pre-flight gets one: `generate --dry-run --json` runs
   every guard `generate` has — premise, collision, checkpoint, config,
   provider, protected names — for free, and prices the run; `outline
   --dry-run --json` does the same for an outline. A refusal there is a
   refusal here, in the CLI's words, before anything is spent. Steps 1-4 are
   `prepare`, which the review page (PRD 12.6) calls on its own to show the
   price before anyone is asked to confirm it.
5. A ceiling is required (`web.require_max_cost`). On the CLI an unbounded run
   is a defensible choice for someone watching; with the tab closed it is not.
6. Confirmation: required unless the priced run is at or under
   `web.confirm_above_usd`, and always when there is no price to compare —
   or when the pre-flight says a resume buys more than its run was
   confirmed for (`beyond_agreement`), which the CLI itself would ask.
   A confirmation carries the number it agreed to (`confirm_usd`, echoed from
   the 428), and one for less than the run now costs is asked again: a form
   whose options changed after the quote would otherwise start a run nobody
   was shown the price of. The price quoted is the end the CLI's own prompt
   quotes (`estimate.confirmation_uses`).
7. `--yes`, for a run the CLI would ask about (`cli_asks`: its pre-flight's
   `confirmation.required`, or a command with none). With nobody at a
   terminal the CLI spends nothing without it, and a child here never has a
   terminal, so this server's admission is the answer: the operator's
   confirmation, or — at or under `web.confirm_above_usd` — the standing one
   they configured. A resume within what its run agreed to, which the CLI
   does not ask about, gets none. Nothing else sets it.

Only then does `--log-json` go on and the job reach the supervisor — with
`--json` too for an `audit`, whose report (every chapter's contradictions
and notes) is written nowhere but its stdout (`REPORTS_ON_STDOUT`).

The same steps admit every paid command: `generate` and `outline` from the
New story form, `regen-chapter` and `audit` from the Story and Edit screens
(`routes.rework`), each priced by its own `--dry-run --json`.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from mnp_web import jobs
from mnp_web.checkpoints import CHECKPOINT, CheckpointView, read_view
from mnp_web.commands import (
    WEB_MANAGED,
    Built,
    RequestError,
    Roots,
    build,
    build_free,
    command_spec,
    has_param,
)
from mnp_web.forms import presets_dir
from mnp_web.jobs import Job
from mnp_web.library import link_out
from mnp_web.presets import pin
from mnp_web.runs import BundleHeld, Conflict, ProgramMissing, Supervisor, read_invocation
from mnp_web.settings import WebSettings
from mnp_web.storycli import StoryCLI, StoryCLIError

#: What a run request may not set: the streams, `--yes`, and `--dry-run` —
#: a dry run is a free command with its own route, not a job.
RUN_RESERVED = WEB_MANAGED | {"dry_run"}

#: Commands whose report exists only on stdout, under `--json`: an `audit`
#: writes nothing into the bundle, so what it found is kept in the run's
#: `stdout.log`, one JSON object, for the Run and Story screens to read.
REPORTS_ON_STDOUT = frozenset({"audit"})

#: The free text a run is handed that reaches a model's prompt and the files
#: it writes — a premise (`script.json`, `plan.json`), a regeneration's notes
#: (`quality_report.json`, the checkpoint) — and so is refused, before any
#: pre-flight, when it holds what looks like a secret (`prepare`).
SECRET_CHECKED = ("premise", "notes")

#: Options a resume keeps from the run it continues. `--resume` continues the
#: run in `--output`; pointing it somewhere else is a new run.
RESUME_FIXED = frozenset({"output", "bundle", "resume"})

#: How many runs, newest first, are read to find a run's successors.
HISTORY_LIMIT = 1000


def roots(settings: WebSettings) -> Roots:
    return Roots(settings.stories_root, settings.workspace)


def pinned(settings: WebSettings, options: dict) -> dict:
    """`options`, with a `config` that names a preset replaced by a pinned
    copy of it (`presets.pin`).

    Done in `prepare`, so the review's pre-flight, the confirmation's and the
    run all read the one file, and `argv.json` and every resume name it: a
    preset edited or deleted after the review — while the run waits in the
    queue, or after it stopped — changes nothing a run was confirmed with.
    Anything else is left for `commands.build` to check.
    """
    raw = options.get("config")
    if not isinstance(raw, str) or not raw:
        return options
    try:
        path = roots(settings).resolve("config", raw)
    except ValueError:
        return options
    directory = presets_dir(settings.workspace).resolve()
    if path.parent != directory or not path.is_file():
        return options
    return {**options, "config": str(pin(path, settings.workspace))}


def confirmation_usd(payload: dict | None) -> float | None:
    """The figure a confirmation must quote, from a CLI estimate payload."""
    estimate = (payload or {}).get("estimate") or {}
    end = estimate.get("confirmation_uses") or "high"
    usd = (estimate.get(end) or {}).get("usd")
    return float(usd) if isinstance(usd, (int, float)) and not isinstance(usd, bool) else None


def needs_confirmation(settings: WebSettings, usd: float | None) -> bool:
    if usd is None or settings.confirm_above_usd <= 0:
        return True
    return usd > settings.confirm_above_usd


def spent_before(payload: dict | None) -> float | None:
    """What the run's ceiling already counts before its first call, as the
    CLI's pre-flight reports it: `ceiling.spent_usd` — a resume's checkpoint
    spend, and 0 for a `regen-chapter` or `audit`, whose ceiling bounds only
    its own spend though its pre-flight describes the story's checkpoint —
    else `checkpoint.spent_usd`; None for a run that resumes nothing."""
    payload = payload or {}
    ceiling = payload.get("ceiling") if isinstance(payload.get("ceiling"), dict) else {}
    value = ceiling.get("spent_usd") if "spent_usd" in ceiling else None
    if value is None:
        value = (payload.get("checkpoint") or {}).get("spent_usd")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not value and payload.get("checkpoint") is None and payload.get("resume") is not True:
        return None
    return float(value)


def assumed_before(payload: dict | None) -> float:
    """What the run's ceiling already counts beside `spent_before`: the price
    the CLI assumed for its checkpoint's calls of unknown cost (a timeout),
    `ceiling.assumed_usd` — else `checkpoint.assumed_usd` when the pre-flight
    has no ceiling block. 0 from a CLI that reports neither, which counted no
    such price either."""
    payload = payload or {}
    ceiling = payload.get("ceiling") if isinstance(payload.get("ceiling"), dict) else {}
    if "spent_usd" in ceiling or "assumed_usd" in ceiling:
        value = ceiling.get("assumed_usd")
    else:
        value = (payload.get("checkpoint") or {}).get("assumed_usd")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return 0.0
    return float(value)


def counted_before(payload: dict | None) -> float | None:
    """Everything the ceiling counts before the run's first call: the spend
    reported and the price assumed for calls of unknown cost, as the CLI's
    projection adds them; None for a run that resumes nothing."""
    spent = spent_before(payload)
    if spent is None:
        return None
    return spent + assumed_before(payload)


def beyond_agreement(payload: dict | None) -> str | None:
    """Why a resume buys more than its run was confirmed for, when the CLI's
    pre-flight says it does (`confirmation.required` on a resume), else None.

    Such a resume is asked for at a terminal and refused without `--yes`
    anywhere else, so it always needs this server's confirmation, however
    cheap: the next part of a story bought a part at a time, the prose after
    an outline, the audit turned back on.
    """
    payload = payload or {}
    confirmation = payload.get("confirmation")
    if payload.get("resume") is not True or not isinstance(confirmation, dict):
        return None
    if confirmation.get("required") is not True:
        return None
    reason = confirmation.get("reason")
    return str(reason) if reason else "it buys more than its run was confirmed for"


def cli_asks(payload: dict | None) -> bool:
    """Whether the CLI asks before this run spends, by its own pre-flight
    (`confirmation.required`): every new paid run, and a resume beyond what
    its run agreed to. A command with no pre-flight is taken to ask. With no
    terminal the CLI refuses such a run without `--yes`, so an admitted one
    is given it (step 7)."""
    if payload is None:
        return True
    confirmation = payload.get("confirmation")
    if not isinstance(confirmation, dict):
        return True
    return confirmation.get("required") is not False


def effects(payload: dict | None) -> dict:
    """What a run does to the folder besides spending, as its pre-flight says:
    the files `--force` deletes, the files it writes over, the checkpoint it
    replaces and how many paid chapters that holds, how many chapters the
    checkpoint it continues holds, and — for a `regen-chapter` — the hand
    edits to its chapter that the new chapter replaces (`replaces_edits`) and
    the chapter it replaces, as its pre-flight fingerprints it
    (`chapter.fingerprint`): a review of a chapter another regeneration has
    since replaced is of a chapter that is gone, and is reviewed again."""
    payload = payload or {}
    checkpoint = payload.get("checkpoint")
    held = checkpoint.get("chapters_written") if isinstance(checkpoint, dict) else None
    chapter = payload.get("chapter")
    replaced = chapter.get("fingerprint") if isinstance(chapter, dict) else None

    def count(value: object) -> int:
        return int(value) if isinstance(value, int) and not isinstance(value, bool) else 0

    return {
        "removes": sorted(str(p) for p in payload.get("removes") or []),
        "replaces": sorted(str(p) for p in payload.get("replaces") or []),
        "checkpoint_replaced": payload.get("checkpoint_replaced") is True,
        "checkpoint_replaced_chapters": count(payload.get("checkpoint_replaced_chapters")),
        "chapters_written": count(held) if held is not None else None,
        "replaces_edits": sorted(str(c) for c in payload.get("replaces_edits") or []),
        "chapter": replaced if isinstance(replaced, str) and replaced else None,
    }


def effects_digest(payload: dict | None) -> str | None:
    """A short fingerprint of `effects`, for a confirmation to carry; None
    for a command with no pre-flight."""
    if payload is None:
        return None
    text = json.dumps(effects(payload), sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def destructive(payload: dict | None) -> bool:
    """Whether the run deletes files, replaces a checkpoint, or replaces
    hand edits (a `regen-chapter` of a chapter edited since its stamp)."""
    facts = effects(payload)
    return (
        bool(facts["removes"]) or facts["checkpoint_replaced"] or bool(facts["replaces_edits"])
    )


def effects_changed(before: dict | None, after: dict | None) -> list[str]:
    """What a run does now that it did not when `before` was shown, in words."""
    was, now = effects(before), effects(after)
    said: list[str] = []
    gone = [p for p in now["removes"] if p not in was["removes"]]
    if gone:
        said.append(f"it now deletes {len(gone)} more file(s) the previous story left")
    over = [p for p in now["replaces"] if p not in was["replaces"]]
    if over:
        said.append(f"it now writes over {len(over)} more file(s)")
    if now["checkpoint_replaced"] and not was["checkpoint_replaced"]:
        said.append("it now replaces a checkpoint that has appeared in its folder")
    if now["checkpoint_replaced_chapters"] != was["checkpoint_replaced_chapters"]:
        said.append(
            f"the checkpoint it replaces now holds {now['checkpoint_replaced_chapters']} "
            "paid chapter(s)"
        )
    if now["chapters_written"] != was["chapters_written"]:
        said.append(
            f"the checkpoint it continues now holds {now['chapters_written']} chapter(s)"
        )
    edits = [c for c in now["replaces_edits"] if c not in was["replaces_edits"]]
    if edits:
        said.append(
            f"{', '.join(edits)} has been edited by hand since, and the new chapter "
            "would replace those edits"
        )
    if now["chapter"] != was["chapter"]:
        said.append(
            "the chapter it would write again has changed since it was shown — another "
            "regeneration replaced it, or it was edited — so the page described a chapter "
            "that is gone"
        )
    return said or ["what it does to its folder is no longer what was shown"]


def _effect_words(payload: dict | None) -> list[str]:
    facts = effects(payload)
    said = []
    if facts["removes"]:
        said.append(
            f"--force deletes {len(facts['removes'])} file(s) the previous story left "
            "once the new story is written"
        )
    if facts["checkpoint_replaced"]:
        held = facts["checkpoint_replaced_chapters"]
        said.append(
            "it replaces the checkpoint in its folder"
            + (f", which holds {held} paid chapter(s)" if held else "")
        )
    if facts["replaces_edits"]:
        said.append(
            f"it replaces the hand edits to {', '.join(facts['replaces_edits'])} with the "
            "new chapter"
        )
    return said or ["it writes over files already in its folder"]


def _starting_over(run_id: str, payload: dict | None) -> str:
    """The 428's opening for a `/resume` that has nothing to resume."""
    replaced = effects(payload)["checkpoint_replaced"]
    return (
        f"run {run_id} left no checkpoint to continue, so this is not a resume: it "
        "starts the story over from the beginning at the full price"
        + (", and replaces the checkpoint now in its folder" if replaced else "")
        + ". "
    )


def confirmed_for(usd: float | None, confirm: bool, confirm_usd: float | None) -> bool:
    """Whether a confirmation covers this price.

    A priced run needs the figure the operator was shown, at or above what
    it costs now. An unpriced one (a command with no pre-flight) has no figure to
    carry, so the confirmation is the flag alone — bounded by the ceiling
    that every browser-started run must name.
    """
    if not confirm:
        return False
    if usd is None:
        return True
    return confirm_usd is not None and round(usd, 2) <= round(confirm_usd, 2)


def policy(settings: WebSettings, payload: dict | None) -> dict:
    """What the web adds to a priced answer: the ceiling it suggests, and
    whether starting this run will need a confirmation.

    On a resume the CLI prices only what is left (`estimate.scope.
    remaining_only`) while its ceiling counts the checkpoint's spend too, so
    the suggestion is that spend plus the remaining high end and its margin:
    the remaining price alone was a ceiling the checkpoint had already
    spent, which stopped the resume before its first chapter. The spend
    includes the price the CLI assumed for calls of unknown cost
    (`assumed_before`), which its ceiling counts too: left out, the
    suggestion was one the CLI's own projection called "over".
    """
    usd = confirmation_usd(payload)
    spent = spent_before(payload) or 0.0
    assumed = assumed_before(payload) if spent_before(payload) is not None else 0.0
    beyond = beyond_agreement(payload)
    return {
        "require_max_cost": settings.require_max_cost,
        "max_cost_margin": settings.max_cost_margin,
        "suggested_max_cost": (
            round(spent + assumed + usd * (1 + settings.max_cost_margin), 2)
            if usd is not None
            else None
        ),
        "confirm_above_usd": settings.confirm_above_usd,
        "confirmation_usd": usd,
        #: Already spent by the checkpoint a resume continues, which the
        #: ceiling counts; 0 for a new run.
        "spent_usd": spent,
        #: And the price the CLI assumed for its calls of unknown cost, which
        #: the ceiling counts beside it; 0 for a new run.
        "assumed_usd": assumed,
        #: The two together: what the ceiling counts before the first call.
        "counted_usd": round(spent + assumed, 4),
        #: Why the CLI itself will want this resume confirmed, or None.
        "beyond_agreement": beyond,
        "confirmation_required": needs_confirmation(settings, usd) or beyond is not None,
    }


@dataclass(frozen=True)
class Prepared:
    """A run checked and pre-flighted, not yet started: what a review shows."""

    command: str
    #: The request as given, but for a preset `config`, which is replaced by
    #: its pinned copy (`pinned`): what a review keeps and confirms.
    options: dict
    base: Built
    #: The CLI's dry-run payload, or None for a command without one (an
    #: older mnp-story's `audit`, which had no `--dry-run`).
    preflight: dict | None
    #: The figure a confirmation must quote, or None when unpriced.
    usd: float | None
    #: `policy(settings, preflight)`.
    policy: dict


def prepare(
    *,
    settings: WebSettings,
    cli: StoryCLI,
    supervisor: Supervisor,
    command: str,
    options: dict,
) -> Prepared:
    """Steps 1-4: validate, refuse what is not a run, check for a clash, and
    pre-flight. Starts nothing; raises `RequestError` or `StoryCLIError`."""
    schema = cli.schema()
    where = roots(settings)
    spec = command_spec(schema, command)
    options = pinned(settings, options)
    base = build(schema, command, options, roots=where, reserved=RUN_RESERVED)
    if not base.paid:
        raise RequestError(
            "NotARun",
            f"{command} is free and is answered directly, not run as a job: "
            "use the /api routes",
        )
    # Before any pre-flight: text shaped like a secret, which the run would
    # send to a model and write into the bundle and the checkpoint while
    # every page showed it redacted — the Edit screen's rule for what it
    # writes, held to every free text a run is handed.
    for name in SECRET_CHECKED:
        text = base.options.get(name)
        if isinstance(text, str) and text and supervisor.redactor.redact(text) != text:
            raise RequestError(
                "LooksLikeASecret",
                f"the {name} holds what looks like a secret — an API key, a token or a "
                "password — which mnp-story would send to the model and write into the "
                "bundle and its checkpoint. Take it out; nothing was priced or started.",
            )
    # Where the CLI would otherwise choose: its default bundle directory is
    # relative to the server's own working directory, which need not be under
    # the stories root, and a run with no bundle cannot be kept from sharing
    # one with another run.
    if has_param(spec, "output") and base.bundle is None:
        raise RequestError(
            "OutputRequired",
            f"{command} started from the browser needs output: a directory under "
            f"the stories root ({settings.stories_root})",
        )
    if base.bundle is not None:
        clash = supervisor.conflict(base.bundle)
        if clash is not None:
            raise _busy(clash)
        # Nor through a link out of the stories root: a run reads, and most
        # write, every part's files and `.work/` — through whatever they
        # point at (the rule `validate` and `show` are held to).
        linked = link_out(settings.stories_root, base.bundle) if base.bundle.is_dir() else None
        if linked is not None:
            raise RequestError(
                "LinkedOut",
                f"{linked} in {base.bundle.name} is a link out of the stories root, and "
                f"mnp-story {command} would read or write through it, so it is not started",
                status=409,
            )

    preflight = None
    if has_param(spec, "dry_run") and "free under --dry-run" in base.cost:
        dry = build_free(
            schema,
            command,
            base.options,
            roots=where,
            reserved=RUN_RESERVED,
            managed={"dry_run": True, "as_json": True},
        )
        preflight = cli.run(dry.args).payload
        # Who is writing the story now, as the dry run reports it (`lock`).
        refuse_foreign_writer(preflight, supervisor)
    return Prepared(
        command=command,
        options=options,
        base=base,
        preflight=preflight,
        usd=confirmation_usd(preflight),
        policy=policy(settings, preflight),
    )


def start_run(
    *,
    settings: WebSettings,
    cli: StoryCLI,
    supervisor: Supervisor,
    command: str,
    options: dict,
    confirm: bool,
    confirm_usd: float | None = None,
    resumes_run_id: str | None = None,
    confirm_effects: str | None = None,
    starts_over_for: str | None = None,
) -> Job:
    """Validate, pre-flight, check the ceiling and the confirmation, submit.

    The pre-flight runs again here even after a review showed one: the price
    confirmed is checked against what the run costs now, not what it cost
    when the page was drawn — and so is what it does to its folder
    (`effects`). A confirmation carries the `effects_digest` of what it was
    shown (`confirm_effects`); if the folder has changed since — a finished
    story or a checkpoint of paid chapters written there while a review sat
    open — the run is not started on it (428 `EffectsChanged`, carrying the
    new facts). A run that deletes files or replaces a checkpoint needs
    that digest even from a client that saw no review.

    `starts_over_for` names the run whose resume this is, when there was
    nothing to resume: the 428 then says it buys the story again.
    """
    prepared = prepare(
        settings=settings, cli=cli, supervisor=supervisor, command=command, options=options
    )
    schema = cli.schema()
    where = roots(settings)
    spec = command_spec(schema, command)
    base, preflight, usd = prepared.base, prepared.preflight, prepared.usd
    suggested = prepared.policy["suggested_max_cost"]

    if settings.require_max_cost:
        if not has_param(spec, "max_cost"):
            raise RequestError(
                "NoCeiling",
                f"{command} takes no --max-cost, and this server requires a ceiling "
                "on every paid run (web.require_max_cost)",
            )
        ceiling = base.options.get("max_cost")
        if not isinstance(ceiling, (int, float)) or ceiling <= 0:
            raise RequestError(
                "MaxCostRequired",
                "a run started from the browser needs max_cost, a USD ceiling above 0"
                + (f"; ${suggested:.2f} is the estimate plus margin" if suggested else ""),
                suggested_max_cost=suggested,
            )

    if prepared.policy["confirmation_required"] and not confirmed_for(
        usd, confirm, confirm_usd
    ):
        if usd is None:
            detail = (
                f"{command} will spend an amount the CLI cannot price. "
                "Send it again with confirm: true to start it."
            )
        else:
            detail = (
                f"{command} will spend up to ${usd:.2f}. Send it again with "
                f"confirm: true and confirm_usd: {usd} to start it."
            )
            if confirm and confirm_usd is not None:
                detail = f"the confirmation was for ${confirm_usd:.2f}; " + detail
        beyond = prepared.policy.get("beyond_agreement")
        if beyond:
            # Whatever this server's threshold: the CLI asks for it itself,
            # and refuses it unattended without --yes.
            detail = (
                f"this resume buys more than its run was confirmed for ({beyond}), "
                "so it needs its own confirmation: " + detail
            )
        if destructive(preflight):
            detail += (
                f" It also changes its folder ({'; '.join(_effect_words(preflight))}): "
                f"send confirm_effects: {effects_digest(preflight)!r} to say so."
            )
        if starts_over_for:
            detail = _starting_over(starts_over_for, preflight) + detail
        raise RequestError(
            "ConfirmationRequired",
            detail,
            status=428,
            confirmation_usd=usd,
            suggested_max_cost=suggested,
            preflight=preflight,
            effects=effects(preflight),
            effects_digest=effects_digest(preflight),
        )

    # What it does to the folder, against what was shown. After the price,
    # so one answer carries both figures a client has to echo.
    digest = effects_digest(preflight)
    checked = preflight is not None and (confirm_effects is not None or destructive(preflight))
    if checked and confirm_effects != digest:
        if confirm_effects is None:
            detail = (
                f"{command} changes its folder: {'; '.join(_effect_words(preflight))}. "
                f"Send it again with confirm_effects: {digest!r} to start it."
            )
            error = "EffectsUnconfirmed"
        else:
            detail = (
                f"{command} would not do what was confirmed: the folder changed since "
                f"({'; '.join(_effect_words(preflight))}). Nothing was started; read "
                f"it again, and send confirm_effects: {digest!r} to start it."
            )
            error = "EffectsChanged"
        raise RequestError(
            error,
            detail,
            status=428,
            confirmation_usd=usd,
            suggested_max_cost=suggested,
            preflight=preflight,
            effects=effects(preflight),
            effects_digest=digest,
        )

    managed = {"log_json": True}
    # Only where the CLI would ask (step 7). The operator's confirmation
    # admits the run; it never becomes --yes for a resume within what its
    # run agreed to, which the CLI does not ask about, so the CLI's own
    # agreement stays the bound on what that resume buys.
    if cli_asks(preflight):
        managed["yes"] = True
    if command in REPORTS_ON_STDOUT:
        managed["as_json"] = True
    final = build(
        schema, command, base.options, roots=where, reserved=RUN_RESERVED, managed=managed
    )
    request = {
        "command": command,
        "options": base.options,
        "confirmed": confirm,
        "confirmation_usd": usd,
        "confirmed_usd": confirm_usd if confirm else None,
    }
    try:
        return supervisor.submit(
            command,
            final.args,
            bundle=final.bundle,
            request=request,
            resumes_run_id=resumes_run_id,
        )
    except Conflict as exc:
        raise _busy(exc.job) from exc
    except BundleHeld as exc:
        # The Edit screen is saving a scene or validating this story: a
        # matter of a moment, and nothing has been started or spent.
        raise RequestError("BundleBusy", str(exc), status=409) from exc
    except ProgramMissing as exc:
        raise RequestError("ProgramMissing", str(exc), status=503) from exc


#: What a run that ended without finishing its work is offered.
#: `--resume`, from the checkpoint it left.
RESUME = "resume"
#: The same request again, from the beginning: there is nothing to continue —
#: it never started, or it ended before its first checkpoint.
AGAIN = "again"


#: How a caller gives the checkpoint view of a folder (`checkpoints.for_folder`).
ViewOf = Callable[[Path], CheckpointView]


def has_checkpoint(job: Job, view: CheckpointView | None) -> bool:
    """Whether `job`'s bundle holds a checkpoint that `--resume` would continue
    as this run's: one it wrote, or — for a run that was itself a resume —
    the one it was continuing. `view` is that folder's checkpoint view.

    A new run's first checkpoint comes after its first paid pass, and until
    then the folder may still hold an older run's, which this run would have
    replaced at that first save: resuming "this" run would continue that
    older one. So a checkpoint saved before a new run started is not its
    own — by when the checkpoint says it was saved (`updated_at`, written in
    it), never the file's time, which a copy resets.

    When mnp-story could not be asked, or the checkpoint does not say when it
    was saved, a checkpoint that is there is taken as the run's: offered as a
    resume, whose free pre-flight says what it continues before anything is
    spent — never as a start from the beginning, which would replace it.
    """
    if not job.bundle or not job.started:
        return False
    if view is None or not view.answered:
        return (Path(job.bundle) / CHECKPOINT).is_file()
    if not view.exists:
        return False
    if _is_resume(job):
        return True
    saved = view.updated_at
    started = _epoch(job.started_at)
    if saved is None or started is None:
        return True
    return saved.timestamp() >= started


def superseded_by(job: Job, newest_first: Sequence[Job]) -> Job | None:
    """The latest run after `job` on the same bundle that has started or is
    still to run, or None.

    `--resume` continues whatever checkpoint the folder holds now, so once a
    later run has written to it — a resume that went on to finish the story,
    a fresh run over it, an outline run (which checkpoints too) — resuming
    `job` would continue that run, not this one: offered here, a finished
    story was quoted and confirmable as the whole story again. What remains
    is offered from the latest run. `newest_first` is the index's order
    (`JobIndex.list`); every run before `job` in it is later than `job`.

    Only a run that can replace or continue the checkpoint counts
    (`PLANNING_COMMANDS`). A `regen-chapter` on the story's folder, or an
    `audit` on a single video's, leaves what `--resume` would buy as it was
    and offers no continuation of its own: counted, it hid a stopped run's
    Resume, or a `--through-part` story's Buy part N, on the Run screen and
    made the API's resume a 409.
    """
    if not job.bundle:
        return None
    mine = _norm(job.bundle)
    for other in newest_first:
        if other.run_id == job.run_id:
            return None
        if (
            other.command in PLANNING_COMMANDS
            and other.bundle
            and _norm(other.bundle) == mine
            and (other.is_active or other.started)
        ):
            return other
    return None


#: The commands whose request says how a story was planned, and the only
#: ones that replace or continue a folder's checkpoint (`superseded_by`).
PLANNING_COMMANDS = ("outline", "generate")


def planned_by(folder: Path | str, newest_first: Sequence[Job]) -> Job | None:
    """The latest run on `folder` that started and has ended, of a command
    that plans a story (`outline`, `generate`), or None: whose request a
    continuation of the folder — the prose of an outline, the next part of a
    story — is filled in from. A run started in a shell has none, and the
    folder's own files are all there is.
    """
    mine = _norm(str(folder))
    for job in newest_first:
        if not job.bundle or _norm(job.bundle) != mine:
            continue
        if job.is_active:
            return None
        if job.started and job.command in PLANNING_COMMANDS:
            return job
    return None


def resume_offer(
    job: Job,
    schema: dict | None,
    *,
    newest_first: Sequence[Job] = (),
    view_of: ViewOf | None = None,
) -> str | None:
    """What the UI offers for this job: `RESUME`, `AGAIN`, or None.

    Offered for a run that ended without finishing its work — interrupted,
    stopped, or failed before `run.finish` — never taken. A resume only
    where one can start: a checkpoint this run can continue (`has_checkpoint`,
    from the folder's checkpoint view, which `view_of` gives). A run that
    left none (it never started, or stopped or failed before its first
    checkpoint) is offered as itself again, since the CLI refuses a
    `--resume` with nothing to resume. Nothing for a run a later run on the
    same bundle has superseded (`superseded_by`).
    """
    if job.status not in (jobs.INTERRUPTED, jobs.STOPPED, jobs.FAILED):
        return None
    if job.verdict is not None or schema is None:
        return None
    try:
        spec = command_spec(schema, job.command)
    except RequestError:
        return None
    if superseded_by(job, newest_first) is not None:
        return None
    if not job.started:
        return AGAIN
    if not has_param(spec, "resume"):
        # An outline cannot be resumed, but it can be run again: stopped
        # during its arc outline or failed in its blueprint, its Run screen
        # offered nothing at all, and the Library steered its folder into a
        # full-story resume. (Its blueprint, when the checkpoint holds one,
        # is continued by buying the prose, offered beside this.)
        return AGAIN if job.command == "outline" else None
    # Asked only where there is a checkpoint to read: with none there is
    # nothing to resume, and no process need say so.
    view = None
    if view_of is not None and job.bundle and (Path(job.bundle) / CHECKPOINT).is_file():
        view = view_of(Path(job.bundle))
    return RESUME if has_checkpoint(job, view) else AGAIN


def resumable(
    job: Job,
    schema: dict | None,
    *,
    newest_first: Sequence[Job] = (),
    view_of: ViewOf | None = None,
) -> bool:
    """Whether the UI offers anything for this job (`resume_offer`)."""
    return resume_offer(job, schema, newest_first=newest_first, view_of=view_of) is not None


def views_of(cli: StoryCLI, settings: WebSettings) -> ViewOf:
    """`view_of` for `resume_offer`: the folder's checkpoint view, asked of
    mnp-story (cached)."""
    where = roots(settings)
    return lambda folder: read_view(cli, where, folder)


def resume_run(
    *,
    settings: WebSettings,
    cli: StoryCLI,
    supervisor: Supervisor,
    job: Job,
    overrides: dict,
    confirm: bool,
    confirm_usd: float | None = None,
    again: bool = False,
    confirm_effects: str | None = None,
) -> Job:
    """A NEW job that continues `job`: the same request, plus `--resume`.

    Never automatic: this is the button the operator presses, and it needs
    the same confirmation as any other paid run. `overrides` may change any
    option but the ones that say which run this is — raising `max_cost` is
    the usual one, after a run stopped at its ceiling.

    A run that left nothing to resume (`AGAIN`) is started over only when
    asked for by name (`again`): otherwise `POST /api/runs/{id}/resume`
    bought a whole new story at full price under the name "resume" — the
    purchase the CLI refuses a `--resume` for — and a script that recovers
    stopped runs by echoing the 428's price would never notice. 409
    `NothingToResume` says what to send instead.
    """
    options = resume_options(cli, job, overrides, supervisor=supervisor)
    starts_over = options.get("resume") is not True
    if starts_over and not again:
        raise RequestError(
            "NothingToResume",
            f"run {job.run_id} ({job.command}, {job.status}) left no checkpoint to "
            "continue, so there is nothing to resume: starting it again buys the "
            "story from the beginning at the full price. Send again: true to start "
            "it over, or POST /api/runs for a new run.",
            status=409,
            offer=AGAIN,
            options=options,
        )
    return start_run(
        settings=settings,
        cli=cli,
        supervisor=supervisor,
        command=job.command,
        options=options,
        confirm=confirm,
        confirm_usd=confirm_usd,
        resumes_run_id=job.run_id,
        confirm_effects=confirm_effects,
        starts_over_for=job.run_id if starts_over else None,
    )


def resume_options(cli: StoryCLI, job: Job, overrides: dict, *, supervisor: Supervisor) -> dict:
    """The request that continues `job`: its own options, `overrides`, and
    `--resume` when it left a checkpoint to continue (`resume_offer`). What
    the resume review pre-flights and what `resume_run` starts are built
    here, so they cannot differ.

    A run that left no checkpoint is its own request again, from the
    beginning: one that never started exactly as asked, and one that ended
    before its first checkpoint without `--resume`, which the CLI would
    refuse with nothing to resume.
    """
    if job.is_active:
        raise RequestError("StillRunning", f"run {job.run_id} is {job.status}", status=409)
    schema = cli.schema()
    newest_first = supervisor.index.list(limit=HISTORY_LIMIT)
    offer = resume_offer(
        job, schema, newest_first=newest_first, view_of=views_of(cli, supervisor.settings)
    )
    if offer is None:
        later = superseded_by(job, newest_first)
        raise RequestError(
            "NotResumable",
            (
                f"run {job.run_id} has been superseded: run {later.run_id} "
                f"({later.status}) has run on {job.bundle} since, so anything left "
                f"to do is offered from run {later.run_id}"
                if later is not None
                else f"run {job.run_id} ({job.command}, {job.status}) has nothing to resume"
            ),
            status=409,
            superseded_by=later.run_id if later is not None else None,
        )
    record = read_invocation(job)
    if record is None or not isinstance(record.get("request"), dict):
        raise RequestError(
            "InvocationMissing",
            f"{job.argv_path} is missing or unreadable, so there is no request to resume",
            status=410,
        )
    fixed = sorted(RESUME_FIXED & set(overrides))
    if fixed:
        raise RequestError(
            "InvalidRequest",
            f"a resume continues the same run; it cannot change {', '.join(fixed)}",
        )
    options = {**record["request"].get("options", {}), **overrides}
    if offer == RESUME:
        options["resume"] = True
    elif job.started:
        # Asked as a resume of a checkpoint that is gone: from the beginning.
        options.pop("resume", None)
    return options


def _is_resume(job: Job) -> bool:
    """Whether `job` was itself started as a `--resume`. Not whether it has
    `resumes_run_id`: a run started again from the beginning has that too."""
    record = read_invocation(job) or {}
    options = (record.get("request") or {}).get("options") or {}
    return options.get("resume") is True


def _epoch(stamp: str | None) -> float | None:
    """A job timestamp (`jobs.utc_now`) as seconds since the epoch."""
    if not stamp:
        return None
    try:
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
    except ValueError:
        return None


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def refuse_foreign_writer(preflight: dict | None, supervisor: Supervisor) -> None:
    """Refuse a run on a story another writer holds, by the writer lock's
    report in the dry run (`lock`: `mnp_core.infra.lock.probe`, which the
    CLI's pre-flight carries) — asked of the CLI, never guessed here.

    `supervisor.conflict` sees only this server's jobs. A `generate` in a
    terminal, or a run another server started, holds the lock too, and a
    second run on its folder would write its checkpoint over the first's and
    hold its own ceiling against the same spend; the child would be refused
    at its start (`StoryLocked`, exit 2), so it is refused here instead,
    before a review offers it. A holder that is one of this server's own
    jobs is that job's clash; this server itself (the Edit screen saving)
    is `submit`'s `BundleHeld`. A pre-flight with no `lock` (an older
    mnp-story) refuses nothing."""
    lock = preflight.get("lock") if isinstance(preflight, dict) else None
    if not isinstance(lock, dict) or lock.get("held") is not True:
        return
    pid = lock.get("pid")
    if pid is not None and pid == os.getpid():
        return
    for job in supervisor.index.active():
        if pid is not None and job.pid == pid:
            raise _busy(job)
    who = str(lock.get("command") or "another process")
    facts = [
        f"pid {pid}" if pid is not None else "",
        f"since {lock['since']}" if lock.get("since") else "",
    ]
    shown = ", ".join(f for f in facts if f)
    raise RequestError(
        "StoryLocked",
        f"{who}{f' ({shown})' if shown else ''} is writing this story now, outside this "
        "server — one writer per story folder, so a second is not started and nothing "
        "was spent. Wait for it to finish, or stop it, and try again.",
        status=409,
        lock=lock,
    )


def _busy(job: Job) -> RequestError:
    return RequestError(
        "BundleBusy",
        f"run {job.run_id} is {job.status} on {job.bundle}; one run per bundle at a time",
        status=409,
        run_id=job.run_id,
    )


def safe_schema(cli: StoryCLI) -> dict | None:
    """The schema, or None when mnp-story cannot answer (NFR20)."""
    try:
        return cli.schema()
    except StoryCLIError:
        return None


__all__ = [
    "AGAIN",
    "HISTORY_LIMIT",
    "PLANNING_COMMANDS",
    "REPORTS_ON_STDOUT",
    "RESUME",
    "RUN_RESERVED",
    "Prepared",
    "ViewOf",
    "assumed_before",
    "beyond_agreement",
    "cli_asks",
    "confirmation_usd",
    "confirmed_for",
    "counted_before",
    "destructive",
    "effects",
    "effects_changed",
    "effects_digest",
    "has_checkpoint",
    "needs_confirmation",
    "pinned",
    "planned_by",
    "policy",
    "prepare",
    "resumable",
    "resume_offer",
    "resume_options",
    "resume_run",
    "safe_schema",
    "spent_before",
    "start_run",
    "superseded_by",
    "views_of",
]
