"""`mnp-web` console script. PRD 12.8.

mnp-web serve --host 127.0.0.1 --port 8080 --stories-root stories/
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from mnp_core.infra.env import load_env
from mnp_core.infra.errors import MnpError, exit_code_for
from mnp_core.infra.help_text import LiteralHelpTyper


class _LiteralArgs(LiteralHelpTyper):
    """The console script, with every argument taken as typed.

    Click expands `~`, `$VAR`, `%VAR%` and globs in `sys.argv` on Windows
    unless told not to — a path or a password given on the command line is
    not a pattern, and no shell asked for it (mnp-story's console script
    takes the same care: a premise mentioning a variable reached the model
    with its value). Its help is shown as typed too (`LiteralHelpTyper`):
    `--port`'s `[default: 8080]` was read as Rich markup and dropped.
    """

    def __call__(self, *args, **kwargs):
        kwargs.setdefault("windows_expand_args", False)
        return super().__call__(*args, **kwargs)


app = _LiteralArgs(add_completion=False, no_args_is_help=True, help=__doc__)


@app.callback()
def main() -> None:
    """Local operator UI over mnp-story and mnp-produce."""


@app.command()
def serve(
    host: Annotated[
        str | None,
        typer.Option(help="Bind address. Anything but loopback needs MNP_WEB_AUTH_PASSWORD."),
    ] = None,
    port: Annotated[int | None, typer.Option(help="[default: 8080]")] = None,
    stories_root: Annotated[
        Path | None,
        typer.Option(help="Directory every bundle is read from and written under."),
    ] = None,
    workspace: Annotated[
        Path | None,
        typer.Option(help="Job index and run logs (PRD 5.5). [default: .mnp-web]"),
    ] = None,
    max_concurrent_runs: Annotated[int | None, typer.Option(help="1-4. [default: 1]")] = None,
    protected_names: Annotated[
        Path | None,
        typer.Option(
            help="Protected-names list every mnp-story this server runs is given "
            "(MNP_PROTECTED_NAMES). Unset, mnp-story looks from this directory."
        ),
    ] = None,
) -> None:
    """Serve the operator UI. Binds 127.0.0.1 unless told otherwise."""
    import os

    import uvicorn

    from mnp_web.app import create_app
    from mnp_web.settings import load_settings

    load_env()
    try:
        settings = load_settings(
            host=host,
            port=port,
            stories_root=stories_root,
            workspace=workspace,
            max_concurrent_runs=max_concurrent_runs,
            protected_names=protected_names,
        )
        web = create_app(settings)
        # Before binding, so a workspace another server holds is one clear
        # line and exit 2, not a traceback from inside uvicorn's startup. It
        # also re-adopts the runs the last server left (PRD 12.4); the app's
        # own startup finds this done and does nothing.
        web.state.supervisor.start()
    except MnpError as exc:
        typer.echo(f"{type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(exit_code_for(exc)) from exc

    typer.echo(
        f"mnp-web serving {settings.stories_root} on http://{settings.host}:{settings.port}"
    )
    typer.echo(f"  workspace {settings.workspace}; runs outlive this server, Ctrl-C stops it")
    if settings.protected_names is None and not os.environ.get("MNP_PROTECTED_NAMES"):
        # Said, not decided: which list mnp-story finds is its own discovery,
        # and the web does not repeat it.
        typer.echo(
            "  protected names: none configured for this server, so mnp-story looks for "
            f"config/protected_names.local.txt from {Path.cwd()}; with none there, "
            "Validate reports the name check as not run and new stories are refused. "
            "Pass --protected-names <file> or set MNP_PROTECTED_NAMES."
        )
    try:
        uvicorn.run(web, host=settings.host, port=settings.port, log_level="info")
    finally:
        # Never stops a run (NFR21): it only lets go of the workspace.
        web.state.supervisor.shutdown()
