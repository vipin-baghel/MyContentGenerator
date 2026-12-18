"""`--help` shown as typed, by every console script.

Typer renders help as Rich markup, and Rich reads any `[...]` that looks like
a tag as one: an option's `help="... [default: the run's setting]"` lost the
bracketed part without a trace, so about ten options, `mnp-web serve --port`
and `--workspace` among them, showed no default at all. The text cannot be
escaped where it is written — `mnp-story schema --json` publishes each
option's help, and the web prints it on its forms, where a `\\[` would show —
so it is escaped where it is rendered, and only there.
"""

from __future__ import annotations

import typer.core
from rich.markup import escape
from typer.core import TyperCommand


class LiteralHelpCommand(TyperCommand):
    """A command whose help, and every parameter's, is printed as written.

    The help strings are escaped for the one rendering and put back after it,
    so anything else reading them — `schema`, a test — sees them unchanged.
    """

    def format_help(self, ctx, formatter) -> None:
        if self.rich_markup_mode != "rich" or not getattr(typer.core, "HAS_RICH", True):
            # Click's plain formatter prints text as it is; an escape would show.
            return super().format_help(ctx, formatter)
        saved = [(p, p.help) for p in self.params if getattr(p, "help", None)]
        own = self.help
        try:
            for param, text in saved:
                param.help = escape(text)
            if own:
                self.help = escape(own)
            return super().format_help(ctx, formatter)
        finally:
            for param, text in saved:
                param.help = text
            self.help = own


class LiteralHelpTyper(typer.Typer):
    """A `typer.Typer` whose commands are `LiteralHelpCommand` unless told otherwise."""

    def command(self, *args, **kwargs):
        if kwargs.get("cls") is None:
            kwargs["cls"] = LiteralHelpCommand
        return super().command(*args, **kwargs)


__all__ = ["LiteralHelpCommand", "LiteralHelpTyper"]
