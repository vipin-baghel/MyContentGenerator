"""LLM backend on the Claude API, through the Anthropic SDK. PRD section 4.8.

Opt-in: `--provider anthropic` (or `llm.provider: anthropic`). It needs the SDK
(`pip install 'mnp-story[anthropic]'`) and credentials the SDK can find —
`ANTHROPIC_API_KEY` (or `ANTHROPIC_AUTH_TOKEN`) in the environment or `.env`,
or an `ant auth login` profile — and in exchange carries none of Claude Code's
own system prompt, which the default `claude_cli` backend pays on every call.

**Not measured.** It is built for the current request shape and tested against
recorded responses, but it has not made a live run: `estimate` prices it from
the `claude_cli` measurements by a derived factor and says `measured: false`.
`tests/test_llm_live.py` holds the one live smoke test (RUN_LIVE_TESTS=1).

What every call sends, and why:

* **Structured output through `output_config.format`**, a JSON schema; the
  reply's text block is the JSON. No tool and no forced `tool_choice` — a 400
  on Opus 5.5 — and no `temperature`, `top_p` or `top_k`, which the current
  models reject. The schema is the relaxed one `claude_cli` gets, fitted to
  the structured-outputs grammar on a copy (`structured_schema`).
* **`output_config.effort`, always, where the model takes it.** Opus 5.5
  defaults to `medium`, one below the `high` the estimates were measured at,
  so leaving it out would silently run another configuration. Haiku 4.5
  takes no effort and is sent none.
* **Adaptive thinking** where the model has it — never `disabled` or a
  `budget_tokens`, both 400s on Opus 5.5.
* **Streamed**, with room to finish: `max_tokens` is 64,000, 128,000 at
  `xhigh` and `max`. A chapter is under 10k tokens of JSON and the rest of a
  call's output is reasoning, which the old 8,000-token cap cut off. A
  non-streaming request that size risks an HTTP timeout; `--timeout` bounds
  the whole streamed call instead.
* **The system prompt as a cache breakpoint.** Every pass's system prompt is a
  packaged file, the same on every call of that pass; what changes per call
  is in the user message, after it.
* **`max_retries=0` on the client.** `call_with_retry` is the one retry
  policy, and `generate.call_counted` books every attempt it makes. The SDK's
  own retries would be attempts the cost tracker never saw.
* **No server-side refusal `fallbacks`.** A fallback changes which model wrote
  a chapter, and a checkpoint pins the model of every pass it holds. A
  refusal is a failed call, reported as one.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from mnp_core.infra.errors import (
    ConfigError,
    MnpError,
    ProviderAuthError,
    ProviderBadResponse,
    ProviderError,
    ProviderQuotaExceeded,
    ProviderRateLimit,
    ProviderServerError,
    ProviderTimeout,
)
from mnp_core.models.results import LLMResult, Usage

from mnp_story.providers.llm.base import PRICE_TABLES, register

log = logging.getLogger(__name__)

#: What `output_config.effort` accepts: the levels `claude --effort` takes,
#: so one `--effort` means the same on either backend (test_anthropic_sdk.py).
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

#: Effort when the caller names none. The runner's `DEFAULT_EFFORT`, which the
#: CLI always passes; kept here only for a provider built without the CLI,
#: which would otherwise get the API's own default — `medium` on Opus 5.5.
#: Pinned equal to the runner's by test_anthropic_sdk.py.
DEFAULT_EFFORT = "high"

#: Output ceiling per call. A chapter's JSON is under 10k tokens; the rest of
#: the reply is reasoning. The measured run averaged ~14k output tokens a call
#: across every pass, and a chapter call several times that.
MAX_TOKENS = 64_000
#: At `xhigh` and `max`, which reason far longer: `xhigh` took twice `high`'s
#: time on one measured chapter prompt, so twice its output.
MAX_TOKENS_DEEP = 128_000
DEEP_EFFORTS = frozenset({"xhigh", "max"})

#: Per-million-token list prices, USD: input, output, cache read.
#: Operator-maintained: unlike the CLI backend, the SDK does not report cost,
#: so it must be derived here. Cache writes (five-minute TTL) bill at 1.25x
#: input. Cache reads are per model, not a flat 0.1x — Opus 5.5 reads at
#: 0.05x and Fable 5.1 at $0.25 — and every `KNOWN_MODELS` id has a row
#: (test_llm_providers.py). The table used to price Opus 5 at three times its
#: list rate and omit the default model entirely, so the default run booked
#: $0 per call and a `--max-cost` ceiling could never trip.
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-fable-5-1": (10.0, 50.0, 0.25),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-opus-5": (5.0, 25.0, 0.50),
    "claude-sonnet-5": (2.0, 10.0, 0.20),
    "claude-haiku-4-5": (1.0, 5.0, 0.10),
    "claude-haiku-4-5-20251001": (1.0, 5.0, 0.10),
}
#: This backend derives its own cost, so a model with no row here is refused
#: under a ceiling by every paid command (`base.unpriced_models`): its calls
#: would book $0 and no `--max-cost` could ever trip.
PRICE_TABLES["anthropic"] = PRICES

#: Five-minute cache writes, as a multiple of the input rate.
CACHE_WRITE_FACTOR = 1.25

#: Seconds between two looks at the `--timeout` deadline while a stream is
#: read (`AnthropicProvider._stream`): how far past it a call can run.
WATCH_S = 0.5
#: Seconds a stream cut off at the deadline is given to close itself before
#: the timeout is raised regardless.
CUT_GRACE_S = 1.0


@dataclass(frozen=True)
class ModelTraits:
    """What a model's request may carry."""

    #: Takes `output_config.effort`. Haiku 4.5 answers it with an error.
    effort: bool
    #: Thinks adaptively (`thinking: {"type": "adaptive"}`). The only thinking
    #: Opus 5.5 accepts; Haiku 4.5 has only a fixed budget, so none is sent.
    adaptive: bool
    #: The most output tokens one reply may hold.
    max_output: int


