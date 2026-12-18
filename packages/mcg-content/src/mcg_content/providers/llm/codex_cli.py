"""Register the shared Codex client for Instagram."""

from mcg_content.providers.llm.base import register
from mcg_core.codex import Codex

register("codex_cli")(Codex)
