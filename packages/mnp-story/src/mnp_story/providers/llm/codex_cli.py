"""Adapt the shared Codex transport to the story engine's accounting and retries."""

from copy import deepcopy
from dataclasses import asdict

from mnp_core.infra.errors import (
    ConfigError,
    ProviderBadResponse,
    ProviderError,
    ProviderTimeout,
)
from mnp_core.models.results import LLMResult, Usage

from mcg_core.codex import Codex
from mcg_core.infra import errors as shared
from mnp_story.providers.llm.base import register


def _strict_schema(schema: dict) -> dict:
    """Codex requires all declared properties, including nested model defaults."""

    def visit(node):
        node.pop("default", None)
        if node.get("type") == "object":
            fields = node.get("properties", {})
            node["required"] = list(fields)
            node["additionalProperties"] = False
            for field in fields.values():
                visit(field)
        if "items" in node:
            visit(node["items"])
        for option in node.get("anyOf", []):
            visit(option)

    result = deepcopy(schema)
    visit(result)
    return result


@register("codex_cli")
class StoryCodex:
    name = "codex_cli"

    def __init__(self, timeout_s=900, effort=None):
        try:
            self.client = Codex(timeout_s, effort)
        except shared.ConfigError as exc:
            raise ConfigError(str(exc)) from exc

    def complete_json(self, *, model, schema, **kwargs):
        if model.startswith(("claude-", "gemini-")):
            model = "codex-default"
        try:
            result = self.client.complete_json(
                model=model, schema=_strict_schema(schema), **kwargs
            )
        except shared.ConfigError as exc:
            raise ConfigError(str(exc)) from exc
        except shared.ProviderTimeout as exc:
            raise ProviderTimeout(str(exc)) from exc
        except shared.ProviderBadResponse as exc:
            raise ProviderBadResponse(str(exc)) from exc
        except shared.ProviderError as exc:
            raise ProviderError(str(exc)) from exc
        return LLMResult(result.data, Usage(**asdict(result.usage)), result.raw_text)