CURRENT = ModelTraits(effort=True, adaptive=True, max_output=128_000)
HAIKU = ModelTraits(effort=False, adaptive=False, max_output=64_000)

MODEL_TRAITS: dict[str, ModelTraits] = {
    "claude-fable-5-1": CURRENT,
    "claude-opus-5-5": CURRENT,
    "claude-opus-5": CURRENT,
    "claude-sonnet-5": CURRENT,
    "claude-haiku-4-5": HAIKU,
    "claude-haiku-4-5-20251001": HAIKU,
}


def traits_for(model: str) -> ModelTraits:
    """A model's request traits; an id outside the table by its family.

    Only reachable with `--allow-unknown-model`. A Haiku id is sent what Haiku
    accepts; anything else is taken for the current generation, since a
    request shaped for an older model is the 400 this backend was rebuilt to
    stop sending.
    """
    known = MODEL_TRAITS.get(model)
    if known is not None:
        return known
    return HAIKU if "haiku" in model else CURRENT


def estimate_cost(model: str, usage: object) -> float:
    """Derive spend from token counts, or 0.0 for an unpriced model.

    Returning zero for an unknown model is deliberate: a wrong number is worse
    than an obviously missing one. Such a call's `Usage` is marked `partial`
    (`_usage`), so it is counted as a call of unknown cost and a total never
    reads as complete; and no paid command runs one under a ceiling, which it
    could never reach (`base.unpriced_models`).
    """
    price = PRICES.get(model)
    if price is None:
        log.warning("no price entry for model %r; cost will read as 0", model)
        return 0.0
    inp, out, cache_read = price
    get = lambda n: float(getattr(usage, n, 0) or 0)  # noqa: E731
    return (
        get("input_tokens") * inp
        + get("cache_creation_input_tokens") * inp * CACHE_WRITE_FACTOR
        + get("cache_read_input_tokens") * cache_read
        + get("output_tokens") * out
    ) / 1_000_000


# -- the schema the grammar accepts -------------------------------------------

