"""New story, review and confirm. PRD 12.5 "New story", 12.6.

    GET  /new               the form, generated from `schema --json`
    POST /new               the same page again: "Estimate" or a mode switch
                            without JavaScript
    POST /new/estimate      the live estimate partial (HTMX), or the page
    POST /new/review        pre-flight the run, record a review, redirect
    GET  /review/{token}    the review: plan, price, checks, what it writes,
                            the ceiling, and the confirmation that states it
    POST /review/{token}    confirm: spend the token, start the run, redirect

Nothing is spent before `POST /review/{token}` with the confirmation ticked,
and that token is spent before the run is started, so no reload, Back or
double click can start a second one (`reviews`). The run is started by
`launch.start_run` — the same function `POST /api/runs` calls, which re-runs
the pre-flight and refuses a confirmation for less than the run now costs —
because a plain HTML form cannot send the JSON that route takes. There is no
web equivalent of `--yes`: the one path to it is this confirmation, and only
for a run the CLI would ask about (`launch.cli_asks`) — a resume within what
its run agreed to is confirmed here and started without it.

A folder `generate --resume` can continue (`StoryInfo.continuation`, from
`show --what checkpoint`) is continued through this same form, with its
folder fixed (`resume_of`): an unfinished run (`/new?resume=<folder>`), the
prose of an outline or the next part of a story bought a part at a time
(`/new?from=<folder>[&part=N|all]`). The form is filled in with the
checkpoint's own `resume_flags` — exactly the `generate` options its run's
identity records, so a run started in a shell resumes with the settings it
was started with — and, when this server started the run that planned the
folder (`launch.planned_by`), whatever else that run was given (a preset,
the provider, the timeout). mnp-story checks them against the checkpoint
before it spends anything. Its live estimate is then the resume's own
pre-flight, the price of only what is left.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from mnp_web import checkpoints, forms
from mnp_web.backends import of as backend_of
from mnp_web.backends import of_config as backend_of_config
from mnp_web.backends import statuses as backend_statuses
from mnp_web.commands import RequestError, build, build_free
from mnp_web.jobs import Job
from mnp_web.launch import (
    HISTORY_LIMIT,
    RUN_RESERVED,
    Prepared,
    assumed_before,
    cli_asks,
    counted_before,
    effects_changed,
    effects_digest,
    planned_by,
    policy,
    prepare,
    roots,
    safe_schema,
    spent_before,
    start_run,
)
from mnp_web.library import (
    BIBLE,
    BUNDLE,
    NEXT_PART,
    OUTLINE_ONLY,
    PROSE,
    RESUME,
    StoryInfo,
    looks_like_story,
    resolve_story_path,
    tidy,
)
from mnp_web.presets import pinned_preset
from mnp_web.reviews import Review, Reviews
from mnp_web.routes.runs import supervisor_of
from mnp_web.runs import read_invocation
from mnp_web.storycli import StoryCLI, StoryCLIError

router = APIRouter()

_TRUE = ("on", "true", "1", "yes")

#: What each mode is for, under the switch.
MODE_NOTES = {
    "outline": (
        "Writes the blueprint, its originality audit and the arc outline — the "
        "shape of the whole story — for you to read before buying any prose."
    ),
    "generate": (
        "Writes the blueprint, the arc outline and every chapter, through the quality "
        "gates. To write the prose of an outline you have reviewed, use Buy the prose "
        "on its Library row or Story screen instead: that continues the outline's "
        "checkpoint and keeps the blueprint and outline you read."
    ),
}

#: What a continuation does not take from the request of the run that
#: planned the folder: which folder and which run are fixed; the ceiling is
#: the review's, suggested from the price of what is left; `--force` is a
#: new story's; the rest the web sets itself.
_NOT_CARRIED = frozenset(
    {"output", "resume", "max_cost", "force", "through_part", "dry_run", "yes"}
    | {"as_json", "log_json"}
)
#: And from an outline's request: its timeout was for the two outline calls,
#: and its audit model the blueprint's originality audit, where a full story's
#: is the chapters'.
_NOT_CARRIED_FROM_OUTLINE = _NOT_CARRIED | {"timeout", "audit_model"}


# -- helpers --------------------------------------------------------------------------


async def form_data(request: Request) -> dict[str, str]:
    """The posted form, one value per name (the last, as a browser sends it)."""
    form = await request.form()
    return {k: v for k, v in form.multi_items() if isinstance(v, str)}


def _presets(request: Request) -> Path:
    return forms.presets_dir(request.app.state.settings.workspace)


def _page(
    request: Request,
    schema: dict | None,
    command: str,
    values: dict,
    *,
    problems: list[str] = (),
    estimate: dict | None = None,
    from_story=None,
    instead: dict | None = None,
    status: int = 200,
) -> HTMLResponse:
    state = request.app.state
    settings = state.settings
    form = (
        forms.build_form(schema, command, presets=forms.list_presets(_presets(request)))
        if schema
        else None
    )
    # Kept open when anything in it is set, so a value is never hidden.
    advanced = bool(form) and any(
        str(values.get(f.name, "")).strip() for g in form.groups for f in g.fields
    )
    resuming = _resuming(request, str(values.get("resume_of") or ""))
    planned = _planned(request, resuming) if resuming is not None else None
    return state.templates.TemplateResponse(
        request,
        "new.html",
        {
            **(
                backend_context(request, schema, form, values, planned=planned)
                if form is not None and form.backend is not None
                else {}
            ),
            "nav_here": "new",
            "settings": settings,
            "form": form,
            "modes": forms.MODES,
            "mode_notes": MODE_NOTES,
            "values": values,
            "problems": list(problems),
            "instead": instead,
            "estimate": estimate,
            "from_story": from_story,
            "resuming": resuming,
            # Where its settings came from, and what could not be carried.
            "planned": planned,
            "advanced_open": advanced,
            "suggestion": values.get("output_suggested")
            or forms.suggest_folder(values.get("premise", ""), settings.stories_root),
        },
        status_code=status,
    )


def _no_cli(request: Request) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request,
        "message.html",
        {
            "nav_here": "new",
            "title": "mnp-story is not available",
            "lines": [
                "A story is started through mnp-story, and this server cannot run it: it is "
                "not installed beside this server or on PATH, or it did not answer "
                "`schema --json`.",
                "The Library and Story screens still work without it.",
            ],
        },
        status_code=503,
    )


def _submitted(request: Request, schema: dict, data: dict) -> forms.Submitted:
    settings = request.app.state.settings
    submitted = forms.read_form(
        schema, data, presets_dir=_presets(request), stories_root=settings.stories_root
    )
    _settle_backend(request, schema, submitted)
    # The CLI's "0 = unlimited" is not on offer here: said on the form rather
    # than quietly replaced by the suggestion on the review.
    raw = submitted.options.get("max_cost")
    if settings.require_max_cost and isinstance(raw, str):
        try:
            number: float | None = float(raw)
        except ValueError:
            number = None  # not a number: `commands.build` says so in its words
        if number is not None and not number > 0:
            submitted.problems.append(
                f"max_cost {raw!r}: this server requires a ceiling above 0 on every run; "
                "leave it empty and the review suggests one"
            )
    return submitted


# -- the backend ------------------------------------------------------------------------


def backend_choice(
    request: Request,
    schema: dict,
    form: forms.Form,
    values: dict,
    *,
    preset_says: str | None = None,
) -> tuple[str, bool, str]:
    """The backend the form checks, whether the page chose it on its own,
    and why that one when the operator did not.

    The operator's choice wins: a posted backend that differs from the one
    the page pre-selected (`forms.BACKEND_AUTO`), or one filled in from the
    run a continuation continues (`_resume_values`, which posts no
    pre-selection). Otherwise the page picks: the backend the chosen preset
    resolves to, as mnp-story reads it (`backends.of_config` — never parsed
    here; `preset_says` when a pre-flight given that preset and no backend
    has already named it), else the CLI's default. Either way one is checked
    and sent, so the form always says which account a run bills.
    """
    field = form.backend
    assert field is not None
    offered = [value for value, _ in field.choices]
    posted = str(values.get(field.name) or "").strip()
    auto_was = values.get(forms.BACKEND_AUTO)
    if posted in offered and (auto_was is None or posted != str(auto_was).strip()):
        return posted, False, ""
    name = str(values.get("config") or "").strip()
    preset = forms.preset_path(_presets(request), name) if name else None
    if preset is not None and preset.is_file():
        resolved = preset_says or backend_of_config(request.app.state, schema, preset)
        if resolved and resolved in offered:
            return (
                resolved,
                True,
                f"Pre-selected: {resolved}, the backend the preset “{name}” "
                "sets, as mnp-story reads it. Choose another and it is sent over the "
                "preset's.",
            )
        if resolved:
            return (
                resolved,
                True,
                f"The preset “{name}” sets the backend {resolved}, which is "
                "not offered here: choose one, or the review's pre-flight refuses it.",
            )
        return (
            field.placeholder,
            True,
            f"mnp-story could not say which backend the preset “{name}” sets, "
            "so the default is pre-selected; the review names the one the run bills.",
        )
    return field.placeholder, True, ""


def _continued_backend(planned: dict, chosen: str) -> str:
    """Why a continuation's backend is the one checked: the run it continues
    used it — as its checkpoint records it, or as this server started it —
    or nobody here can say which that was."""
    flags = planned.get("flags") or {}
    job: Job | None = planned.get("job")
    options = planned.get("options") or {}
    recorded = flags.get("provider")
    given = options.get("provider") if job is not None else None
    if recorded and recorded == chosen:
        return f"Pre-selected: {chosen}, the backend its checkpoint records the run used."
    if given and given == chosen:
        return f"Pre-selected: {chosen}, the backend run {job.run_id} ({job.command}) used."
    if not recorded and not given:
        return (
            "Neither its checkpoint nor this server's runs record which backend the run "
            "being continued used, so nothing is pre-selected from it: check that the one "
            "chosen is the account you mean to bill."
        )
    return ""


def backend_context(
    request: Request,
    schema: dict | None,
    form: forms.Form,
    values: dict,
    *,
    planned: dict | None = None,
    oob: bool = False,
    preset_says: str | None = None,
) -> dict:
    """What `_backend_field.html` needs on the New story form."""
    chosen, auto, source = backend_choice(
        request, schema or {}, form, values, preset_says=preset_says
    )
    if planned is not None and not source:
        source = _continued_backend(planned, chosen)
    return {
        "backend_field": form.backend,
        "backend_chosen": chosen,
        "backend_auto": auto,
        "backend_source": source,
        "backend_presets": True,
        "backend_oob": oob,
        # Whether mnp-story can use each backend now, and what it bills:
        # its own answer (`providers --json`), beside each radio button.
        "backends": {s.name: s for s in backend_statuses(request.app.state)},
    }


def _settle_backend(request: Request, schema: dict, submitted: forms.Submitted) -> None:
    """Send the backend the form shows. One left as the page pre-selected it
    follows the preset chosen since — without JavaScript the page was not
    redrawn when the preset changed — so it is worked out again here and
    sent explicitly; the review names it. A form that posted no backend at
    all (never a browser's: the checked radio always posts) sends none, and
    mnp-story resolves it."""
    form = forms.build_form(schema, submitted.command)
    if form.backend is None:
        return
    posted = str(submitted.values.get(form.backend.name) or "").strip()
    if not posted:
        return
    chosen, auto, _ = backend_choice(request, schema, form, submitted.values)
    if auto and chosen:
        submitted.options[form.backend.name] = chosen
        submitted.values[form.backend.name] = chosen
        submitted.values[forms.BACKEND_AUTO] = chosen


#: `<file>.yaml: ...`: how the CLI names a config file it refused.
_CONFIG_REFUSAL = re.compile(r"^(?P<path>[^\n]+?\.ya?ml): (?P<rest>.*)$", re.S)
#: `story.parts: ...`: one problem of several, as the CLI joins them.
_KEY_PROBLEM = re.compile(r"^[a-z_]+\.[a-z_]+: ")


def _problems(exc: Exception, request: Request | None = None) -> list[str]:
    """What to show for a refusal, in the words of whoever refused."""
    if isinstance(exc, RequestError):
        return exc.problems or [exc.detail]
    if isinstance(exc, StoryCLIError):
        if not exc.detail:
            return [f"mnp-story: {exc.error}"]
        # Only an answer mnp-story gave is its refusal. One this server
        # raised — it could not be started, the request was too long for a
        # command line, it gave no answer in time — is said as it is.
        if exc.payload is None:
            return [exc.detail]
        return [f"mnp-story refused: {line}" for line in _plain(request, exc)]
    return [str(exc)]


def _plain(request: Request | None, exc: StoryCLIError) -> list[str]:
    """A CLI refusal as sentences for the form: a preset named as the preset,
    not the pinned copy's path in the workspace; each of a file's problems
    on its own line; paths under the stories root relative to it; and, for a
    resume the checkpoint refused, what to change."""
    detail = exc.detail
    if request is None:
        return [detail]
    settings = request.app.state.settings
    lines = [detail]
    found = _CONFIG_REFUSAL.match(detail)
    if exc.error == "ConfigError" and found:
        name, _ = pinned_preset(settings.workspace, found["path"])
        if name is not None:
            pieces = found["rest"].split("; ")
            if len(pieces) > 1 and all(_KEY_PROBLEM.match(p) for p in pieces):
                lines = [f"the preset “{name}”, {p}" for p in pieces]
            else:
                lines = [f"the preset “{name}”: {found['rest']}"]
    lines = [tidy(line, settings.stories_root) for line in lines]
    if exc.error == "ResumeRefused":
        lines.append(
            "a continuation is checked against the checkpoint it continues: give the "
            "premise, running time, parts, chapter length, words a minute, arc range and "
            "models the story was planned with. Nothing was spent."
        )
    return lines


def _story_at(request: Request, rel: str) -> StoryInfo | None:
    """The story in `rel`, under the stories root, with its checkpoint read
    (`checkpoints.label`), or None."""
    if not rel:
        return None
    path = resolve_story_path(roots(request.app.state.settings), rel)
    if path is None or not looks_like_story(path):
        return None
    state = request.app.state
    return checkpoints.label(state, state.library.story(path))


def _from_story(request: Request, rel: str) -> StoryInfo | None:
    """The outline a "Buy the prose" link came from, when `generate --resume`
    cannot continue it — it was written before `outline` checkpointed, so
    there is no checkpoint beside it at all — and its prose is a new story
    from its premise, into a new folder. None otherwise: an outline with a
    checkpoint is continued (`_resuming`), or, when that checkpoint could not
    be read, offered nothing."""
    info = _story_at(request, rel)
    if info is None or info.kind != OUTLINE_ONLY or info.has_checkpoint:
        return None
    return info


def _resuming(request: Request, rel: str) -> StoryInfo | None:
    """The folder a continuation resumes (`StoryInfo.continuation`), or None:
    an unfinished run — perhaps one this server never saw, started in a
    shell — the prose of an outline, or the next part of a story bought a
    part at a time. Each is `generate --resume` into that folder."""
    info = _story_at(request, rel)
    return info if info is not None and info.continuation else None


def _planned(request: Request, target: StoryInfo) -> dict:
    """Where a continuation's settings come from: the checkpoint's own
    `resume_flags`, and — when this server started the run that planned the
    folder — that run's request for everything else (a preset, the provider,
    the timeout), and anything of it that cannot be carried onto the form (a
    preset changed since)."""
    state = request.app.state
    supervisor = state.supervisor
    job: Job | None = None
    if supervisor.started:
        job = planned_by(target.path, supervisor.index.list(limit=HISTORY_LIMIT))
    record = read_invocation(job) if job is not None else None
    options = ((record or {}).get("request") or {}).get("options") or {}
    notes: list[str] = []
    preset = None
    given = options.get("config")
    if given:
        name, same = pinned_preset(state.settings.workspace, given)
        if name is not None and same:
            preset = name
        elif name is not None:
            notes.append(
                f"Run {job.run_id} was given the preset “{name}” as it was then. It "
                "has been changed or deleted since, so it is not chosen here. The settings "
                "the story was planned with are filled in from its checkpoint; give any "
                "other it held (provider, effort, timeout) yourself."
            )
        else:
            notes.append(
                f"Run {job.run_id} was given a config file that is not a preset here, so "
                "none is chosen. The settings the story was planned with are filled in "
                "from its checkpoint; give any other it held yourself."
            )
    flags = target.checkpoint.resume_flags if target.checkpoint is not None else {}
    return {
        "job": job,
        "options": options if job is not None else None,
        "preset": preset,
        "notes": notes,
        # The checkpoint's own record of how its run was started.
        "flags": flags,
    }


#: `resume_flags` that are not `generate` options to copy as they are: the
#: run's own scope, its audit, and its write mode, each placed below.
_SCOPE_FLAGS = frozenset({"through_part", "no_audit", "chapter_workers"})


def _resume_values(
    request: Request, schema: dict, target: StoryInfo, *, part: str | None = None
) -> dict[str, str]:
    """The form for continuing `target`, filled in with how it was planned.

    The folder is fixed. The premise, running time, parts, chapter length,
    words a minute, arc range and model are the checkpoint's own
    `resume_flags` (the settings its run's identity records, which a resume
    must match exactly), so a run started in a shell resumes with the
    settings it was started with. When this server started the run that
    planned the folder, every other setting that run was given (a preset,
    the provider, the timeout) is carried too, but the ones a continuation
    sets itself (`_NOT_CARRIED`). mnp-story checks it all against the
    checkpoint before its first call.

    How far it buys: a story in parts stops at the part asked for (`part`,
    or `all` for every part left), by default the next one, or, resuming,
    the last part the run it continues agreed to; the prose of an outline
    buys every part unless a part is asked for.
    """
    values = {"output": target.rel, "resume_of": target.rel}
    planned = _planned(request, target)
    job: Job | None = planned["job"]
    carried: dict = {}
    if job is not None:
        skip = _NOT_CARRIED_FROM_OUTLINE if job.command == "outline" else _NOT_CARRIED
        carried = {k: v for k, v in planned["options"].items() if k not in skip}
        if planned["preset"]:
            values["config"] = planned["preset"]
    flags = planned["flags"]
    exact = {k: v for k, v in flags.items() if k not in _SCOPE_FLAGS and v is not None}
    if exact.get("premise") and carried.get("premise_file"):
        carried.pop("premise_file")
    workers = flags.get("chapter_workers")
    had = carried.get("chapter_workers")
    # Only one worker or more matters to a resume (`check_write_mode`): the
    # run's own count is kept when it is in the checkpoint's mode.
    if isinstance(workers, int) and not (isinstance(had, int) and (had > 1) == (workers > 1)):
        exact["chapter_workers"] = workers
    if flags.get("no_audit") is True:
        exact["no_audit"] = True
    values.update(forms.form_values(schema, "generate", {**carried, **exact}))

    number = _part_number(part, target.parts_total)
    scope = flags.get("through_part")
    if part == "all":
        values.pop("through_part", None)
    elif number is not None:
        values["through_part"] = str(number)
    elif target.continuation == NEXT_PART and target.next_part:
        values["through_part"] = str(target.next_part)
    elif target.continuation == RESUME and isinstance(scope, int) and scope > 0:
        values["through_part"] = str(scope)
    else:
        values.pop("through_part", None)
    return values


def _part_number(part: str | None, total: int) -> int | None:
    try:
        number = int(part or "")
    except ValueError:
        return None
    return number if 1 <= number <= max(total, 1) else None


def _kept_by_the_prose(target: StoryInfo, holds: dict) -> str:
    """What buying an outline's prose keeps, in words. "You reviewed" only
    when the files shown are the checkpoint's own (`outline_is_checkpoints`):
    a second `outline` into the folder, stopped before it wrote its files,
    holds a blueprint nobody has read here, and continuing it writes the
    story from that one."""
    view = target.checkpoint
    own_blueprint = view is not None and view.outline_file(BIBLE) == "matches"
    if holds.get("outline"):
        if target.outline_is_checkpoints:
            return "the blueprint and arc outline you reviewed are kept and not bought again"
        return (
            "the blueprint and arc outline its checkpoint holds — not the files shown in "
            "the folder — are kept and not bought again"
        )
    if holds.get("blueprint"):
        if own_blueprint:
            return "the blueprint is kept and not bought again; the arc outline is written " + (
                "first (the one in the folder is an earlier outline run's)"
                if target.earlier_arc_outline
                else "first"
            )
        title = f", “{view.title}”," if view is not None and view.title else ""
        return (
            f"the blueprint its checkpoint holds{title} is kept and not bought again — not "
            "the one shown in the folder — and the arc outline is written first"
        )
    return (
        "nothing is kept: its outline stopped before its blueprint, so the blueprint and "
        "arc outline are written first"
    )


def _continuation_notice(target: StoryInfo, options: dict) -> str:
    """What the review says a continuation is, by `StoryInfo.continuation`."""
    through = options.get("through_part")
    holds = target.checkpoint.holds if target.checkpoint is not None else {}
    if target.continuation == PROSE:
        kept = _kept_by_the_prose(target, holds)
        return (
            f"This buys the prose of the outline in {target.rel}. It continues the "
            f"outline's checkpoint with --resume, into the same folder: {kept}, and only "
            "what is left is priced here"
            + (f", through part {through}" if through else "")
            + ". The outline's confirmation covered only the outline, so this needs its "
            "own. mnp-story refuses it before its first call if the premise, running "
            "time, parts, chapter length, words a minute, arc range or the blueprint's "
            "models differ from the ones the outline was planned with."
        )
    if target.continuation == NEXT_PART:
        which = (
            f"part {through}" if through else "every part still to write"
        ) + f" of the story in {target.rel}"
        return (
            f"This buys {which}. It continues the story's checkpoint with --resume: the "
            "parts already written are kept exactly as they are, and only the prose it "
            "adds is priced here. It buys more than the run before it was confirmed for, "
            "so it needs its own confirmation. mnp-story refuses it before its first call "
            "if the premise, running time, parts, models or arc range differ from the "
            "ones the story was planned with."
        )
    earlier = (
        " The finished bundle in the folder is an earlier run's; the run this continues "
        "replaces it with its own story when it finishes."
        if target.kind == BUNDLE
        else ""
    )
    return (
        f"This continues the unfinished run in {target.rel} from its checkpoint, "
        "with --resume. It is a new paid run, and needs its own confirmation. "
        "mnp-story refuses it before its first call if the premise, duration, "
        "parts, models or arc range differ from the ones the run started with." + earlier
    )


def _resume_problem(request: Request, submitted: forms.Submitted, rel: str) -> str | None:
    """Why a resume of the run in `rel` cannot be reviewed as asked, or None
    — in which case `submitted` now carries `--resume`."""
    target = _resuming(request, rel)
    if target is None:
        return f"{rel!r} holds no unfinished run to resume, and nothing else to continue"
    try:
        output = roots(request.app.state.settings).resolve(
            "output", str(submitted.options.get("output") or "")
        )
    except ValueError:
        output = None
    if output != target.path.resolve():
        return (
            f"a resume continues the run in {target.rel}, so output must stay {target.rel!r}; "
            "to start a new story instead, open New story from the menu"
        )
    submitted.options["resume"] = True
    return None


def duration_text(seconds: object) -> str:
    """Seconds as a `--duration` value: `3h`, `90m`, or plain seconds."""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds <= 0:
        return ""
    total = round(seconds)
    if total % 3600 == 0:
        return f"{total // 3600}h"
    if total % 60 == 0:
        return f"{total // 60}m"
    return str(total)


# -- the form -------------------------------------------------------------------------


@router.get("/new", response_class=HTMLResponse)
def new_story(
    request: Request,
    command: str | None = Query(default=None),
    from_story: str | None = Query(default=None, alias="from"),
    review: str | None = Query(default=None),
    config: str | None = Query(default=None),
    resume: str | None = Query(default=None),
    part: str | None = Query(default=None),
) -> Response:
    schema = safe_schema(request.app.state.story_cli)
    if schema is None:
        return _no_cli(request)
    values: dict[str, str] = {}
    source = None
    back = request.app.state.reviews.get(review) if review else None
    target = _resuming(request, resume or from_story or "") if back is None else None
    if back is not None:
        values = dict(back.values)
        command = command or back.command
    elif target is not None:
        # `generate --resume` into that folder: an unfinished run — perhaps
        # started in a shell, or under another workspace — the prose of an
        # outline, or the next part of a story. The folder is fixed; the
        # premise and settings must be the ones it was planned with, which
        # the CLI checks against the checkpoint before its first call.
        values = _resume_values(request, schema, target, part=part)
        command = "generate"
    elif from_story:
        source = _from_story(request, from_story)
        if source is not None:
            plan = source.outline_plan
            # An outline from before `outline` checkpointed: nothing for
            # `generate --resume` to continue, so its prose is a new story.
            # Not in the outline's own folder, where `generate` would write
            # its blueprint and arc outline over the ones reviewed there: the
            # output is left empty, so a new folder is suggested.
            values = {
                "premise": source.premise,
                "duration": duration_text(plan.get("target_duration_s")),
                "parts": str(plan.get("parts") or ""),
            }
            values = {k: v for k, v in values.items() if v}
            command = command or "generate"
    if config and forms.preset_path(_presets(request), config):
        # For an outline or a full story alike: both read --config.
        values["config"] = config
    return _page(request, schema, forms.mode_of(command), values, from_story=source)


@router.post("/new", response_class=HTMLResponse)
async def new_story_again(request: Request) -> Response:
    """The page again, for a browser without JavaScript: "Estimate", or show
    the other mode's options. Starts nothing."""
    data = await form_data(request)
    return await run_in_threadpool(_again, request, data)


