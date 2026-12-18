"""Which LLM backends mnp-story can use now: asked, never worked out. PRD 12.3.

Whether a backend is usable is not a key in this server's environment: the
`anthropic` backend may take `ANTHROPIC_AUTH_TOKEN` or an `ant auth login`
profile instead, and a key is no use without the SDK. mnp-story answers it
with its free `providers --json`, by building each backend as a run does.
Asked again after `TTL_S` (keys and logins change under a running server),
by the Library's environment panel and the New story form's backend choice.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mnp_web.commands import RequestError, Roots, build_free
from mnp_web.programs import ProviderStatus, provider_status
from mnp_web.storycli import StoryCLI, StoryCLIError

#: How long one answer is shown before mnp-story is asked again.
TTL_S = 15.0

NOT_INSTALLED = (
    "mnp-story is not installed beside this server, so nobody can say whether "
    "it can use this backend"
)


def ask(cli: StoryCLI, roots: Roots) -> tuple[dict[str, dict] | None, str | None]:
    """mnp-story's entries by backend name, or None and why it could not say.

    Never raises: a page that shows the answer is served without it.
    """
    if not cli.installed:
        return None, NOT_INSTALLED
    try:
        built = build_free(
            cli.schema(), "providers", {}, roots=roots, managed={"as_json": True}
        )
        payload = cli.recent(built.args, max_age_s=TTL_S)
    except StoryCLIError as exc:
        if exc.error == "ProgramMissing":
            return None, NOT_INSTALLED
        return None, f"mnp-story could not say whether it can use it ({exc.error})"
    except RequestError:
        return None, (
            "this mnp-story cannot say whether it can use it: it has no `providers` "
            "command; upgrade it"
        )
    entries = {
        str(e["name"]): e
        for e in payload.get("providers") or []
        if isinstance(e, dict) and e.get("name")
    }
    return entries, None


def statuses(state) -> list[ProviderStatus]:
    """Every backend's status for a page, from `app.state`."""
    from mnp_web.launch import roots as roots_of

    cli = state.story_cli
    answer, why = ask(cli, roots_of(state.settings))
    return provider_status(cli.known_schema(), answer, unavailable=why)


def of(state, name: object) -> ProviderStatus | None:
    """The status of the backend `name` — a pre-flight's `estimate.backend`,
    which a review names as the one account the run bills — or None."""
    if not isinstance(name, str) or not name:
        return None
    return next((s for s in statuses(state) if s.name == name), None)


def of_config(state, schema: dict | None, config: Path | str) -> str | None:
    """The backend a `--config` file resolves to, as mnp-story reads it — its
    free `estimate --json --config` names it (`estimate.backend`) — or None
    when it cannot say. Never parsed here: which key sets the backend, and
    how a flag and an environment override it, are mnp-story's.

    Asked again only when the file changes (`StoryCLI.cached`)."""
    from mnp_web.launch import roots as roots_of

    cli: StoryCLI = state.story_cli
    path = Path(config)
    if not schema or not cli.installed or not path.is_file():
        return None
    try:
        built = build_free(
            schema,
            "estimate",
            {"config": str(path)},
            roots=roots_of(state.settings),
            managed={"as_json": True},
        )
        payload = cli.cached(built.args, watch=[path])
    except (RequestError, StoryCLIError):
        return None
    backend = (payload.get("estimate") or {}).get("backend")
    return backend if isinstance(backend, str) and backend else None


@dataclass(frozen=True)
class RunBackend:
    """The backend a run on a folder was given, as this server recorded it."""

    name: str
    #: The run that was given it.
    run_id: str
    command: str
    #: Where it was read: the run's own `--provider`, or its preset.
    via_preset: bool = False


def of_run(state, schema: dict | None, job) -> RunBackend | None:
    """The backend `job` billed: the `--provider` its request carried, else
    the one its pinned `--config` copy resolves to (`of_config`). None when
    neither says — a run this server did not record."""
    from mnp_web.runs import read_invocation

    if job is None:
        return None
    record = read_invocation(job) or {}
    options = (record.get("request") or {}).get("options") or {}
    given = options.get("provider")
    if isinstance(given, str) and given:
        return RunBackend(given, job.run_id, job.command)
    config = options.get("config")
    if isinstance(config, str) and config:
        resolved = of_config(state, schema, config)
        if resolved:
            return RunBackend(resolved, job.run_id, job.command, via_preset=True)
    return None


def of_folder(state, schema: dict | None, folder: Path) -> RunBackend | None:
    """The backend of the run that wrote `folder` — the latest `outline` or
    `generate` this server started on it (`launch.planned_by`) — or None
    when this server did not start one."""
    from mnp_web.launch import HISTORY_LIMIT, planned_by

    supervisor = getattr(state, "supervisor", None)
    if supervisor is None or not supervisor.started:
        return None
    job = planned_by(folder, supervisor.index.list(limit=HISTORY_LIMIT))
    return of_run(state, schema, job)


__all__ = [
    "NOT_INSTALLED",
    "TTL_S",
    "RunBackend",
    "ask",
    "of",
    "of_config",
    "of_folder",
    "of_run",
    "statuses",
]
