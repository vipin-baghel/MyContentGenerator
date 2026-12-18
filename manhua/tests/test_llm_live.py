"""Live provider checks. Gated on RUN_LIVE_TESTS=1; never run in CI.

One small real call per backend, to catch the failure the recorded tests
structurally cannot: the Claude Code CLI changing its response envelope, or
the Claude API refusing the `anthropic` backend's request shape. Everything
else is covered offline in test_llm_providers.py and test_anthropic_sdk.py.

    RUN_LIVE_TESTS=1 .venv/Scripts/python.exe -m pytest tests/test_llm_live.py -s

The `anthropic` one also needs the SDK (`pip install 'mnp-story[anthropic]'`)
and credentials (`ANTHROPIC_API_KEY`, or an `ant auth login` profile), and is
skipped, saying which, without them. The `antigravity_cli` one needs `agy`
installed and signed in, and is skipped without it.
"""

from __future__ import annotations

import os

import pytest

from mnp_core.infra.errors import ConfigError
from mnp_story.providers.llm.claude_cli import ClaudeCLIProvider

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LIVE_TESTS") != "1",
    reason="live API test; set RUN_LIVE_TESTS=1 to run",
)

SCHEMA = {
    "type": "object",
    "required": ["title", "tier"],
    "properties": {
        "title": {"type": "string", "minLength": 3},
        "tier": {"enum": ["low", "mid", "high"]},
    },
    "additionalProperties": False,
}


@pytest.mark.live
def test_structured_output_round_trips_against_the_real_cli() -> None:
    provider = ClaudeCLIProvider()
    result = provider.complete_json(
        system="You invent names for fictional places. Reply only via the schema.",
        user="Invent one fictional mountain pass and rate its danger.",
        schema=SCHEMA,
        model="claude-haiku-4-5-20251001",
    )

    # Schema conformance: the CLI enforces it, so a failure here means the
    # --json-schema contract changed.
    assert set(result.data) == {"title", "tier"}
    assert result.data["tier"] in {"low", "mid", "high"}
    assert len(result.data["title"]) >= 3

    # Usage must be populated or cost tracking silently reports zero (NFR13).
    assert result.usage.output_tokens > 0
    assert result.usage.cost_usd > 0
    assert result.usage.model
    assert provider.last_session_id

    print(
        f"\nlive: cost=${result.usage.cost_usd:.4f} "
        f"in={result.usage.input_tokens} out={result.usage.output_tokens} "
        f"cache_write={result.usage.cache_write_tokens} "
        f"cache_read={result.usage.cached_input_tokens}"
    )


@pytest.mark.live
def test_structured_output_round_trips_against_the_claude_api() -> None:
    """One small call on the default model, in the backend's full request
    shape: `output_config` format and effort, adaptive thinking, streamed, the
    system prompt a cache breakpoint. At effort `low` it costs about a cent."""
    from mnp_story.providers.llm.anthropic_sdk import AnthropicProvider

    try:
        provider = AnthropicProvider(effort="low", timeout_s=300)
    except ConfigError as exc:  # no SDK, or no credentials: say which
        pytest.skip(str(exc))

    result = provider.complete_json(
        system="You invent names for fictional places. Reply only via the schema.",
        user="Invent one fictional mountain pass and rate its danger.",
        # Typed as every prompted schema is (`json_schema_for`), bound included.
        schema={
            **SCHEMA,
            "properties": {
                "title": {"type": "string", "minLength": 3},
                "tier": {"type": "string", "enum": ["low", "mid", "high"]},
            },
        },
        model="claude-opus-5-5",
    )

    # `minLength` is not sent (the grammar has no string bounds), so only the
    # shape is the API's promise; the length is checked as Pydantic would.
    assert set(result.data) == {"title", "tier"}
    assert result.data["tier"] in {"low", "mid", "high"}
    assert result.data["title"].strip()

    # The API reports tokens, not dollars: a zero here means the price table
    # lost the model, and a ceiling that can never trip (NFR13).
    assert result.usage.output_tokens > 0
    assert result.usage.cost_usd > 0
    assert result.usage.model == "claude-opus-5-5"

    print(
        f"\nlive anthropic: cost=${result.usage.cost_usd:.4f} "
        f"in={result.usage.input_tokens} out={result.usage.output_tokens} "
        f"cache_write={result.usage.cache_write_tokens} "
        f"cache_read={result.usage.cached_input_tokens} "
        f"latency={result.usage.latency_ms}ms"
    )


@pytest.mark.live
def test_structured_output_round_trips_against_antigravity() -> None:
    """One small call through `agy` on the backend's default model, as a run
    makes it: the tool-less agent in an empty sandbox, the prompt on stdin.
    agy reports tokens and no cost, so the call is booked as of unknown cost
    (`partial`), never as free. Billed to the Antigravity login."""
    from mnp_story.providers.llm.antigravity_cli import DEFAULT_MODEL, AntigravityCLIProvider

    try:
        provider = AntigravityCLIProvider(timeout_s=300)
    except ConfigError as exc:  # agy not installed
        pytest.skip(str(exc))

    result = provider.complete_json(
        system="You invent names for fictional places. Reply only via the schema.",
        user="Invent one fictional mountain pass and rate its danger.",
        schema={
            **SCHEMA,
            "properties": {
                "title": {"type": "string"},
                "tier": {"type": "string", "enum": ["low", "mid", "high"]},
            },
        },
        model=DEFAULT_MODEL,
    )

    assert set(result.data) == {"title", "tier"}
    assert result.data["tier"] in {"low", "mid", "high"}
    assert result.data["title"].strip()
    assert result.usage.input_tokens > 0
    assert result.usage.output_tokens > 0
    assert result.usage.partial is True and result.usage.cost_usd == 0.0
    assert result.usage.model

    print(
        f"\nlive antigravity: model={result.usage.model} "
        f"in={result.usage.input_tokens} out={result.usage.output_tokens} "
        f"cache_read={result.usage.cached_input_tokens} "
        f"latency={result.usage.latency_ms}ms data={result.data}"
    )