def _again(request: Request, data: dict) -> Response:
    schema = safe_schema(request.app.state.story_cli)
    if schema is None:
        return _no_cli(request)
    command = forms.mode_of(data.get("command"))
    source = _from_story(request, data.get("from_story", ""))
    if data.get("action") == "estimate":
        submitted = _submitted(request, schema, data)
        estimate = _estimate(request, schema, submitted, resume_of=data.get("resume_of", ""))
        return _page(
            request, schema, command, submitted.values, estimate=estimate, from_story=source
        )
    return _page(request, schema, command, data, from_story=source)


@router.post("/new/estimate", response_class=HTMLResponse)
async def live_estimate(request: Request) -> Response:
    data = await form_data(request)
    return await run_in_threadpool(_live_estimate, request, data)


def _live_estimate(request: Request, data: dict) -> Response:
    schema = safe_schema(request.app.state.story_cli)
    if schema is None:
        estimate = {
            "kind": "error",
            "problems": ["mnp-story is not available to price this run."],
        }
        submitted = None
    else:
        submitted = _submitted(request, schema, data)
        estimate = _estimate(request, schema, submitted, resume_of=data.get("resume_of", ""))
    if request.headers.get("HX-Request") != "true":
        if schema is None:
            return _no_cli(request)
        return _page(request, schema, submitted.command, submitted.values, estimate=estimate)
    backend: dict = {}
    if schema is not None:
        form = forms.build_form(schema, submitted.command)
        if form.backend is not None:
            # A price asked with the preset and no backend already names the
            # one the preset resolves to: mnp-story is not asked twice.
            priced = (estimate.get("cli") or {}).get("estimate") or {}
            said = priced.get("backend") if isinstance(priced, dict) else None
            preset_says = (
                said
                if estimate.get("kind") == "price"
                and isinstance(said, str)
                and submitted.options.get("config")
                and form.backend.name not in submitted.options
                else None
            )
            backend = backend_context(
                request, schema, form, submitted.values, oob=True, preset_says=preset_says
            )
            if not backend["backend_auto"]:
                # The operator's own choice: nothing about the radio moves,
                # so it is not redrawn under their cursor.
                backend = {}
    return request.app.state.templates.TemplateResponse(
        request,
        "_estimate.html",
        {
            **backend,
            "estimate": estimate,
            "oob_hint": True,
            "values": submitted.values if submitted else {},
            "suggestion": (submitted.values.get("output_suggested") if submitted else None),
            "settings": request.app.state.settings,
        },
    )