#: Keywords the structured-outputs grammar takes. Everything else is dropped
#: from the copy sent: value bounds (`minLength`, `maximum`, a `minItems`
#: above 1), which it does not support and which Pydantic enforces anyway,
#: and `default`, which is for parsing hand-edited bundles, not for a model.
_GRAMMAR_KEYS = frozenset(
    {
        "type",
        "enum",
        "const",
        "description",
        "title",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "anyOf",
        "allOf",
        "oneOf",
        "format",
        "minItems",
        "$ref",
        "$defs",
    }
)
_STRING_FORMATS = frozenset(
    {
        "date-time",
        "time",
        "date",
        "duration",
        "email",
        "hostname",
        "uri",
        "ipv4",
        "ipv6",
        "uuid",
    }
)
#: Keys whose value maps field names to schemas.
_PROPERTY_MAPS = frozenset({"properties", "$defs"})


def structured_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """`schema` as `output_config.format` accepts it, on a copy.

    The relaxed schema (`json_schema_for`) is nearly there — types, enums,
    descriptions, `additionalProperties: false` on every object — and
    `claude_cli` keeps receiving exactly that. Here, for this backend only:
    unsupported keywords are dropped (`_GRAMMAR_KEYS`), `const` becomes a
    one-value `enum`, `oneOf` becomes `anyOf`, and every object is closed.

    Properties-aware, like `mnp_story.schemas`: inside a `properties` map the
    keys are field names, and a field called `default` or `pattern` is kept.
    """
    return _fit(schema, path="$")


def _fit(node: Any, *, path: str) -> Any:
    if isinstance(node, list):
        return [_fit(v, path=f"{path}[{i}]") for i, v in enumerate(node)]
    if not isinstance(node, dict):
        return node

    out: dict[str, Any] = {}
    for key, value in node.items():
        if key not in _GRAMMAR_KEYS:
            continue
        if key in _PROPERTY_MAPS and isinstance(value, dict):
            out[key] = {name: _fit(sub, path=f"{path}.{name}") for name, sub in value.items()}
        elif key == "const":
            out.setdefault("enum", [value])
        elif key == "oneOf":
            out["anyOf"] = _fit(value, path=f"{path}.anyOf")
        elif key == "format":
            if value in _STRING_FORMATS:
                out[key] = value
        elif key == "minItems":
            if value in (0, 1):
                out[key] = value
        elif key == "additionalProperties":
            continue  # decided below, for objects only
        else:
            out[key] = _fit(value, path=f"{path}.{key}")

    if out.get("type") == "object" or "properties" in node:
        extra = node.get("additionalProperties", False)
        if isinstance(extra, dict):
            # A map-valued field (`dict[str, X]`) has no closed form, and
            # closing it would ask for an object that is always empty.
            raise ConfigError(
                f"schema at {path} is a map (additionalProperties is a schema), "
                "which Claude API structured output cannot express; give the "
                "model a list of named objects instead"
            )
        out["additionalProperties"] = False
    return out


def system_blocks(system: str, cache_prefix: str | None) -> list[dict[str, Any]]:
    """The system prompt as text blocks, its stable part a cache breakpoint.

    The whole system prompt is stable by default: every pass loads it from a
    packaged file and puts the per-call material in the user message.
    `cache_prefix` names the stable part explicitly — the chapter pass passes
    its system prompt as both — and a system prompt that extends it is split
    there, one that does not sent after it. An empty block is a 400, so none
    is sent.
    """
    stable, rest = system, ""
    if cache_prefix:
        if system.startswith(cache_prefix):
            stable, rest = cache_prefix, system[len(cache_prefix) :]
        else:
            stable, rest = cache_prefix, system
    blocks: list[dict[str, Any]] = []
    if stable.strip():
        blocks.append({"type": "text", "text": stable, "cache_control": {"type": "ephemeral"}})
    if rest.strip():
        blocks.append({"type": "text", "text": rest})
    return blocks


# -- the SDK ------------------------------------------------------------------

_MISSING_SDK = (
    "the 'anthropic' backend needs the Anthropic SDK, which is not installed. "
    "Install it with: pip install 'mnp-story[anthropic]'. Or use the default "
    "'claude_cli' backend, which needs no SDK and no key."
)

