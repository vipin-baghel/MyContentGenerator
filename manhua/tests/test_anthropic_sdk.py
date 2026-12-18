"""The `anthropic` backend: the Claude API through the Anthropic SDK. PRD 4.8.

Rebuilt for the current request shape after it was refused for a release:
it sent `temperature` and a forced `tool_choice` (400s on Opus 5.5 / Opus 5 /
Sonnet 5), capped output at 8,000 tokens (a chapter's reasoning alone is
more), sent no effort (Opus 5.5 then runs at `medium`), and had never made a
call. Everything here is offline and needs neither the SDK nor a key:

* `fake_sdk` stands in for the `anthropic` module — its client class and its
  exception tree, recorded from anthropic 1.x. When the real SDK is
  installed, `TestTheRealSDK` checks that record against it, and drives the
  real client over a mock HTTP transport (still no network).
* `Recorded` answers `messages.stream` with replies in the Messages API's own
  wire shape, which `TestTheRealSDK` validates as real `Message` objects.

The one live call is `tests/test_llm_live.py`, behind RUN_LIVE_TESTS=1.
"""

from __future__ import annotations

import json
import os
import sys
import types
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import (
    BAD_RESPONSE_ATTEMPTS,
    RETRYABLE,
    ConfigError,
    ProviderAuthError,
    ProviderBadResponse,
    ProviderError,
    ProviderQuotaExceeded,
    ProviderRateLimit,
    ProviderServerError,
    ProviderTimeout,
)
from mnp_core.infra.retry import RetryConfig
from mnp_story.providers.llm import anthropic_sdk
from mnp_story.providers.llm.anthropic_sdk import (
    MAX_TOKENS,
    MAX_TOKENS_DEEP,
    PRICES,
    AnthropicProvider,
    structured_schema,
    system_blocks,
)

SYSTEM = "You design settings for serialised fantasy stories. Reply only as the schema."
USER = "Invent one mountain pass for a caravan story."
SCHEMA = {
    "type": "object",
    "required": ["title"],
    "properties": {"title": {"type": "string", "minLength": 3, "description": "A name."}},
    "additionalProperties": False,
}
REPLY = {"title": "The Salt Road"}
NO_RETRY_WAIT = RetryConfig(max_attempts=3, initial_wait_s=0, max_wait_s=0, jitter_s=0)


# -- the SDK, as recorded -----------------------------------------------------


def fake_sdk(version: str = "1.8.0") -> types.ModuleType:
    """The parts of the `anthropic` module the backend touches, by name.

    The exception tree is anthropic 1.x's, parent for parent: `TestTheRealSDK`
    holds this record to the installed SDK when there is one.
    """
    sdk = types.ModuleType("anthropic")
    sdk.__version__ = version

    class AnthropicError(Exception):
        pass

    class APIError(AnthropicError):
        def __init__(self, message: str, *, body: object = None) -> None:
            super().__init__(message)
            self.message = message
            self.body = body

    class APIStatusError(APIError):
        status_code = 0

        def __init__(
            self,
            message: str = "",
            *,
            status_code: int | None = None,
            body: object = None,
            headers: dict | None = None,
            request_id: str | None = None,
        ) -> None:
            super().__init__(message or f"Error code: {status_code}", body=body)
            if status_code is not None:
                self.status_code = status_code
            self.response = SimpleNamespace(headers=headers or {})
            self.request_id = request_id
            error = body.get("error") if isinstance(body, dict) else None
            self.type = error.get("type") if isinstance(error, dict) else None

    def status(name: str, code: int) -> type:
        return type(name, (APIStatusError,), {"status_code": code})

    class APIConnectionError(APIError):
        def __init__(self, message: str = "Connection error.") -> None:
            super().__init__(message)

    class APITimeoutError(APIConnectionError):
        def __init__(self) -> None:
            super().__init__("Request timed out or interrupted.")

    class APIResponseValidationError(APIError):
        pass

    class CredentialsError(AnthropicError):
        pass

    class Anthropic:
        """Resolves credentials as the SDK does, and refuses to be called."""

        def __init__(self, *, api_key=None, auth_token=None, **options) -> None:
            self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY") or None
            self.auth_token = auth_token or os.environ.get("ANTHROPIC_AUTH_TOKEN") or None
            self.credentials = options.pop("credentials", None)
            self.options = options
            self.messages = SimpleNamespace(stream=self._refuse)

        @staticmethod
        def _refuse(**request):
            raise AssertionError("a test reached the fake SDK's network")

    for cls in (
        AnthropicError,
        APIError,
        APIStatusError,
        APIConnectionError,
        APITimeoutError,
        APIResponseValidationError,
        CredentialsError,
        Anthropic,
    ):
        setattr(sdk, cls.__name__, cls)
    for name, code in {
        "BadRequestError": 400,
        "AuthenticationError": 401,
        "PermissionDeniedError": 403,
        "NotFoundError": 404,
        "ConflictError": 409,
        "RequestTooLargeError": 413,
        "UnprocessableEntityError": 422,
        "RateLimitError": 429,
        "InternalServerError": 500,
        "ServiceUnavailableError": 503,
        "DeadlineExceededError": 504,
        "OverloadedError": 529,
    }.items():
        setattr(sdk, name, status(name, code))
    return sdk


@pytest.fixture
def sdk(monkeypatch) -> types.ModuleType:
    """The recorded SDK, installed where `import anthropic` finds it."""
    module = fake_sdk()
    monkeypatch.setitem(sys.modules, "anthropic", module)
    return module


# -- replies, as the Messages API sends them ----------------------------------

USAGE = {
    "input_tokens": 812,
    "output_tokens": 2_406,
    "cache_creation_input_tokens": 1_530,
    "cache_read_input_tokens": 0,
}


def message(
    text: str | None = json.dumps(REPLY),
    *,
    stop: str = "end_turn",
    usage: dict | None = None,
    details: dict | None = None,
    model: str = "claude-opus-5-5",
) -> dict:
    """One reply in the wire shape: adaptive thinking (its text omitted, as
    the current models default to), then the JSON as a text block."""
    content: list[dict] = [{"type": "thinking", "thinking": "", "signature": "EqQBCgIYAhIM"}]
    if text is not None:
        content.append({"type": "text", "text": text})
    return {
        "id": "msg_01XFDUDYJgAACzvnptvVoYEL",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "stop_details": details,
        "usage": usage or dict(USAGE),
    }