def _estimate(
    request: Request, schema: dict, submitted: forms.Submitted, *, resume_of: str = ""
) -> dict:
    """The price of what the form asks for, from the CLI.

    A full story is priced by `estimate --json`, given every option of the
    form that `estimate` also takes (the schema says which) — a preset
    included, since `estimate` reads `--config`. An outline is priced by its
    own pre-flight, `outline --dry-run --json`, because `estimate` prices
    `generate`; that needs the premise. A continuation (`resume_of`) is
    priced by its own pre-flight too, `generate --dry-run --resume --json`,
    which prices only what its checkpoint does not hold: `estimate` knows
    nothing of a checkpoint, and quoted the whole story.
    """
    state = request.app.state
    cli: StoryCLI = state.story_cli
    if submitted.problems:
        return {"kind": "error", "problems": submitted.problems}
    resuming = (
        _resuming(request, resume_of.strip())
        if resume_of.strip() and submitted.command == "generate"
        else None
    )
    try:
        # `build_free` every time: this runs on page load and on every pause
        # in typing, with no ceiling and no confirmation, so an mnp-story
        # whose outline has no --dry-run must be refused here, not run.
        if resuming is not None:
            if not (submitted.options.get("premise") or submitted.options.get("premise_file")):
                return {"kind": "need_premise", "for": "resume"}
            # The folder must be the one continued; this adds --resume.
            problem = _resume_problem(request, submitted, resume_of.strip())
            if problem:
                return {"kind": "error", "problems": [problem]}
            built = build_free(
                schema,
                "generate",
                submitted.options,
                roots=roots(state.settings),
                reserved=RUN_RESERVED,
                managed={"dry_run": True, "as_json": True},
            )
            source = "generate --dry-run --resume --json"
        elif submitted.command == "outline":
            if not (submitted.options.get("premise") or submitted.options.get("premise_file")):
                return {"kind": "need_premise", "for": "outline"}
            built = build_free(
                schema,
                "outline",
                submitted.options,
                roots=roots(state.settings),
                reserved=RUN_RESERVED,
                managed={"dry_run": True, "as_json": True},
            )
            source = "outline --dry-run --json"
        else:
            takes = {p["name"] for p in forms.command_params(schema, "estimate")}
            priced = {
                k: v
                for k, v in submitted.options.items()
                if k in takes and k not in forms.MANAGED
            }
            built = build_free(
                schema,
                "estimate",
                priced,
                roots=roots(state.settings),
                managed={"as_json": True},
            )
            source = "estimate --json"
        payload = cli.run(built.args).payload
    except (RequestError, StoryCLIError) as exc:
        return {"kind": "error", "problems": _problems(exc, request)}
    return {
        "kind": "price",
        "command": submitted.command,
        "source": source,
        "cli": payload,
        "web": policy(state.settings, payload),
        "resuming": resuming is not None,
    }