_NO_CREDENTIALS = (
    "the 'anthropic' backend found no Claude API credentials. Set "
    "ANTHROPIC_API_KEY (in the environment or .env), or run `ant auth login`. "
    "Or use the default 'claude_cli' backend, which uses your Claude Code login."
)


def _load_sdk() -> Any:
    """The `anthropic` module, imported only when this backend is chosen."""
    try:
        import anthropic
    except ImportError as exc:
        raise ConfigError(_MISSING_SDK) from exc
    version = str(getattr(anthropic, "__version__", "0"))
    major = version.split(".", 1)[0]
    if not major.isdigit() or int(major) < 1:
        raise ConfigError(
            f"the 'anthropic' backend needs anthropic 1.0 or newer, and {version} "
            "is installed: pip install -U 'mnp-story[anthropic]'"
        )
    return anthropic


class _PastDeadline(Exception):
    """The reader saw the deadline pass between two events, or was cut off."""


class _Reader(threading.Thread):
    """One `messages.stream` call, read to its end on a thread of its own.

    So the caller can stop waiting at the deadline whatever the stream is
    doing (`AnthropicProvider._stream`). A daemon: a reader left blocked in a
    read the close did not interrupt never keeps the process alive, and its
    outcome, arriving after the caller gave up, is dropped.
    """

    def __init__(
        self,
        client: Any,
        request: dict[str, Any],
        *,
        deadline: float,
        clock: Callable[[], float],
    ) -> None:
        super().__init__(name="anthropic-stream", daemon=True)
        self.client = client
        self.request = request
        self.deadline = deadline
        self.clock = clock
        self.done = threading.Event()
        self._cut = threading.Event()
        #: The open stream, once the HTTP request was answered: what
        #: `_partial` reads the prompt's usage from, and what `cut` closes.
        self.stream: Any = None
        self.message: Any = None
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            with self.client.messages.stream(**self.request) as stream:
                self.stream = stream
                if self._cut.is_set():
                    raise _PastDeadline
                for _event in stream:
                    if self._cut.is_set() or self.clock() > self.deadline:
                        raise _PastDeadline
                self.message = stream.get_final_message()
        except BaseException as exc:  # handed to the caller, never printed here
            self.error = exc
        finally:
            self.done.set()

    def cut(self) -> None:
        """Stop the read: close the response under it, from this thread."""
        self._cut.set()
        stream = self.stream
        if stream is None:
            return  # still waiting for the answer; it stops once it has one
        try:
            stream.close()
        except Exception as exc:  # best effort: the caller is leaving anyway
            log.debug("closing a stream cut off at its deadline failed: %s", exc)