def namespace(value):
    """A wire dict as attribute access, the way the SDK's models read."""
    if isinstance(value, dict):
        return SimpleNamespace(**{k: namespace(v) for k, v in value.items()})
    if isinstance(value, list):
        return [namespace(v) for v in value]
    return value


class Reply:
    """What one stream delivers: events, then the final message or an error."""

    def __init__(
        self, final: dict | object, *, events: int = 4, then=None, started: dict | None = None
    ) -> None:
        self.final = namespace(final) if isinstance(final, dict) else final
        self.events = [SimpleNamespace(type="content_block_delta")] * events
        self.then = then
        #: `message_start`'s usage, which the SDK's stream snapshot carries
        #: from the first event on; None for a stream that never began.
        self.started = started


class Recorded:
    """A client that only streams, answering from recorded replies.

    It has no `messages.create`: a backend that stopped streaming would fail
    here rather than quietly risk an HTTP timeout on a chapter.
    """

    def __init__(self, *replies) -> None:
        self.replies = list(replies)
        self.requests: list[dict] = []
        self.managers: list[_Manager] = []
        self.messages = SimpleNamespace(stream=self.stream)

    def stream(self, **request):
        self.requests.append(request)
        manager = _Manager(self.replies.pop(0))
        self.managers.append(manager)
        return manager

    @property
    def request(self) -> dict:
        return self.requests[-1]


class _Manager:
    def __init__(self, reply) -> None:
        self.reply = reply
        self.closed = False

    def __enter__(self):
        if isinstance(self.reply, BaseException):
            raise self.reply  # the HTTP request itself was answered with an error
        return _Stream(self.reply)

    def __exit__(self, *exc) -> bool:
        self.closed = True
        return False


class _Stream:
    def __init__(self, reply: Reply) -> None:
        self.reply = reply
        self._snapshot = None

    @property
    def current_message_snapshot(self):
        # anthropic 1.x asserts a snapshot exists, i.e. an event arrived.
        assert self._snapshot is not None
        return self._snapshot

    def __iter__(self):
        for event in self.reply.events:
            if self.reply.started is not None and self._snapshot is None:
                self._snapshot = SimpleNamespace(usage=namespace(self.reply.started))
            yield event
        if self.reply.then is not None:
            raise self.reply.then

    def get_final_message(self):
        return self.reply.final


def backend(sdk, *replies, **options) -> tuple[AnthropicProvider, Recorded]:
    client = Recorded(*replies)
    return AnthropicProvider(client=client, **options), client


def call(provider: AnthropicProvider, model: str = "claude-opus-5-5", **kwargs):
    return provider.complete_json(
        system=kwargs.pop("system", SYSTEM),
        user=kwargs.pop("user", USER),
        schema=kwargs.pop("schema", SCHEMA),
        model=model,
        **kwargs,
    )


# -- the request --------------------------------------------------------------

CURRENT_MODELS = ["claude-opus-5-5", "claude-opus-5", "claude-sonnet-5", "claude-fable-5-1"]
HAIKU_MODELS = ["claude-haiku-4-5", "claude-haiku-4-5-20251001"]