# -- review ---------------------------------------------------------------------------


@router.post("/new/review", response_class=HTMLResponse)
async def review_new(request: Request) -> Response:
    data = await form_data(request)
    return await run_in_threadpool(_review_new, request, data)


def _review_new(request: Request, data: dict) -> Response:
    schema = safe_schema(request.app.state.story_cli)
    if schema is None:
        return _no_cli(request)
    submitted = _submitted(request, schema, data)
    source = _from_story(request, data.get("from_story", ""))
    resume_of = data.get("resume_of", "").strip()
    # Only a full story resumes; the outline form does not carry `resume_of`.
    resuming = bool(resume_of) and submitted.command == "generate"
    target = _resuming(request, resume_of) if resuming else None
    if resuming and not submitted.problems:
        problem = _resume_problem(request, submitted, resume_of)
        if problem:
            submitted.problems.append(problem)
    if submitted.problems:
        return _page(
            request,
            schema,
            submitted.command,
            submitted.values,
            problems=submitted.problems,
            from_story=source,
            status=422,
        )
    try:
        review = open_review(
            request,
            submitted.command,
            submitted.options,
            values=submitted.values,
            notice=(
                _continuation_notice(target, submitted.options)
                if resuming and target is not None
                else None
            ),
        )
    except (RequestError, StoryCLIError) as exc:
        return _page(
            request,
            schema,
            submitted.command,
            submitted.values,
            problems=_problems(exc, request),
            from_story=source,
            # The collision guard's "Use --resume": the resume the form
            # cannot send, offered where one can start.
            instead=None
            if resuming
            else _continuable(request, submitted.options.get("output")),
            status=422,
        )
    return RedirectResponse(f"/review/{review.token}", status_code=303)


