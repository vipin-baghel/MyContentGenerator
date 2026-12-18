"""The free story commands, answered directly. PRD 12.5, 12.7.

What the New story, Story and Edit screens ask before anything is spent: the
CLI's description of itself, a price, the whole pre-flight, a gate report, a
view of the bundle. Each is one `mnp-story ... --json` call, checked against
the schema like a run and answered in the same request. The CLI's payload is
returned as `cli`, untouched but for redaction; anything the web adds — the
suggested ceiling, whether a confirmation will be needed — is under `web`, so
it is always clear which side a number came from.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from mnp_web.commands import WEB_MANAGED, Built, RequestError, build_free, command_spec
from mnp_web.edits import LockedElsewhere, NotEditable, check_validatable, exclusive
from mnp_web.launch import RUN_RESERVED, policy, roots
from mnp_web.library import link_out
from mnp_web.runs import Conflict
from mnp_web.storycli import StoryCLI

router = APIRouter(prefix="/api")


class OptionsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    options: dict[str, Any] = Field(default_factory=dict)


class DryRunBody(OptionsBody):
    #: Which command to pre-flight: any whose schema cost is "paid, free under
    #: --dry-run" — `generate`, and `outline` since it gained a dry run.
    command: str = "generate"


def _free(
    request: Request, command: str, options: dict, *, reserved: frozenset[str], managed: dict
) -> Built:
    state = request.app.state
    cli: StoryCLI = state.story_cli
    return build_free(
        cli.schema(),
        command,
        options,
        roots=roots(state.settings),
        reserved=reserved,
        managed=managed,
    )


@router.get("/schema")
def schema(request: Request) -> dict:
    """`mnp-story schema --json`, as the CLI published it."""
    return request.app.state.story_cli.schema()


@router.post("/estimate")
def estimate(body: OptionsBody, request: Request) -> dict:
    built = _free(
        request, "estimate", body.options, reserved=WEB_MANAGED, managed={"as_json": True}
    )
    result = request.app.state.story_cli.run(built.args)
    return {"cli": result.payload, "web": policy(request.app.state.settings, result.payload)}


@router.post("/dry-run")
def dry_run(body: DryRunBody, request: Request) -> dict:
    """`<command> --dry-run --json`: every guard the run has, and the price."""
    spec = command_spec(request.app.state.story_cli.schema(), body.command)
    if "free under --dry-run" not in str(spec.get("cost") or ""):
        raise RequestError("NoDryRun", f"{body.command} has no free --dry-run")
    built = _free(
        request,
        body.command,
        body.options,
        reserved=RUN_RESERVED,
        managed={"dry_run": True, "as_json": True},
    )
    result = request.app.state.story_cli.run(built.args)
    return {"cli": result.payload, "web": policy(request.app.state.settings, result.payload)}


@router.post("/validate")
def validate(body: OptionsBody, request: Request) -> dict:
    """Re-run the gates and re-stamp. Exit 11 is a verdict, not an error: the
    report comes back either way, with the exit code beside it."""
    built = _free(
        request, "validate", body.options, reserved=WEB_MANAGED, managed={"as_json": True}
    )
    # validate re-stamps the bundle, which must not happen under a run that
    # is still writing it — nor may a run start on it while it does, nor
    # while the Edit screen is writing it (`edits.exclusive`).
    cli = request.app.state.story_cli
    if built.bundle is None:
        result = cli.run(built.args)
    else:
        # Nor through a link: validate reads every part and rewrites its
        # contract files, so a `script.json` symlinked out of the stories
        # root would be read and written through (the Edit screen's rule).
        try:
            check_validatable(request.app.state.library.root, built.bundle)
        except NotEditable as exc:
            raise RequestError("LinkedOut", exc.message, status=409) from exc
        try:
            # `validate` takes the story's writer lock itself; a holder
            # outside this server is named here first (`edits.exclusive`).
            with exclusive(
                request.app.state.supervisor,
                built.bundle,
                "the bundle is being validated",
                validating=True,
            ):
                result = cli.run(built.args)
        except LockedElsewhere as exc:
            raise RequestError("StoryLocked", exc.message, status=409, lock=exc.lock) from exc
        except Conflict as exc:
            clash = exc.job
            raise RequestError(
                "BundleBusy",
                f"run {clash.run_id} is {clash.status} on {clash.bundle}",
                status=409,
                run_id=clash.run_id,
            ) from exc
    return {"cli": result.payload, "exit_code": result.exit_code}


@router.get("/show")
def show(
    request: Request,
    bundle: str = Query(...),
    what: str | None = Query(default=None),
) -> dict:
    options: dict[str, Any] = {"bundle": bundle}
    if what:
        options["what"] = what
    built = _free(request, "show", options, reserved=WEB_MANAGED, managed={"as_json": True})
    # What the Story screen never asks mnp-story to read, neither does this:
    # a sidecar that is a link out of the stories root (`library.link_out`).
    if built.bundle is not None:
        shown = link_out(request.app.state.library.root, built.bundle)
        if shown is not None:
            raise RequestError(
                "LinkedOut",
                f"{shown} is a link out of the stories root, so it is not read",
                status=409,
            )
    return {"cli": request.app.state.story_cli.run(built.args).payload}