class TestTheRequest:
    def test_the_default_models_request(self, sdk) -> None:
        provider, client = backend(sdk, Reply(message()))
        call(provider)
        assert client.request == {
            "model": "claude-opus-5-5",
            "max_tokens": MAX_TOKENS,
            "messages": [{"role": "user", "content": USER}],
            "output_config": {
                "format": {"type": "json_schema", "schema": structured_schema(SCHEMA)},
                "effort": "high",
            },
            "system": [
                {"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}
            ],
            "thinking": {"type": "adaptive"},
        }

    @pytest.mark.parametrize("model", CURRENT_MODELS + HAIKU_MODELS)
    def test_nothing_the_current_models_reject(self, sdk, model) -> None:
        """Each of these is a 400 on Opus 5.5, and `temperature` was sent on
        every call the old backend made."""
        provider, client = backend(sdk, Reply(message(model=model)))
        call(provider, model, temperature=0.7)
        for refused in (
            "temperature",
            "top_p",
            "top_k",
            "tool_choice",
            "tools",
            "output_format",
        ):
            assert refused not in client.request, refused
        assert client.request.get("thinking", {}).get("type") not in ("disabled", "enabled")
        assert "budget_tokens" not in json.dumps(client.request)

    @pytest.mark.parametrize("model", CURRENT_MODELS)
    def test_current_models_think_adaptively_at_the_runs_effort(self, sdk, model) -> None:
        provider, client = backend(sdk, Reply(message(model=model)), effort="medium")
        call(provider, model)
        assert client.request["thinking"] == {"type": "adaptive"}
        assert client.request["output_config"]["effort"] == "medium"

    @pytest.mark.parametrize("model", HAIKU_MODELS)
    def test_haiku_is_sent_neither_effort_nor_thinking(self, sdk, model) -> None:
        """Haiku 4.5 answers `effort` with an error and has no adaptive mode."""
        provider, client = backend(sdk, Reply(message(model=model)), effort="max")
        call(provider, model)
        assert "effort" not in client.request["output_config"]
        assert "thinking" not in client.request
        assert client.request["max_tokens"] == 64_000
        assert client.request["output_config"]["format"]["type"] == "json_schema"

    def test_effort_is_always_sent_even_when_nobody_names_one(self, sdk) -> None:
        """Opus 5.5's own default is `medium`, one below what was measured."""
        from mnp_story.runner import DEFAULT_EFFORT

        assert anthropic_sdk.DEFAULT_EFFORT == DEFAULT_EFFORT
        for effort in (None, ""):
            provider, client = backend(sdk, Reply(message()), effort=effort)
            call(provider)
            assert client.request["output_config"]["effort"] == DEFAULT_EFFORT

    def test_the_effort_levels_are_the_cli_backends(self) -> None:
        """One `--effort` means the same on either backend."""
        from mnp_story.providers.llm.claude_cli import EFFORT_LEVELS

        assert anthropic_sdk.EFFORT_LEVELS == EFFORT_LEVELS

    def test_an_effort_typo_is_refused_before_any_call(self, sdk) -> None:
        with pytest.raises(ConfigError, match="effort must be one of"):
            AnthropicProvider(client=Recorded(), effort="hihg")

    @pytest.mark.parametrize(
        ("effort", "ceiling"),
        [
            ("low", MAX_TOKENS),
            ("high", MAX_TOKENS),
            ("xhigh", MAX_TOKENS_DEEP),
            ("max", MAX_TOKENS_DEEP),
        ],
    )
    def test_room_for_a_chapters_reasoning(self, sdk, effort, ceiling) -> None:
        """The old 8,000-token cap cut chapters off; deeper effort reasons longer."""
        provider, client = backend(sdk, Reply(message()), effort=effort)
        call(provider)
        assert client.request["max_tokens"] == ceiling
        assert ceiling >= 64_000

    def test_a_callers_cap_is_honoured_within_the_models(self, sdk) -> None:
        provider, client = backend(
            sdk, Reply(message()), Reply(message(model="claude-haiku-4-5"))
        )
        call(provider, max_output_tokens=4_000)
        assert client.request["max_tokens"] == 4_000
        call(provider, "claude-haiku-4-5", max_output_tokens=500_000)
        assert client.request["max_tokens"] == 64_000

    def test_it_streams(self, sdk) -> None:
        """The recorded client has no `create`, and the stream was closed."""
        provider, client = backend(sdk, Reply(message()))
        call(provider)
        assert not hasattr(client.messages, "create")
        assert client.managers[0].closed
        assert "stream" not in client.request, "the SDK's stream() sets it itself"


class TestTheSystemPrompt:
    def test_the_chapter_pass_sends_its_prompt_once(self, sdk) -> None:
        """It passes the same text as `system` and `cache_prefix`; the old
        backend sent it twice."""
        provider, client = backend(sdk, Reply(message()))
        call(provider, cache_prefix=SYSTEM)
        assert client.request["system"] == [
            {"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}
        ]

    def test_a_prefix_is_the_breakpoint_and_the_rest_follows_it(self) -> None:
        blocks = system_blocks(SYSTEM + " Today: arc two.", SYSTEM)
        assert blocks == [
            {"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": " Today: arc two."},
        ]

    def test_a_separate_prefix_goes_first(self) -> None:
        blocks = system_blocks("Per call.", "Stable.")
        assert [b["text"] for b in blocks] == ["Stable.", "Per call."]
        assert "cache_control" in blocks[0] and "cache_control" not in blocks[1]

    def test_no_system_prompt_sends_no_empty_block(self, sdk) -> None:
        """An empty text block is a 400."""
        provider, client = backend(sdk, Reply(message()))
        call(provider, system="")
        assert "system" not in client.request
        assert system_blocks("   ", None) == []


class TestTheSchemaSent:
    """`claude_cli` gets the relaxed schema; this backend a copy fitted to the
    structured-outputs grammar."""

    def test_unsupported_keywords_are_dropped_on_a_copy(self) -> None:
        schema = {
            "type": "object",
            "required": ["title", "tier", "tags"],
            "properties": {
                "title": {"type": "string", "minLength": 3, "maxLength": 60, "default": ""},
                "tier": {"const": "S"},
                "tags": {"type": "array", "items": {"type": "string"}, "minItems": 4},
                "when": {"type": "string", "format": "date-time"},
                "odd": {"type": "string", "format": "slug"},
                "score": {"type": "integer", "minimum": 1, "maximum": 10},
            },
        }
        before = json.dumps(schema, sort_keys=True)
        fitted = structured_schema(schema)
        assert json.dumps(schema, sort_keys=True) == before, "the caller's schema is untouched"
        props = fitted["properties"]
        assert props["title"] == {"type": "string"}
        assert props["tier"] == {"enum": ["S"]}
        assert props["tags"] == {"type": "array", "items": {"type": "string"}}
        assert props["when"] == {"type": "string", "format": "date-time"}
        assert props["odd"] == {"type": "string"}
        assert props["score"] == {"type": "integer"}
        assert fitted["additionalProperties"] is False
        assert fitted["required"] == ["title", "tier", "tags"]

    def test_fields_named_like_keywords_survive(self) -> None:
        """Properties-aware, as `mnp_story.schemas` must be: a field called
        `default` or `pattern` is a field, not a keyword to drop."""
        schema = {
            "type": "object",
            "required": ["default", "pattern", "minimum"],
            "properties": {
                "default": {"type": "string"},
                "pattern": {"type": "string"},
                "minimum": {"type": "integer"},
            },
        }
        fitted = structured_schema(schema)
        assert set(fitted["properties"]) == {"default", "pattern", "minimum"}

    def test_every_object_is_closed_and_a_map_is_refused(self) -> None:
        nested = {"type": "object", "properties": {"a": {"type": "object", "properties": {}}}}
        fitted = structured_schema(nested)
        assert fitted["additionalProperties"] is False
        assert fitted["properties"]["a"]["additionalProperties"] is False
        with pytest.raises(ConfigError, match="map"):
            structured_schema({"type": "object", "additionalProperties": {"type": "string"}})

    def test_one_of_is_sent_as_any_of(self) -> None:
        fitted = structured_schema({"oneOf": [{"type": "string"}, {"type": "null"}]})
        assert fitted == {"anyOf": [{"type": "string"}, {"type": "null"}]}

    def test_every_prompted_schema_fits(self) -> None:
        """Every model a pass sends: only grammar keywords, every object
        closed, nothing required that is not there."""
        from tests.test_schemas import PROMPTED_MODELS

        from mnp_story.schemas import find_dangling_required, json_schema_for

        def walk(node, *, is_schema=True):
            if isinstance(node, list):
                for item in node:
                    walk(item, is_schema=is_schema)
            elif isinstance(node, dict):
                if not is_schema:
                    for sub in node.values():
                        walk(sub)
                    return
                assert set(node) <= anthropic_sdk._GRAMMAR_KEYS - {"const", "oneOf"}, node
                if node.get("type") == "object":
                    assert node["additionalProperties"] is False
                for key, value in node.items():
                    walk(value, is_schema=key not in ("properties", "$defs"))

        for model in PROMPTED_MODELS:
            relaxed = json_schema_for(model)
            before = json.dumps(relaxed, sort_keys=True)
            fitted = structured_schema(relaxed)
            walk(fitted)
            assert find_dangling_required(fitted) == [], model.__name__
            assert json.dumps(relaxed, sort_keys=True) == before, "claude_cli's copy moved"


# -- the response -------------------------------------------------------------


class TestTheResponse:
    def test_the_json_and_what_it_cost(self, sdk) -> None:
        provider, _ = backend(sdk, Reply(message()))
        result = call(provider)
        assert result.data == REPLY
        assert result.raw_text == json.dumps(REPLY)
        usage = result.usage
        assert (usage.input_tokens, usage.output_tokens) == (812, 2_406)
        assert usage.cache_write_tokens == 1_530
        assert usage.cached_input_tokens == 0
        assert usage.model == "claude-opus-5-5"
        # 812 in at $4, 1,530 written at $5, 2,406 out at $20, per million.
        assert usage.cost_usd == pytest.approx(0.0032480 + 0.00765 + 0.04812)

    def test_thinking_blocks_are_not_the_answer(self, sdk) -> None:
        reply = message()
        reply["content"].insert(1, {"type": "thinking", "thinking": "", "signature": "x"})
        provider, _ = backend(sdk, Reply(reply))
        assert call(provider).data == REPLY

    def test_a_truncated_reply_is_a_bad_response_that_was_paid_for(self, sdk) -> None:
        reply = message(
            '{"title": "The Sa', stop="max_tokens", usage={**USAGE, "output_tokens": 64_000}
        )
        provider, _ = backend(sdk, Reply(reply))
        with pytest.raises(ProviderBadResponse, match="max_tokens") as caught:
            call(provider)
        assert caught.value.usage.output_tokens == 64_000
        assert caught.value.usage.cost_usd > 1.2

    def test_a_refusal_says_so_and_is_not_retried(self, sdk) -> None:
        details = {"type": "refusal", "category": "cyber", "explanation": "declined"}
        provider, _ = backend(sdk, Reply(message(None, stop="refusal", details=details)))
        with pytest.raises(ProviderError) as caught:
            call(provider)
        assert not isinstance(caught.value, RETRYABLE)
        assert "refusal" in str(caught.value) and "'cyber'" in str(caught.value)
        assert "no other model is substituted" in str(caught.value)
        assert caught.value.usage.cost_usd > 0

    def test_malformed_json_is_a_bad_response_with_its_usage(self, sdk) -> None:
        provider, _ = backend(sdk, Reply(message("not json at all")))
        with pytest.raises(ProviderBadResponse, match="not JSON") as caught:
            call(provider)
        assert caught.value.usage.output_tokens == 2_406

    @pytest.mark.parametrize("text", ['["a list"]', '"a string"', "7"])
    def test_json_that_is_not_an_object(self, sdk, text) -> None:
        provider, _ = backend(sdk, Reply(message(text)))
        with pytest.raises(ProviderBadResponse, match="JSON object") as caught:
            call(provider)
        assert caught.value.usage is not None

    def test_no_text_block(self, sdk) -> None:
        provider, _ = backend(sdk, Reply(message(None)))
        with pytest.raises(ProviderBadResponse, match="no text block") as caught:
            call(provider)
        assert caught.value.usage.cost_usd > 0

    def test_a_prompt_too_long_for_the_window_is_permanent(self, sdk) -> None:
        provider, _ = backend(sdk, Reply(message(None, stop="model_context_window_exceeded")))
        with pytest.raises(ProviderError) as caught:
            call(provider)
        assert not isinstance(caught.value, RETRYABLE)
        assert caught.value.usage is not None

    @pytest.mark.parametrize("stop", ["pause_turn", "stop_sequence", "tool_use", None])
    def test_any_other_stop_is_a_bad_response(self, sdk, stop) -> None:
        provider, _ = backend(sdk, Reply(message(stop=stop)))
        with pytest.raises(ProviderBadResponse, match="stop_reason"):
            call(provider)

    def test_bad_replies_reach_the_books_and_stop_after_one_retry(self, sdk) -> None:
        """`call_counted` books each failure at the usage it carries, and cuts
        a malformed reply off after its one retry."""
        from mnp_story.generate import call_counted

        replies = [Reply(message("nope")) for _ in range(5)]
        provider, client = backend(sdk, *replies)
        costs = CostTracker()
        with pytest.raises(ProviderError, match="malformed reply twice"):
            call_counted(
                lambda: call(provider), costs=costs, stage="chapter", retry=NO_RETRY_WAIT
            )
        assert len(client.requests) == BAD_RESPONSE_ATTEMPTS
        assert costs.failed_calls == BAD_RESPONSE_ATTEMPTS
        assert costs.unknown_cost_calls == 0
        assert costs.total_usd == pytest.approx(2 * call_cost("claude-opus-5-5", USAGE))


def call_cost(model: str, usage: dict) -> float:
    inp, out, read = PRICES[model]
    return (
        usage["input_tokens"] * inp
        + usage["cache_creation_input_tokens"] * inp * 1.25
        + usage["cache_read_input_tokens"] * read
        + usage["output_tokens"] * out
    ) / 1_000_000


#: One of each kind of token the API bills, in different amounts.
TOKENS = {
    "input_tokens": 1_000,
    "output_tokens": 2_000,
    "cache_creation_input_tokens": 3_000,
    "cache_read_input_tokens": 4_000,
}


class TestUsageToCost:
    """The API reports tokens, not dollars, so the price table is the bill."""

    @pytest.mark.parametrize(
        ("model", "inp", "out", "read"),
        [
            ("claude-opus-5-5", 4.0, 20.0, 0.20),
            ("claude-opus-5", 5.0, 25.0, 0.50),
            ("claude-sonnet-5", 2.0, 10.0, 0.20),
            ("claude-haiku-4-5", 1.0, 5.0, 0.10),
            ("claude-haiku-4-5-20251001", 1.0, 5.0, 0.10),
            ("claude-fable-5-1", 10.0, 50.0, 0.25),
        ],
    )
    def test_each_model_at_list(self, sdk, model, inp, out, read) -> None:
        provider, _ = backend(sdk, Reply(message(model=model, usage=dict(TOKENS))))
        usage = call(provider, model).usage
        expected = (1_000 * inp + 3_000 * inp * 1.25 + 4_000 * read + 2_000 * out) / 1e6
        assert usage.cost_usd == pytest.approx(expected)
        assert usage.cached_input_tokens == 4_000
        assert usage.cache_write_tokens == 3_000
        assert usage.input_tokens == 1_000, "the uncached remainder, as on claude_cli"


# -- failures -----------------------------------------------------------------


def body(kind: str) -> dict:
    return {"type": "error", "error": {"type": kind, "message": "recorded"}}


class TestErrors:
    """The SDK's own retries are off, so this mapping is the whole policy."""

    def raised(self, sdk, error, *, events: int = 0):
        reply = Reply(message(), events=events, then=error) if events else error
        provider, _ = backend(sdk, reply)
        with pytest.raises(Exception) as caught:
            call(provider)
        return caught.value

    def test_a_bad_request_is_permanent_and_free(self, sdk) -> None:
        exc = self.raised(sdk, sdk.BadRequestError(body=body("invalid_request_error")))
        assert type(exc) is ProviderError
        assert exc.usage is not None and exc.usage.cost_usd == 0

    @pytest.mark.parametrize("name", ["AuthenticationError", "PermissionDeniedError"])
    def test_credentials_are_never_retried(self, sdk, name) -> None:
        exc = self.raised(sdk, getattr(sdk, name)())
        assert isinstance(exc, ProviderAuthError)
        assert not isinstance(exc, RETRYABLE)

    def test_an_unknown_model_is_configuration(self, sdk) -> None:
        exc = self.raised(sdk, sdk.NotFoundError(body=body("not_found_error")))
        assert isinstance(exc, ConfigError)
        assert "claude-opus-5-5" in str(exc)

    def test_a_rate_limit_honours_retry_after(self, sdk) -> None:
        error = sdk.RateLimitError(body=body("rate_limit_error"), headers={"retry-after": "7"})
        exc = self.raised(sdk, error)
        assert isinstance(exc, ProviderRateLimit) and exc.retry_after_s == 7.0
        assert exc.usage.cost_usd == 0

    @pytest.mark.parametrize(
        ("name", "code"),
        [
            ("InternalServerError", 500),
            ("ServiceUnavailableError", 503),
            ("OverloadedError", 529),
            ("ConflictError", 409),
        ],
    )
    def test_server_trouble_is_retried(self, sdk, name, code) -> None:
        exc = self.raised(sdk, getattr(sdk, name)(status_code=code))
        assert isinstance(exc, ProviderServerError) and isinstance(exc, RETRYABLE)
        assert exc.usage.cost_usd == 0, "an HTTP error answer generated nothing"

    def test_a_request_timeout_status_is_a_timeout(self, sdk) -> None:
        assert isinstance(
            self.raised(sdk, sdk.APIStatusError(status_code=408)), ProviderTimeout
        )

    @pytest.mark.parametrize("name", ["RequestTooLargeError", "UnprocessableEntityError"])
    def test_other_client_errors_are_permanent(self, sdk, name) -> None:
        exc = self.raised(sdk, getattr(sdk, name)())
        assert isinstance(exc, ProviderError) and not isinstance(exc, RETRYABLE)

    def test_an_account_that_cannot_pay_is_a_quota(self, sdk) -> None:
        exc = self.raised(sdk, sdk.APIStatusError(status_code=402, body=body("billing_error")))
        assert isinstance(exc, ProviderQuotaExceeded)
        # An HTTP error answer generated nothing: a known $0, not a call of
        # unknown cost that flags the whole spend as a floor.
        assert exc.usage is not None and exc.usage.cost_usd == 0

    def test_a_402_is_booked_as_free_not_unknown(self, sdk) -> None:
        from mnp_story.generate import call_counted

        provider, _ = backend(
            sdk, sdk.APIStatusError(status_code=402, body=body("billing_error"))
        )
        costs = CostTracker()
        with pytest.raises(ProviderQuotaExceeded):
            call_counted(
                lambda: call(provider), costs=costs, stage="chapter", retry=NO_RETRY_WAIT
            )
        assert (costs.failed_calls, costs.unknown_cost_calls, costs.total_usd) == (1, 0, 0.0)

    def test_a_stream_cut_off_mid_reply_books_its_prompt_as_a_floor(self, sdk) -> None:
        """The snapshot holds `message_start`'s usage — the prompt. The output
        generated so far is not in it (it comes in `message_delta`, at the
        end), so the call is booked at least at its prompt and still counted
        as one of unknown cost."""
        from mnp_story.generate import call_counted

        prompt = {**TOKENS, "output_tokens": 1}
        dropped = Reply(message(), events=3, then=sdk.APIConnectionError(), started=prompt)
        ticks = iter(range(0, 10_000, 100))
        timed_out = Reply(message(), events=50, started=prompt)
        provider, _ = backend(sdk, dropped, timed_out, timeout_s=250, clock=lambda: next(ticks))
        costs = CostTracker()
        attempts = RetryConfig(max_attempts=2, initial_wait_s=0, max_wait_s=0, jitter_s=0)
        with pytest.raises(ProviderTimeout) as caught:
            call_counted(lambda: call(provider), costs=costs, stage="chapter", retry=attempts)
        assert caught.value.usage.partial
        floor = call_cost("claude-opus-5-5", prompt)
        assert costs.failed_calls == 2
        assert costs.unknown_cost_calls == 2, "the output side is still unknown"
        assert costs.total_usd == pytest.approx(2 * floor), "but the prompt is counted"

    def test_a_stream_that_never_began_is_of_unknown_cost(self, sdk) -> None:
        exc = self.raised(sdk, sdk.APIConnectionError(), events=0)
        assert exc.usage is None

    def test_a_timeout_or_a_dropped_connection_is_of_unknown_cost(self, sdk) -> None:
        timeout = self.raised(sdk, sdk.APITimeoutError())
        assert isinstance(timeout, ProviderTimeout) and timeout.usage is None
        dropped = self.raised(sdk, sdk.APIConnectionError(), events=3)
        assert isinstance(dropped, ProviderServerError) and dropped.usage is None

    def test_an_error_event_mid_stream_is_classified_by_its_type(self, sdk) -> None:
        """It arrives with the stream's own status, 200."""
        overloaded = sdk.APIStatusError(status_code=200, body=body("overloaded_error"))
        exc = self.raised(sdk, overloaded, events=5)
        assert isinstance(exc, ProviderServerError) and exc.usage is None
        refused = sdk.APIStatusError(status_code=200, body=body("invalid_request_error"))
        assert type(self.raised(sdk, refused, events=5)) is ProviderError

    def test_the_request_id_is_kept_for_support(self, sdk) -> None:
        exc = self.raised(sdk, sdk.InternalServerError(status_code=500, request_id="req_011X"))
        assert "req_011X" in str(exc)

    def test_the_timeout_bounds_the_whole_streamed_call(self, sdk) -> None:
        ticks = iter(range(0, 10_000, 100))
        provider, client = backend(
            sdk, Reply(message(), events=50), timeout_s=250, clock=lambda: next(ticks)
        )
        with pytest.raises(ProviderTimeout, match="250s") as caught:
            call(provider)
        assert caught.value.usage is None
        assert client.managers[0].closed

    def test_a_bug_is_not_a_provider_failure(self, sdk) -> None:
        """Only the SDK's errors are mapped; anything else is left to surface."""
        provider, _ = backend(sdk, ValueError("a bug"))
        with pytest.raises(ValueError, match="a bug"):
            call(provider)


# -- building it --------------------------------------------------------------


class TestConstruction:
    def test_without_the_sdk_it_names_the_extra_and_the_alternative(self, monkeypatch) -> None:
        monkeypatch.setitem(sys.modules, "anthropic", None)
        with pytest.raises(ConfigError) as caught:
            AnthropicProvider()
        assert "pip install 'mnp-story[anthropic]'" in str(caught.value)
        assert "claude_cli" in str(caught.value)

    def test_an_sdk_too_old_for_output_config_is_refused(self, monkeypatch) -> None:
        monkeypatch.setitem(sys.modules, "anthropic", fake_sdk("0.40.0"))
        with pytest.raises(ConfigError, match=r"1\.0 or newer"):
            AnthropicProvider()

    def test_no_credentials_names_the_key_and_the_login(self, sdk, monkeypatch) -> None:
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
            monkeypatch.delenv(name, raising=False)
        with pytest.raises(ConfigError) as caught:
            AnthropicProvider()
        assert "ANTHROPIC_API_KEY" in str(caught.value)
        assert "ant auth login" in str(caught.value)
        assert "claude_cli" in str(caught.value)

    @pytest.mark.parametrize("found", ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"])
    def test_the_sdk_finds_the_credentials(self, sdk, monkeypatch, found) -> None:
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv(found, "sk-ant-test-0000")
        provider = AnthropicProvider(timeout_s=1_800)
        assert provider.client.options == {"timeout": 1_800, "max_retries": 0}

    def test_a_login_profile_is_credentials_too(self, sdk, monkeypatch) -> None:
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(
            sdk.Anthropic,
            "__init__",
            lambda self, **kw: setattr(self, "credentials", object()),
        )
        assert AnthropicProvider().client.credentials is not None

    def test_the_sdk_does_not_retry_behind_the_books(self, sdk, monkeypatch) -> None:
        """`call_with_retry` is the policy, and `call_counted` books each
        attempt it makes; an SDK retry would be spend nobody saw."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000")
        assert AnthropicProvider().client.options["max_retries"] == 0

    def test_an_explicit_key_is_passed_through(self, sdk, monkeypatch) -> None:
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        assert (
            AnthropicProvider(api_key="sk-ant-test-1111").client.api_key == "sk-ant-test-1111"
        )

    def test_the_factory_builds_it(self, sdk) -> None:
        from mnp_story.providers.llm import base

        provider = base._REGISTRY["anthropic"](timeout_s=10.0, effort="low", client=Recorded())
        assert isinstance(provider, AnthropicProvider)
        assert (provider.timeout_s, provider.effort) == (10.0, "low")

    def test_no_backend_is_refused_now(self) -> None:
        from mnp_story.providers.llm.base import DISABLED_PROVIDERS, check_provider

        assert DISABLED_PROVIDERS == {}
        check_provider("anthropic")
        check_provider("claude_cli")


# -- through the CLI ----------------------------------------------------------

runner = CliRunner()
PREMISE = "a courier who trades memories for speed"


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


@pytest.fixture
def real_factory(monkeypatch):
    """The CLI builds the real provider. conftest's guard, which returns one
    that cannot be called, is put back to the registry's own factory."""
    from mnp_story.providers.llm import base

    def build(name, **kwargs):
        base.check_provider(name)
        return base._REGISTRY[name](**kwargs)

    monkeypatch.setattr("mnp_story.cli.get_provider", build)


def dry_run(tmp_path, names, *flags):
    return runner.invoke(
        app(),
        [
            "generate",
            "-p",
            PREMISE,
            "-o",
            str(tmp_path / "out"),
            "--protected-names",
            names,
            "--provider",
            "anthropic",
            "--dry-run",
            "--json",
            *flags,
        ],
    )


def app():
    from mnp_story.cli import app as story

    return story


class TestTheCLI:
    @pytest.fixture(autouse=True)
    def _elsewhere(self, tmp_path, monkeypatch):
        # No `.env` above the working directory can lend a key to a test
        # about having none.
        monkeypatch.chdir(tmp_path)

    def test_estimate_prices_it_as_derived(self) -> None:
        result = runner.invoke(app(), ["estimate", "--provider", "anthropic", "--json"])
        assert result.exit_code == 0, result.output
        quote = json.loads(result.stdout)["estimate"]
        assert quote["backend"] == "anthropic"
        assert quote["measured"] is False, "never measured on a live run"
        assert quote["effort"] == "high"
        cli = json.loads(runner.invoke(app(), ["estimate", "--json"]).stdout)["estimate"]
        assert quote["low"]["usd"] == pytest.approx(0.85 * cli["low"]["usd"], abs=0.02)
        assert quote["low"]["seconds"] == pytest.approx(0.95 * cli["low"]["seconds"], abs=2)

    def test_estimate_says_so_to_a_person(self) -> None:
        result = runner.invoke(app(), ["estimate", "--provider", "anthropic"])
        assert result.exit_code == 0, result.output
        text = " ".join(result.output.split())
        assert "derived from token arithmetic" in text and "rough guide" in text

    def test_it_takes_an_effort(self) -> None:
        result = runner.invoke(
            app(), ["estimate", "--provider", "anthropic", "--effort", "xhigh", "--json"]
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["estimate"]["effort"] == "xhigh"

    def test_the_dry_run_passes_the_provider_check(self, tmp_path, names) -> None:
        result = dry_run(tmp_path, names)
        assert result.exit_code == 0, result.output
        payload = json.loads(result.stdout)
        assert payload["estimate"]["backend"] == "anthropic"
        assert payload["estimate"]["measured"] is False

    def test_the_dry_run_builds_the_real_backend_and_calls_nothing(
        self, tmp_path, names, sdk, real_factory, monkeypatch
    ) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-0000")
        result = dry_run(tmp_path, names)
        assert result.exit_code == 0, result.output

    def test_the_dry_run_refuses_what_the_run_would_without_the_sdk(
        self, tmp_path, names, real_factory, monkeypatch
    ) -> None:
        monkeypatch.setitem(sys.modules, "anthropic", None)
        result = dry_run(tmp_path, names)
        assert result.exit_code == 2
        assert "mnp-story[anthropic]" in json.loads(result.stdout)["detail"]

    def test_the_dry_run_refuses_what_the_run_would_without_credentials(
        self, tmp_path, names, sdk, real_factory, monkeypatch
    ) -> None:
        for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
            monkeypatch.delenv(name, raising=False)
        result = dry_run(tmp_path, names)
        assert result.exit_code == 2
        assert "ANTHROPIC_API_KEY" in json.loads(result.stdout)["detail"]

    UNPRICED = ("--model", "claude-opus-5-5-20261001", "--allow-unknown-model")

    def test_a_ceiling_no_call_could_reach_is_refused_in_the_dry_run(
        self, tmp_path, names
    ) -> None:
        """This backend prices calls from its own table; an id with no row
        books $0 a call, so a --max-cost could never trip — the web's
        mandatory ceiling included. Refused before anything is spent."""
        result = dry_run(tmp_path, names, *self.UNPRICED, "--max-cost", "5")
        assert result.exit_code == 2, result.output
        detail = json.loads(result.stdout)["detail"]
        assert "claude-opus-5-5-20261001" in detail and "$0" in detail
        assert "claude-opus-5-5" in detail, "names the models it can price"

    def test_without_a_ceiling_it_may_run_and_counts_its_calls_unknown(
        self, tmp_path, names, sdk
    ) -> None:
        assert dry_run(tmp_path, names, *self.UNPRICED).exit_code == 0
        provider, _ = backend(sdk, Reply(message(model="claude-opus-5-5-20261001")))
        usage = call(provider, "claude-opus-5-5-20261001").usage
        costs = CostTracker()
        costs.add(usage, stage="chapter")
        assert usage.partial and costs.total_usd == 0
        assert costs.unknown_cost_calls == 1, "a total never reads as complete"

    def test_every_paid_command_refuses_it(self, tmp_path, names) -> None:
        outline = runner.invoke(
            app(),
            [
                "outline", "-p", PREMISE, "-o", str(tmp_path / "ol"),
                "--protected-names", names, "--provider", "anthropic",
                *self.UNPRICED, "--max-cost", "2", "--dry-run", "--json",
            ],
        )  # fmt: skip
        assert outline.exit_code == 2, outline.output
        assert "$0" in json.loads(outline.stdout)["detail"]
        from mnp_story.cli import _check_priced

        # `audit` and `regen-chapter` call the same check with their models.
        with pytest.raises(ConfigError, match=r"\$0"):
            _check_priced("anthropic", {"audit": "claude-opus-5-5-20261001"}, 1.0)
        _check_priced("claude_cli", {"audit": "claude-opus-5-5-20261001"}, 1.0)
        _check_priced("anthropic", {"audit": "claude-opus-5-5"}, 1.0)

    def test_schema_offers_it(self) -> None:
        result = runner.invoke(app(), ["schema", "--json"])
        doc = json.loads(result.stdout)
        generate = next(c for c in doc["commands"] if c["name"] == "generate")
        provider = next(p for p in generate["params"] if p["name"] == "provider")
        assert "anthropic" in provider["choices"]
        assert not provider.get("disabled_choices")
        listed = {p["name"]: p for p in doc["providers"]}
        assert listed["anthropic"] == {**listed["anthropic"], "enabled": True, "reason": None}


# -- the real SDK, when it is installed ---------------------------------------


class TestTheRealSDK:
    """Skipped without the SDK: nothing above needs it. With it, the recorded
    SDK is held to the real one, and the real client is driven over a mock
    transport — its request serialisation and stream parsing, offline."""

    @pytest.fixture(autouse=True)
    def real(self):
        self.sdk = pytest.importorskip("anthropic")
        self.httpx = pytest.importorskip("httpx2")

    def client(self, handler):
        return self.sdk.Anthropic(
            api_key="sk-ant-test-0000",
            max_retries=0,
            http_client=self.sdk.DefaultHttpxClient(
                transport=self.httpx.MockTransport(handler)
            ),
        )

    def test_the_recorded_exception_tree_is_the_real_one(self) -> None:
        recorded = fake_sdk()
        for name in dir(recorded):
            cls = getattr(recorded, name)
            if not isinstance(cls, type) or not issubclass(cls, Exception):
                continue
            real = getattr(self.sdk, name)
            parent = cls.__mro__[1].__name__
            assert issubclass(real, getattr(self.sdk, parent, Exception)), (name, parent)
            # The status classes carry their code; the real base and the
            # catch-all 5xx class carry none, only an annotation.
            if "status_code" in vars(cls) and name not in (
                "APIStatusError",
                "InternalServerError",
            ):
                assert real.status_code == cls.status_code, name

    def test_the_recorded_replies_are_real_messages(self) -> None:
        """Each wire reply validates as the SDK's `Message`, and the backend
        reads the real object exactly as it reads the recorded one."""
        details = {"type": "refusal", "category": "bio", "explanation": None}
        for wire in (message(), message(None, stop="refusal", details=details)):
            outcomes = []
            for reply in (self.sdk.types.Message.model_validate(wire), namespace(wire)):
                provider, _ = backend(self.sdk, Reply(reply))
                try:
                    outcomes.append(("ok", call(provider).data))
                except ProviderError as exc:
                    outcomes.append((type(exc).__name__, str(exc)))
            assert outcomes[0] == outcomes[1]

    def test_the_fitted_schemas_are_what_the_sdk_would_send(self) -> None:
        """The SDK's own `transform_schema` finds nothing left to change."""
        from tests.test_schemas import PROMPTED_MODELS

        from mnp_story.schemas import json_schema_for

        for model in PROMPTED_MODELS:
            fitted = structured_schema(json_schema_for(model))
            assert self.sdk.transform_schema(fitted) == fitted, model.__name__

    def test_a_whole_call_over_the_wire(self) -> None:
        sent = {}

        def handler(request):
            sent["body"] = json.loads(request.content)
            sent["path"] = request.url.path
            return self.httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=sse(REPLY)
            )

        provider = AnthropicProvider(client=self.client(handler))
        result = call(provider, cache_prefix=SYSTEM)
        assert result.data == REPLY
        assert result.usage.output_tokens == 2_406
        assert result.usage.cache_write_tokens == 1_530
        assert result.usage.cost_usd == pytest.approx(call_cost("claude-opus-5-5", USAGE))
        body_sent = sent["body"]
        assert sent["path"] == "/v1/messages"
        assert body_sent["stream"] is True
        assert body_sent["output_config"]["effort"] == "high"
        assert body_sent["output_config"]["format"]["type"] == "json_schema"
        assert body_sent["thinking"] == {"type": "adaptive"}
        assert body_sent["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert body_sent["max_tokens"] == MAX_TOKENS
        for refused in ("temperature", "top_p", "top_k", "tool_choice", "tools"):
            assert refused not in body_sent

    @pytest.mark.parametrize(
        ("status", "kind", "expected"),
        [
            (400, "invalid_request_error", ProviderError),
            (401, "authentication_error", ProviderAuthError),
            (404, "not_found_error", ConfigError),
            (429, "rate_limit_error", ProviderRateLimit),
            (529, "overloaded_error", ProviderServerError),
            (500, "api_error", ProviderServerError),
        ],
    )
    def test_real_http_errors_map_the_same(self, status, kind, expected) -> None:
        def handler(request):
            return self.httpx.Response(status, json=body(kind), headers={"retry-after": "3"})

        provider = AnthropicProvider(client=self.client(handler))
        with pytest.raises(expected) as caught:
            call(provider)
        assert type(caught.value) is expected
        if expected is ProviderRateLimit:
            assert caught.value.retry_after_s == 3.0

    def test_a_real_error_event_mid_stream(self) -> None:
        def handler(request):
            stream = sse(REPLY, cut=True) + event("error", body("overloaded_error"))
            return self.httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=stream
            )

        provider = AnthropicProvider(client=self.client(handler))
        with pytest.raises(ProviderServerError) as caught:
            call(provider)
        # The real stream's snapshot holds `message_start`'s usage: the
        # prompt, booked as a floor, and the call still of unknown cost.
        usage = caught.value.usage
        assert usage is not None and usage.partial
        prompt = {**USAGE, "output_tokens": 1}
        assert usage.cost_usd == pytest.approx(call_cost("claude-opus-5-5", prompt))
        assert usage.cache_write_tokens == USAGE["cache_creation_input_tokens"]

    @pytest.mark.parametrize(
        ("raised", "expected", "free"),
        [
            # No connection was made, so no request was sent: a known $0.
            ("ConnectError", ProviderServerError, True),
            ("ConnectTimeout", ProviderTimeout, True),
            # The request may have reached the API: of unknown cost.
            ("ReadTimeout", ProviderTimeout, False),
            ("RemoteProtocolError", ProviderServerError, False),
        ],
    )
    def test_real_transport_failures(self, raised, expected, free) -> None:
        def handler(request):
            raise getattr(self.httpx, raised)("recorded", request=request)

        provider = AnthropicProvider(client=self.client(handler))
        with pytest.raises(expected) as caught:
            call(provider)
        usage = caught.value.usage
        if free:
            assert usage is not None and usage.cost_usd == 0 and not usage.partial
        else:
            assert usage is None


def event(name: str, data: dict) -> bytes:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()


def sse(reply: dict, *, cut: bool = False) -> bytes:
    """A Messages API stream: thinking, then the JSON in two text deltas."""
    start = message()
    start.update(content=[], stop_reason=None, usage={**USAGE, "output_tokens": 1})
    text = json.dumps(reply)
    chunks = [
        event("message_start", {"type": "message_start", "message": start}),
        event(
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": "", "signature": ""},
            },
        ),
        event(
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "signature_delta", "signature": "EqQBCgIYAhIM"},
            },
        ),
        event("content_block_stop", {"type": "content_block_stop", "index": 0}),
        event(
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        event(
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": text[:9]},
            },
        ),
    ]
    if cut:
        return b"".join(chunks)
    chunks += [
        event(
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": text[9:]},
            },
        ),
        event("content_block_stop", {"type": "content_block_stop", "index": 1}),
        event(
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": USAGE["output_tokens"]},
            },
        ),
        event("message_stop", {"type": "message_stop"}),
    ]
    return b"".join(chunks)