@dataclass
class AnthropicProvider:
    """Structured-output calls on the Messages API, streamed."""

    name: str = "anthropic"
    #: Passed to the SDK only when given; otherwise the SDK resolves
    #: `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or a login profile itself.
    api_key: str | None = None
    #: The whole call, streamed, in seconds (`--timeout`), and the SDK's
    #: timeout for any one read of the stream.
    timeout_s: float = 900.0
    #: `output_config.effort`, pinned per run like `claude_cli`'s `--effort`.
    effort: str | None = DEFAULT_EFFORT
    #: An SDK client, or anything shaped like one. Built from the SDK when not
    #: given; tests hand in a recorded one.
    client: Any = field(default=None, repr=False)
    #: Seconds, for the `--timeout` deadline. Replaceable so a test need not wait.
    clock: Callable[[], float] = field(default=time.monotonic, repr=False)

    def __post_init__(self) -> None:
        # Here rather than at the first call, as `claude_cli` resolves its
        # binary: the SDK, its version and the credentials are part of the
        # free pre-flight, so a dry run refuses what the run would.
        self.effort = self.effort or DEFAULT_EFFORT
        if self.effort not in EFFORT_LEVELS:
            raise ConfigError(
                f"effort must be one of {', '.join(EFFORT_LEVELS)}, not {self.effort!r}"
            )
        self._sdk = _load_sdk()
        if self.client is None:
            self.client = self._build_client()
        self._told_no_effort: set[str] = set()

    def _build_client(self) -> Any:
        kwargs: dict[str, Any] = {"timeout": self.timeout_s, "max_retries": 0}
        if self.api_key:
            kwargs["api_key"] = self.api_key
        try:
            client = self._sdk.Anthropic(**kwargs)
        except self._sdk.AnthropicError as exc:  # a profile that will not load
            raise ConfigError(f"could not load Claude API credentials: {exc}") from exc
        if not any(
            getattr(client, attr, None) for attr in ("api_key", "auth_token", "credentials")
        ):
            raise ConfigError(_NO_CREDENTIALS)
        return client

    # -- the request ------------------------------------------------------

    def request(
        self,
        *,
        system: str,
        user: str,
        schema: dict,
        model: str,
        max_output_tokens: int | None = None,
        cache_prefix: str | None = None,
    ) -> dict[str, Any]:
        """The keyword arguments of one `messages.stream` call."""
        traits = traits_for(model)
        output_config: dict[str, Any] = {
            "format": {"type": "json_schema", "schema": structured_schema(schema)}
        }
        if traits.effort:
            output_config["effort"] = self.effort
        elif model not in self._told_no_effort:
            self._told_no_effort.add(model)
            log.info("%s takes no effort; its calls are sent without one", model)

        request: dict[str, Any] = {
            "model": model,
            "max_tokens": self._max_tokens(traits, max_output_tokens),
            "messages": [{"role": "user", "content": user}],
            "output_config": output_config,
        }
        blocks = system_blocks(system, cache_prefix)
        if blocks:
            request["system"] = blocks
        if traits.adaptive:
            request["thinking"] = {"type": "adaptive"}
        return request

    def _max_tokens(self, traits: ModelTraits, asked: int | None) -> int:
        if asked:
            return min(asked, traits.max_output)
        deep = traits.effort and self.effort in DEEP_EFFORTS
        return min(MAX_TOKENS_DEEP if deep else MAX_TOKENS, traits.max_output)

    # -- the call ---------------------------------------------------------

    def complete_json(
        self,
        *,
        system: str,
        user: str,
        schema: dict,
        model: str,
        max_output_tokens: int | None = None,
        temperature: float | None = None,
        cache_prefix: str | None = None,
    ) -> LLMResult:
        # Accepted for the protocol and never sent: the current models answer
        # any sampling parameter with a 400.
        del temperature
        request = self.request(
            system=system,
            user=user,
            schema=schema,
            model=model,
            max_output_tokens=max_output_tokens,
            cache_prefix=cache_prefix,
        )
        started = self.clock()
        message = self._stream(request, started=started, model=model)
        latency_ms = int((self.clock() - started) * 1000)
        return self._parse(message, model=model, request=request, latency_ms=latency_ms)

    def _stream(self, request: dict[str, Any], *, started: float, model: str) -> Any:
        """The streamed call, read on a thread of its own and cut off at the
        deadline whatever the stream is doing.

        `--timeout` bounds the whole call. Checking the clock only when the
        SDK yields an event did not: the SDK swallows `ping` events, so a
        reply that only pings — a long thinking phase — yields nothing, and
        the HTTP client's timeout is per read, so a stream that pings or
        stalls ran far past `--timeout`. Here this thread waits on the reader
        in slices of `WATCH_S`, and at the deadline closes the stream and
        raises `ProviderTimeout`, with the prompt the stream had counted as a
        floor, without waiting for the next event.

        Time asleep counts. The deadline is read off `clock`, `time.monotonic`
        by default, which on Windows counts the time a machine spent asleep:
        a call the laptop slept through is cut off as soon as it wakes. That
        is right for one call — its connection rarely survives a sleep — and
        costs one attempt, which `call_with_retry` repeats by count, never by
        clock (CLAUDE.md, "Retry is a count, never a clock").
        """
        deadline = started + self.timeout_s
        reader = _Reader(self.client, request, deadline=deadline, clock=self.clock)
        reader.start()
        try:
            while not reader.done.wait(WATCH_S):
                if self.clock() > deadline:
                    reader.cut()
                    # A stream that honours the close finishes its own `with`
                    # first, so its connection is released before the retry.
                    reader.done.wait(CUT_GRACE_S)
                    raise self._past_deadline(reader.stream, model, started)
        finally:
            if not reader.done.is_set():
                reader.cut()  # Ctrl-C, or past the deadline: stop the reader
        if reader.error is None:
            return reader.message
        exc = reader.error
        if isinstance(exc, _PastDeadline):
            raise self._past_deadline(reader.stream, model, started)
        if isinstance(exc, MnpError):
            raise exc
        if isinstance(exc, self._sdk.AnthropicError):
            error = self._classify(exc, model=model)
        else:
            error = _transport_error(exc)
            if error is None:
                raise exc  # a bug, not a provider failure: left to surface
        if (
            reader.stream is not None
            and isinstance(error, ProviderError)
            and error.usage is None
        ):
            # Cut off mid-reply: dropped, timed out reading, or an error
            # event. The prompt it had counted was billed.
            error.usage = self._partial(reader.stream, model, started)
        raise error from exc

    def _past_deadline(self, stream: Any, model: str, started: float) -> ProviderTimeout:
        # Of unknown cost, like a timed-out `claude -p`: the reply had begun,
        # and nothing says how far it got. Only its prompt is known, and
        # booked as a floor; none if no event had arrived.
        usage = self._partial(stream, model, started) if stream is not None else None
        return ProviderTimeout(
            f"the Claude API call ran past {self.timeout_s:.0f}s (--timeout)", usage=usage
        )

    def _partial(self, stream: Any, model: str, started: float) -> Usage | None:
        """What a stream cut off mid-reply is known to have cost, as a floor.

        The stream's snapshot holds `message_start`'s usage — the prompt:
        input, cache writes, cache reads — from the first event on. The output
        it had generated is not in it: the API reports `output_tokens` in
        `message_delta`, which comes after the last content block. So the
        prompt is booked (`Usage.partial`) and the call still counts as one of
        unknown cost. None before `message_start` arrived.
        """
        try:
            snapshot = stream.current_message_snapshot
        except (AssertionError, AttributeError):  # no event yet
            return None
        raw = getattr(snapshot, "usage", None)
        if snapshot is None or raw is None:
            return None
        latency_ms = int((self.clock() - started) * 1000)
        return replace(self._usage(model, raw, latency_ms), partial=True)

    # -- the response -----------------------------------------------------

    def _parse(
        self, message: Any, *, model: str, request: dict[str, Any], latency_ms: int
    ) -> LLMResult:
        # Every rejection below is a whole paid reply, so each carries what
        # it cost.
        usage = self._usage(model, getattr(message, "usage", None), latency_ms)
        stop = getattr(message, "stop_reason", None)
        if stop == "refusal":
            details = getattr(message, "stop_details", None)
            category = getattr(details, "category", None)
            explanation = getattr(details, "explanation", None)
            raise ProviderError(
                f"{model} declined the request (stop_reason 'refusal', category "
                f"{category!r}){': ' + explanation if explanation else ''}. A refusal "
                "is not retried, and no other model is substituted: the checkpoint "
                "pins the model of every pass.",
                usage=usage,
            )
        if stop == "max_tokens":
            raise ProviderBadResponse(
                f"the reply stopped at max_tokens ({request['max_tokens']}), so its "
                "JSON is cut off; a lower --effort reasons for less",
                usage=usage,
            )
        if stop == "model_context_window_exceeded":
            raise ProviderError(
                f"the prompt and reply outgrew {model}'s context window", usage=usage
            )
        if stop != "end_turn":
            raise ProviderBadResponse(
                f"the reply ended with stop_reason {stop!r}, not 'end_turn'", usage=usage
            )

        text = next(
            (
                getattr(block, "text", "")
                for block in getattr(message, "content", None) or []
                if getattr(block, "type", None) == "text"
            ),
            None,
        )
        if text is None:
            raise ProviderBadResponse("the reply held no text block", usage=usage)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ProviderBadResponse(
                f"the reply was not JSON: {text[:400]}", usage=usage
            ) from exc
        if not isinstance(data, dict):
            raise ProviderBadResponse(
                f"expected a JSON object, got {type(data).__name__}", usage=usage
            )

        log.debug(
            "anthropic ok: model=%s in=%s out=%s cache_write=%s cache_read=%s cost=%.4f",
            model,
            usage.input_tokens,
            usage.output_tokens,
            usage.cache_write_tokens,
            usage.cached_input_tokens,
            usage.cost_usd,
        )
        return LLMResult(data=data, usage=usage, raw_text=text)

    @staticmethod
    def _usage(model: str, raw: object, latency_ms: int) -> Usage:
        """The reply's token counts, priced.

        `input_tokens` is the uncached remainder, as on `claude_cli`: the whole
        prompt is it plus the cache writes plus the cache reads. A model with
        no price is booked at $0 and marked `partial`: its cost is unknown.
        """
        return Usage(
            input_tokens=int(getattr(raw, "input_tokens", 0) or 0),
            output_tokens=int(getattr(raw, "output_tokens", 0) or 0),
            cached_input_tokens=int(getattr(raw, "cache_read_input_tokens", 0) or 0),
            cache_write_tokens=int(getattr(raw, "cache_creation_input_tokens", 0) or 0),
            cost_usd=estimate_cost(model, raw),
            latency_ms=latency_ms,
            model=model,
            partial=model not in PRICES,
        )

    # -- failures ---------------------------------------------------------

    def _classify(self, exc: Exception, *, model: str) -> MnpError:
        """Map the SDK's error chain onto the retry policy, most specific first.

        An HTTP error answer means nothing was generated, so it carries a
        known zero cost — a 402 too — and so does a connection that was never
        made (`_never_sent`: no DNS, refused, no network), since no request
        left the machine. An error after the request may have been sent — a
        dropped connection, an error event mid-stream — carries none here:
        its cost is unknown, and `_stream` attaches the prompt the stream had
        counted as a floor (`_partial`), which `CostTracker` books while still
        counting the call as one of unknown cost.
        """
        sdk = self._sdk
        detail = _detail(exc)
        free = Usage(model=model)
        unsent = free if _never_sent(exc) else None
        if isinstance(exc, sdk.APITimeoutError):
            return ProviderTimeout(f"the Claude API timed out: {detail}", usage=unsent)
        if isinstance(exc, sdk.APIConnectionError):
            return ProviderServerError(
                f"could not reach the Claude API: {detail}", usage=unsent
            )
        if isinstance(exc, (sdk.AuthenticationError, sdk.PermissionDeniedError)):
            return ProviderAuthError(
                f"the Claude API refused the credentials: {detail}", usage=free
            )
        if isinstance(exc, sdk.NotFoundError):
            return ConfigError(
                f"the Claude API does not know model {model!r}. Check the model id. {detail}"
            )
        if isinstance(exc, sdk.RateLimitError):
            return ProviderRateLimit(
                f"the Claude API rate-limited the call: {detail}",
                retry_after_s=_retry_after(exc),
                usage=free,
            )
        if isinstance(exc, sdk.BadRequestError):
            # Permanent: the request itself is wrong, and repeating it cannot
            # change the answer.
            return ProviderError(f"the Claude API rejected the request: {detail}", usage=free)
        if isinstance(exc, sdk.APIStatusError):
            return _by_status(exc, detail, free)
        if isinstance(exc, sdk.APIResponseValidationError):
            return ProviderBadResponse(f"the Claude API reply did not parse: {detail}")
        return ProviderError(f"the Claude API call failed: {detail}")