def _continuable(request: Request, output: object) -> dict | None:
    """How the folder a new run was refused for can be continued instead."""
    if not isinstance(output, str) or not output:
        return None
    try:
        path = roots(request.app.state.settings).resolve("output", output)
        rel = path.relative_to(request.app.state.settings.stories_root.resolve()).as_posix()
    except (ValueError, OSError):
        return None
    folder = _story_at(request, rel)
    url = _continue_url(folder)
    if folder is None or url is None:
        return None
    label = {
        RESUME: "review a resume of the run that stopped there",
        PROSE: "buy the prose of the outline there",
        NEXT_PART: f"buy part {folder.next_part} of the story there",
    }[folder.continuation]
    return {"rel": folder.rel, "url": url, "label": label}


def open_review(
    request: Request,
    command: str,
    options: dict,
    *,
    values: dict | None = None,
    resumes_run_id: str | None = None,
    notice: str | None = None,
    prepared: Prepared | None = None,
    back: tuple[str, str] | None = None,
) -> Review:
    """Pre-flight `options` and record the review. Raises what `prepare` raises.

    `back` is `(url, label)` of the screen it was opened from, for a review
    that does not go back to the New story form (`routes.rework`)."""
    state = request.app.state
    if prepared is None:
        prepared = prepare(
            settings=state.settings,
            cli=state.story_cli,
            supervisor=supervisor_of(request),
            command=command,
            options=options,
        )
    preflight = prepared.preflight or {}
    given = _ceiling_of(options.get("max_cost"))
    suggested = prepared.policy.get("suggested_max_cost")
    if given is None:
        # A ceiling the chosen preset sets, as the pre-flight read it. The run
        # is always given --max-cost, which overrides the file, so prefilling
        # the suggestion instead would quietly replace the preset's figure.
        ceiling_facts = preflight.get("ceiling") or {}
        given = _ceiling_of(ceiling_facts.get("max_cost"))
        inherited = bool((preflight.get("checkpoint") or {}).get("ceiling_inherited"))
        if given is not None and inherited and ceiling_facts.get("projection") == "over":
            # The ceiling the run agreed to for what it first bought — part
            # one, the outline — which a resume inherits when it names none:
            # prefilled, it stops the part it was asked to buy.
            notice = " ".join(
                filter(
                    None,
                    [
                        notice,
                        f"The run's own ceiling, {_money(given)}, was set for what it first "
                        "bought, and with what the checkpoint has spent it would stop this "
                        "one before it finishes: the suggested ceiling is filled in instead. "
                        "Type the old figure to keep it.",
                    ],
                )
            )
            given = None
    ceiling = given if given is not None else suggested
    # What the ceiling counts: the spend and the price assumed for calls of
    # unknown cost, which the CLI's projection adds (`counted_before`).
    spent = counted_before(prepared.preflight)
    if spent is not None and ceiling is not None and ceiling <= spent:
        # A resume's ceiling counts what its checkpoint spent, and the run it
        # continues usually stopped at this very figure: prefilled, it would
        # stop again before its first chapter.
        stale, ceiling = (
            ceiling,
            (suggested if isinstance(suggested, (int, float)) and suggested > spent else None),
        )
        notice = " ".join(
            filter(
                None,
                [
                    notice,
                    f"Its checkpoint has already spent {_already(prepared.preflight)}, "
                    f"which the ceiling counts, so {_money(stale)} would stop it before "
                    "its first chapter — "
                    + (
                        "the suggested ceiling is filled in instead."
                        if ceiling is not None
                        else "give a higher one."
                    ),
                ],
            )
        )
    reviews: Reviews = state.reviews
    return reviews.add(
        command=command,
        # The ceiling is kept apart: it is what the page states and prefills,
        # and what the confirmation posts back is the one the run is given.
        # The rest as `prepare` pinned it, so a preset's copy is confirmed.
        options={k: v for k, v in prepared.options.items() if k != "max_cost"},
        preflight=prepared.preflight,
        usd=prepared.usd,
        policy=prepared.policy,
        ceiling=ceiling,
        values=dict(values or {}),
        resumes_run_id=resumes_run_id,
        notice=notice,
        back=back,
    )