def _by_status(exc: Any, detail: str, free: Usage) -> MnpError:
    """The rest of the status chain, and an error event inside a stream.

    A mid-stream error arrives with the stream's own status, 200, and says
    what it is only in its body's `error.type`.
    """
    status = int(getattr(exc, "status_code", 0) or 0)
    kind = getattr(exc, "type", None)
    if status >= 400:
        if status == 408 or kind == "timeout_error":
            return ProviderTimeout(f"the Claude API timed out: {detail}", usage=free)
        if status == 402 or kind == "billing_error":
            return ProviderQuotaExceeded(
                f"the Claude API account cannot pay: {detail}", usage=free
            )
        if status == 409 or status >= 500:
            # 529 "overloaded" included: transient, and nothing was generated.
            return ProviderServerError(f"the Claude API failed: {detail}", usage=free)
        # 413, 422 and every other 4xx: permanent.
        return ProviderError(f"the Claude API rejected the request: {detail}", usage=free)
    if kind in ("overloaded_error", "api_error"):
        return ProviderServerError(f"the Claude API failed mid-reply: {detail}")
    if kind == "timeout_error":
        return ProviderTimeout(f"the Claude API timed out mid-reply: {detail}")
    if kind == "rate_limit_error":
        return ProviderRateLimit(f"the Claude API rate-limited the call: {detail}")
    return ProviderError(f"the Claude API failed mid-reply: {detail}")