def _ceiling_of(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _gone(request: Request, token_state: str, *, token: str | None = None) -> HTMLResponse:
    lines = {
        "unknown": [
            "This review has expired or was never made — reviews last two hours, and a "
            "restart of the server forgets them. Nothing was started from it.",
        ],
        "used": [
            "This confirmation was already used, and it did not start a run. Nothing "
            "was spent by pressing it again.",
        ],
        "starting": [
            "This confirmation is still being acted on: the first press is checking "
            "the run with mnp-story before starting it, which can take a while. "
            "Pressing it again started nothing, and it will not start a second run.",
            "This page reloads itself and goes to the run once it has started; Runs "
            "lists it too.",
        ],
    }[token_state]
    starting = token_state == "starting"
    return request.app.state.templates.TemplateResponse(
        request,
        "message.html",
        {
            "nav_here": "new",
            "title": "Starting the run" if starting else "Nothing to confirm",
            "lines": lines,
            "links": [("/new", "Start a new story"), ("/runs", "See every run")],
            # Back to the review's GET, which goes to the run once there is one.
            "refresh": f"/review/{token}" if starting and token else None,
        },
        status_code=410 if token_state == "unknown" else 409,
    )


@router.get("/review/{token}", response_class=HTMLResponse)
def show_review(request: Request, token: str) -> Response:
    reviews: Reviews = request.app.state.reviews
    review = reviews.get(token)
    if review is None:
        return _gone(request, "unknown")
    if review.spent:
        if review.run_id:
            return RedirectResponse(f"/runs/{review.run_id}", status_code=303)
        return _gone(request, "used" if review.settled.is_set() else "starting", token=token)
    return _review_page(request, review)


#: The review page of each paid command that is not a new story's: what it
#: rewrites, or reads, is not a folder a story is written into.
REVIEW_TEMPLATES = {"regen-chapter": "review_regen.html", "audit": "review_audit.html"}


def _review_page(
    request: Request, review: Review, *, problems: list[str] = (), status: int = 200
) -> HTMLResponse:
    state = request.app.state
    settings = state.settings
    preflight = review.preflight or {}
    if review.command in REVIEW_TEMPLATES:
        from mnp_web.routes.rework import review_context

        return state.templates.TemplateResponse(
            request,
            REVIEW_TEMPLATES[review.command],
            review_context(request, review, problems=list(problems)),
            status_code=status,
        )
    bundle_rel = _rel(settings.stories_root, preflight.get("bundle"))
    # What the folder holds now, to say whose checkpoint a new run would
    # replace — and to offer continuing it only where a continuation can
    # start (`_resuming`), never as a link to a form that refuses it.
    folder = _story_at(request, bundle_rel) if bundle_rel else None
    return state.templates.TemplateResponse(
        request,
        "review.html",
        {
            "nav_here": "new",
            "review": review,
            "pre": preflight,
            "estimate": preflight.get("estimate") or {},
            "settings": settings,
            "problems": list(problems),
            "bundle_rel": bundle_rel,
            "folder": folder,
            "continue_url": _continue_url(folder) if not preflight.get("resume") else None,
            "writes": [
                _folder_shown(settings.stories_root, w) for w in preflight.get("writes") or []
            ],
            # Written parts a resume leaves as they are: the CLI's `keeps`.
            "keeps": [
                _folder_shown(settings.stories_root, w) for w in preflight.get("keeps") or []
            ],
            "replaces": [
                _rel(settings.stories_root, w) or w for w in preflight.get("replaces") or []
            ],
            "removes": [
                _rel(settings.stories_root, w) or w for w in preflight.get("removes") or []
            ],
            "confirmation": preflight.get("confirmation")
            if isinstance(preflight.get("confirmation"), dict)
            else None,
            # Whether the confirmation becomes --yes: only where the CLI
            # would ask (`launch.cli_asks`), never for a resume within what
            # its run agreed to.
            "gives_yes": cli_asks(review.preflight),
            # The one account the run bills, as its pre-flight names it.
            "backend": backend_of(state, (preflight.get("estimate") or {}).get("backend")),
            "sent": _sent(request, review),
        },
        status_code=status,
    )


def _continue_url(folder: StoryInfo | None) -> str | None:
    """Where the continuation of `folder` is reviewed instead, if it has one."""
    if folder is None or not folder.continuation:
        return None
    if folder.continuation == RESUME:
        return f"/new?resume={_quote(folder.rel)}"
    return f"/new?from={_quote(folder.rel)}"


def _quote(rel: str) -> str:
    return quote(rel, safe="/")


def _rel(root: Path, value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return Path(value).resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return None


def _folder_shown(root: Path, value: object) -> object:
    """A path the pre-flight lists, relative to the stories root, a folder
    still ending in `/` (`courier/part_02/`), so it reads as one."""
    rel = _rel(root, value)
    if rel is None:
        return value
    return rel + "/" if isinstance(value, str) and value.endswith(("/", "\\")) else rel


def _sent(request: Request, review: Review) -> list[str]:
    """The flags the run will be given, as `commands.build` makes them."""
    state = request.app.state
    options = dict(review.options)
    if review.ceiling is not None:
        options["max_cost"] = review.ceiling
    try:
        built = build(
            state.story_cli.schema(),
            review.command,
            options,
            roots=roots(state.settings),
            reserved=RUN_RESERVED,
        )
    except (RequestError, StoryCLIError):
        return []
    return built.args[1:]


@router.post("/review/{token}", response_class=HTMLResponse)
async def confirm_review(request: Request, token: str) -> Response:
    data = await form_data(request)
    return await run_in_threadpool(_confirm, request, token, data)


#: How long a second click waits for the first to finish starting the run.
_SETTLE_WAIT_S = 30.0


def _confirm(request: Request, token: str, data: dict) -> Response:
    state = request.app.state
    reviews: Reviews = state.reviews
    review, first = reviews.claim(token)
    if review is None:
        return _gone(request, "unknown")
    if not first:
        # A double click, a reload of the confirmation, Back and submit: the
        # first request has this token. Wait for it and go where it went.
        settled = review.settled.wait(_SETTLE_WAIT_S)
        if review.run_id:
            return RedirectResponse(f"/runs/{review.run_id}", status_code=303)
        # Not settled is not "no run": the first request may still be in its
        # pre-flight, which can take longer than this wait, and then start it.
        return _gone(request, "used" if settled else "starting", token=token)

    run_id = None
    try:
        response, run_id = _start(request, review, data)
        return response
    finally:
        reviews.settle(review, run_id)


def _again_review(request: Request, review: Review, notice: str, **changes) -> Response:
    """A fresh review — a new token — for what the spent one described."""
    fields = dict(
        command=review.command,
        options=dict(review.options),
        preflight=review.preflight,
        usd=review.usd,
        policy=review.policy,
        ceiling=review.ceiling,
        values=dict(review.values),
        resumes_run_id=review.resumes_run_id,
        notice=notice,
        back=review.back,
    )
    fields.update(changes)
    fresh = request.app.state.reviews.add(**fields)
    return RedirectResponse(f"/review/{fresh.token}", status_code=303)


def _start(request: Request, review: Review, data: dict) -> tuple[Response, str | None]:
    state = request.app.state
    settings = state.settings
    if data.get("confirm", "").strip().lower() not in _TRUE:
        return (
            _again_review(
                request,
                review,
                "Nothing was started: tick the confirmation to start the run.",
            ),
            None,
        )
    raw = data.get("max_cost", "").strip()
    ceiling = _ceiling_of(raw) if raw else None
    if raw and ceiling is None:
        return (
            _again_review(
                request,
                review,
                f"Nothing was started: the ceiling {raw!r} is not a dollar amount above 0.",
            ),
            None,
        )
    if ceiling is None and settings.require_max_cost:
        return (
            _again_review(
                request,
                review,
                "Nothing was started: this server requires a ceiling (max_cost) on every run.",
            ),
            None,
        )
    spent = counted_before(review.preflight)
    if ceiling is not None and spent is not None and ceiling <= spent:
        return (
            _again_review(
                request,
                review,
                "Nothing was started: the checkpoint has already spent "
                f"{_already(review.preflight)}, which the ceiling counts, so "
                f"{_money(ceiling)} would stop the resume before its first chapter. "
                "Give a higher one.",
            ),
            None,
        )
    options = dict(review.options)
    if ceiling is not None:
        options["max_cost"] = ceiling
    else:
        options.pop("max_cost", None)

    # The figure the page stated is the one that was confirmed. A ceiling
    # typed after the page was drawn is a different number, so it is shown
    # again — pre-flighted, so the CLI's own projection is current — rather
    # than started on a confirmation that named another figure.
    stated = review.ceiling
    if (ceiling is None) != (stated is None) or (
        ceiling is not None and stated is not None and round(ceiling, 2) != round(stated, 2)
    ):
        try:
            fresh = open_review(
                request,
                review.command,
                options,
                values=review.values,
                resumes_run_id=review.resumes_run_id,
                back=review.back,
                notice=(
                    f"The ceiling is now {_money(ceiling)}. Nothing was started: "
                    "confirm the new figure."
                    if ceiling is not None
                    else "The run now has no ceiling. Nothing was started: confirm that."
                ),
            )
        except (RequestError, StoryCLIError) as exc:
            return _refused(request, review, exc), None
        return RedirectResponse(f"/review/{fresh.token}", status_code=303), None

    try:
        job = start_run(
            settings=settings,
            cli=state.story_cli,
            supervisor=supervisor_of(request),
            command=review.command,
            options=options,
            confirm=True,
            confirm_usd=review.usd,
            resumes_run_id=review.resumes_run_id,
            # What this page said the run does to its folder: a folder that
            # has changed since is reviewed again, never started on.
            confirm_effects=effects_digest(review.preflight),
        )
    except RequestError as exc:
        if exc.status == 428 and exc.error in ("EffectsChanged", "EffectsUnconfirmed"):
            preflight = exc.extra.get("preflight")
            preflight = preflight if isinstance(preflight, dict) else review.preflight
            now = exc.extra.get("confirmation_usd")
            moved = policy(settings, preflight)
            was_suggested = review.ceiling == review.policy.get("suggested_max_cost")
            changed = effects_changed(review.preflight, preflight)
            return (
                _again_review(
                    request,
                    review,
                    "The folder changed since this page was drawn: "
                    + "; ".join(changed)
                    + ". Nothing was started — read it again before confirming.",
                    preflight=preflight,
                    usd=now if isinstance(now, (int, float)) else review.usd,
                    policy=moved,
                    ceiling=(
                        moved.get("suggested_max_cost") if was_suggested else review.ceiling
                    ),
                ),
                None,
            )
        if exc.status == 428:
            now = exc.extra.get("confirmation_usd")
            preflight = exc.extra.get("preflight")
            preflight = preflight if isinstance(preflight, dict) else review.preflight
            moved = policy(settings, preflight)
            # A ceiling that was the old suggestion follows the price; one the
            # operator typed is theirs, and stays.
            was_suggested = review.ceiling == review.policy.get("suggested_max_cost")
            return (
                _again_review(
                    request,
                    review,
                    f"The price moved since this page was drawn: the run is now quoted at "
                    f"{_money(now)}, not {_money(review.usd)}. Nothing was started — read it "
                    "again and confirm the new figure.",
                    preflight=preflight,
                    usd=now if isinstance(now, (int, float)) else review.usd,
                    policy=moved,
                    ceiling=moved.get("suggested_max_cost")
                    if was_suggested
                    else review.ceiling,
                ),
                None,
            )
        return _refused(request, review, exc), None
    except StoryCLIError as exc:
        return _refused(request, review, exc), None
    return RedirectResponse(f"/runs/{job.run_id}", status_code=303), job.run_id


def _refused(request: Request, review: Review, exc: Exception) -> Response:
    """A confirmation the CLI or the policy refused: back to where it came from."""
    problems = _problems(exc, request)
    if review.back is not None:
        url, label = review.back
        return request.app.state.templates.TemplateResponse(
            request,
            "message.html",
            {
                "nav_here": "library",
                "title": f"mnp-story {review.command} was not started",
                "lines": ["Nothing was started or spent.", *problems],
                "links": [(url, label)],
            },
            status_code=409 if getattr(exc, "status", 422) == 409 else 422,
        )
    if review.resumes_run_id:
        return request.app.state.templates.TemplateResponse(
            request,
            "message.html",
            {
                "nav_here": "runs",
                "title": "The resume was not started",
                "lines": ["Nothing was started or spent.", *problems],
                "links": [(f"/runs/{review.resumes_run_id}", "Back to the run")],
            },
            status_code=409 if getattr(exc, "status", 422) == 409 else 422,
        )
    schema = safe_schema(request.app.state.story_cli)
    if schema is None:
        return _no_cli(request)
    return _page(
        request,
        schema,
        review.command,
        review.values,
        problems=["Nothing was started or spent.", *problems],
        status=422,
    )


def _money(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "an unpriced amount"
    return f"${value:,.2f}"


def _already(preflight: dict | None) -> str:
    """What a resume's checkpoint has spent, as the ceiling counts it: `$4.20`,
    or `$4.20 (and about $0.85 assumed for calls of unknown cost)`."""
    spent = spent_before(preflight) or 0.0
    assumed = assumed_before(preflight)
    if not assumed:
        return _money(spent)
    return f"{_money(spent)} (and about {_money(assumed)} assumed for calls of unknown cost)"


__all__ = ["duration_text", "open_review", "router", "spent_before"]