#: The HTTP library's errors for a request that never left the machine: no
#: connection was made (DNS failure, refused, unreachable, the connect timed
#: out, a proxy refused to connect) or none came free from the pool. The SDK
#: wraps each as `APIConnectionError` / `APITimeoutError` (`raise ... from
#: err`), exactly as it wraps a connection dropped after the request was sent
#: — which may have been billed — so only the cause tells them apart.
_NEVER_SENT = frozenset({"ConnectError", "ConnectTimeout", "PoolTimeout", "ProxyError"})
_HTTP_LIBRARIES = frozenset({"httpx", "httpx2"})


def _never_sent(exc: BaseException) -> bool:
    """Whether `exc` was caused by a connection that was never made.

    Walks the `__cause__` chain the SDK builds and recognises the HTTP
    library's own classes by name and module — whichever of its libraries is
    loaded, never imported here. Anything it does not recognise is not
    known to be free.
    """
    seen: set[int] = set()
    current: BaseException | None = exc.__cause__
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        kind = type(current)
        if kind.__name__ in _NEVER_SENT and kind.__module__.split(".", 1)[0] in _HTTP_LIBRARIES:
            return True
        current = current.__cause__
    return False


def _transport_error(exc: BaseException) -> MnpError | None:
    """A transport failure while the stream was read, mapped like the others.

    The SDK turns a failure of the HTTP request itself into `APITimeoutError`
    or `APIConnectionError`, but lets its HTTP library's own errors through
    once the body is being read — anthropic 1.8.0's `httpx2.ReadTimeout`,
    `ReadError`, `RemoteProtocolError`. They used to escape unmapped: not
    retried, and booked without the prompt the stream had counted. Checked
    against whichever of the SDK's HTTP libraries is loaded, never imported
    here. None for anything else, which is left to surface as a bug.
    """
    for name in ("httpx2", "httpx"):
        module = sys.modules.get(name)
        if module is None:
            continue
        timeout = getattr(module, "TimeoutException", None)
        transport = getattr(module, "TransportError", None)
        if isinstance(timeout, type) and isinstance(exc, timeout):
            return ProviderTimeout(f"the Claude API stream timed out mid-reply: {exc}")
        if isinstance(transport, type) and isinstance(exc, transport):
            return ProviderServerError(
                f"the Claude API connection failed mid-reply: {type(exc).__name__}: {exc}"
            )
    return None


def _detail(exc: Exception) -> str:
    text = str(getattr(exc, "message", None) or exc)[:800]
    request_id = getattr(exc, "request_id", None)
    return f"{text} (request-id {request_id})" if request_id else text


def _retry_after(exc: Exception) -> float | None:
    headers = getattr(getattr(exc, "response", None), "headers", None)
    if not headers:
        return None
    try:
        return float(headers.get("retry-after"))
    except (TypeError, ValueError):
        return None


@register("anthropic")
def _factory(**kwargs: object) -> AnthropicProvider:
    return AnthropicProvider(**kwargs)  # type: ignore[arg-type]
