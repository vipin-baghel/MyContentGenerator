"""The `anthropic` backend's `--timeout` bounds the whole streamed call, and a
transport failure while the stream is read is a provider failure. PRD 4.8.

The deadline was checked only when the SDK yielded an event. The SDK swallows
`ping` events, so a reply that only pings — a long thinking phase — yielded
nothing, and the HTTP client's timeout is the whole `--timeout` per read, so a
stream that pinged or stalled ran far past `--timeout`. And the HTTP library's
own errors, which the SDK lets through once the body is being read
(`httpx2.ReadTimeout` with anthropic 1.8.0), escaped unmapped: not retried,
and booked without the prompt the stream had counted.

Offline: the recorded SDK of `tests/test_anthropic_sdk.py`, and the real SDK
over a mock transport where it is installed.
"""

from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

import pytest
from tests.test_anthropic_sdk import (
    REPLY,
    TOKENS,
    USAGE,
    call,
    call_cost,
    event,
    fake_sdk,
    message,
    namespace,
    sse,
)

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import (
    RETRYABLE,
    ProviderServerError,
    ProviderTimeout,
)
from mnp_core.infra.retry import RetryConfig
from mnp_story.providers.llm import anthropic_sdk
from mnp_story.providers.llm.anthropic_sdk import AnthropicProvider

#: How long a fake stream holds out before it gives up on its own, so a
#: backend that waits for the next event fails these tests instead of hanging.
HOLD_OUT_S = 10.0
PROMPT = {**TOKENS, "output_tokens": 1}


@pytest.fixture
def sdk(monkeypatch):
    module = fake_sdk()
    monkeypatch.setitem(sys.modules, "anthropic", module)
    return module


class Pinging:
    """A stream past `message_start` whose server now only pings.

    The SDK drops every ping, so iterating it yields nothing until the
    response is closed under it — which is how a closed socket ends a read —
    or until `HOLD_OUT_S`, when it ends as a whole reply would.
    """

    def __init__(self, *, started: dict | None = PROMPT) -> None:
        self.started = started
        self._snapshot = None
        self.closed = threading.Event()
        #: Set once `message_start` is in the snapshot.
        self.began = threading.Event()

    @property
    def current_message_snapshot(self):
        assert self._snapshot is not None  # as anthropic 1.x does
        return self._snapshot

    def __iter__(self):
        if self.started is not None:
            self._snapshot = SimpleNamespace(usage=namespace(self.started))
            self.began.set()
            yield SimpleNamespace(type="message_start")
        if self.closed.wait(HOLD_OUT_S):
            raise RuntimeError("Attempted to read or stream content, but the stream closed.")

    def close(self) -> None:
        self.closed.set()

    def get_final_message(self):
        return namespace(message())


class Breaking:
    """A stream past `message_start` that then raises `error` mid-read."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self._snapshot = None

    @property
    def current_message_snapshot(self):
        assert self._snapshot is not None
        return self._snapshot

    def __iter__(self):
        self._snapshot = SimpleNamespace(usage=namespace(PROMPT))
        yield SimpleNamespace(type="message_start")
        raise self.error

    def close(self) -> None:
        pass

    def get_final_message(self):  # pragma: no cover - never reached
        raise AssertionError


class Manager:
    """`messages.stream(...)`'s context manager, optionally slow to answer."""

    def __init__(self, stream, *, answer_after: threading.Event | None = None) -> None:
        self.stream = stream
        self.answer_after = answer_after
        self.exited = threading.Event()

    def __enter__(self):
        if self.answer_after is not None:
            self.answer_after.wait(HOLD_OUT_S)
        return self.stream

    def __exit__(self, *exc) -> bool:
        self.stream.close()  # as the SDK's manager closes its stream
        self.exited.set()
        return False


class Client:
    def __init__(self, *managers: Manager) -> None:
        self.managers = list(managers)
        self.messages = SimpleNamespace(stream=self.stream)

    def stream(self, **request):
        return self.managers.pop(0)


def provider(client, **options) -> AnthropicProvider:
    return AnthropicProvider(client=client, **options)


def past_deadline_once_begun(*streams: Pinging):
    """A clock at 0 until the stream in flight has its `message_start`, then
    past any deadline: the cut-off is decided by the clock, never by how
    fast a loaded machine schedules the reader."""
    pending = list(streams)

    def clock() -> float:
        while pending and pending[0].began.is_set() and pending[0].closed.is_set():
            pending.pop(0)  # that attempt is over; the next starts at 0
        return 10_000.0 if pending and pending[0].began.is_set() else 0.0

    return clock


class TestAStreamThatOnlyPings:
    def test_it_is_cut_off_at_the_deadline(self, sdk) -> None:
        stream = Pinging()
        manager = Manager(stream)
        started = time.monotonic()
        with pytest.raises(ProviderTimeout, match="--timeout"):
            call(provider(Client(manager), timeout_s=0.3))
        took = time.monotonic() - started
        assert took < 0.3 + anthropic_sdk.WATCH_S + anthropic_sdk.CUT_GRACE_S
        assert took < HOLD_OUT_S / 2, "it waited for the stream, not the deadline"
        assert stream.closed.is_set(), "the response is closed under the read"
        assert manager.exited.wait(5), "and the stream's own `with` finished"

    def test_it_books_the_prompt_it_counted_as_a_floor(self, sdk, monkeypatch) -> None:
        monkeypatch.setattr(anthropic_sdk, "WATCH_S", 0.01)
        stream = Pinging()
        clock = past_deadline_once_begun(stream)
        with pytest.raises(ProviderTimeout) as caught:
            call(provider(Client(Manager(stream)), timeout_s=900, clock=clock))
        usage = caught.value.usage
        assert usage is not None and usage.partial
        assert usage.cost_usd == pytest.approx(call_cost("claude-opus-5-5", PROMPT))

    def test_the_deadline_is_the_providers_clock(self, sdk, monkeypatch) -> None:
        """No event at all after the first, and the clock alone decides: a
        900 s call the clock says has run 901 s is over, now."""
        monkeypatch.setattr(anthropic_sdk, "WATCH_S", 0.01)
        ticks = iter([0.0, 0.0] + [901.0] * 1_000)
        started = time.monotonic()
        with pytest.raises(ProviderTimeout, match="900s"):
            call(provider(Client(Manager(Pinging())), timeout_s=900, clock=lambda: next(ticks)))
        assert time.monotonic() - started < HOLD_OUT_S / 2

    def test_a_stall_before_any_event_is_of_unknown_cost(self, sdk) -> None:
        with pytest.raises(ProviderTimeout) as caught:
            call(provider(Client(Manager(Pinging(started=None))), timeout_s=0.3))
        assert caught.value.usage is None

    def test_through_the_books(self, sdk, monkeypatch) -> None:
        """Each attempt is a failure of unknown cost with its prompt booked,
        and retried by count."""
        from mnp_story.generate import call_counted

        monkeypatch.setattr(anthropic_sdk, "WATCH_S", 0.01)
        streams = (Pinging(), Pinging())
        backend = provider(
            Client(*(Manager(s) for s in streams)),
            timeout_s=900,
            clock=past_deadline_once_begun(*streams),
        )
        costs = CostTracker()
        attempts = RetryConfig(max_attempts=2, initial_wait_s=0, max_wait_s=0, jitter_s=0)
        with pytest.raises(ProviderTimeout):
            call_counted(lambda: call(backend), costs=costs, stage="chapter", retry=attempts)
        floor = call_cost("claude-opus-5-5", PROMPT)
        assert (costs.failed_calls, costs.unknown_cost_calls) == (2, 2)
        assert costs.total_usd == pytest.approx(2 * floor)


class TestARequestNeverAnswered:
    def test_it_is_cut_off_and_the_late_answer_closed(self, sdk) -> None:
        """No response headers by the deadline: the call is over, and the
        stream that arrives afterwards is closed without being read."""
        answer = threading.Event()
        stream = Pinging()
        manager = Manager(stream, answer_after=answer)
        started = time.monotonic()
        with pytest.raises(ProviderTimeout) as caught:
            call(provider(Client(manager), timeout_s=0.3))
        assert time.monotonic() - started < HOLD_OUT_S / 2
        assert caught.value.usage is None
        answer.set()
        assert manager.exited.wait(5)
        assert stream._snapshot is None, "the late stream was never read"


class TestAWholeReplyIsUnaffected:
    def test_a_reply_well_within_the_deadline(self, sdk) -> None:
        from tests.test_anthropic_sdk import Recorded, Reply

        result = call(provider(Recorded(Reply(message())), timeout_s=5))
        assert result.data == REPLY


@pytest.fixture
def httpx2():
    """anthropic 1.8.0's HTTP library, whose errors the SDK lets through once
    the body is being read."""
    return pytest.importorskip("httpx2")


class TestTransportErrorsMidStream:
    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            ("ReadTimeout", ProviderTimeout),
            ("ReadError", ProviderServerError),
            ("RemoteProtocolError", ProviderServerError),
        ],
    )
    def test_they_are_retryable_and_book_the_prompt(self, sdk, httpx2, error, expected) -> None:
        raised = getattr(httpx2, error)("recorded")
        with pytest.raises(expected) as caught:
            call(provider(Client(Manager(Breaking(raised)))))
        assert type(caught.value) is expected and isinstance(caught.value, RETRYABLE)
        usage = caught.value.usage
        assert usage is not None and usage.partial
        assert usage.cost_usd == pytest.approx(call_cost("claude-opus-5-5", PROMPT))

    def test_a_bug_is_still_not_a_provider_failure(self, sdk) -> None:
        with pytest.raises(KeyError):
            call(provider(Client(Manager(Breaking(KeyError("a bug"))))))


class TestTheRealSDK:
    """The installed SDK and its HTTP library, over a mock transport."""

    @pytest.fixture(autouse=True)
    def real(self, httpx2):
        self.sdk = pytest.importorskip("anthropic")
        self.httpx = httpx2

    def client(self, handler):
        return self.sdk.Anthropic(
            api_key="sk-ant-test-0000",
            max_retries=0,
            http_client=self.sdk.DefaultHttpxClient(
                transport=self.httpx.MockTransport(handler)
            ),
        )

    @staticmethod
    def started() -> bytes:
        """`sse`'s opening event: `message_start`, the prompt's usage."""
        return sse(REPLY, cut=True).split(b"\n\n", 1)[0] + b"\n\n"

    def test_a_reply_that_only_pings_is_cut_off(self) -> None:
        stop = threading.Event()

        def body():
            # Pings until the test is over, or `HOLD_OUT_S`, then breaks off:
            # a backend that waits for the next event fails, never hangs.
            yield self.started()
            give_up = time.monotonic() + HOLD_OUT_S
            while not stop.wait(0.05) and time.monotonic() < give_up:
                yield event("ping", {"type": "ping"})

        served: list[int] = []

        def handler(request):
            # A whole reply first, so the SDK's first-request set-up is not
            # what the deadline catches; then the reply that only pings.
            served.append(1)
            content = sse(REPLY) if len(served) == 1 else body()
            return self.httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=content
            )

        client = self.client(handler)
        assert call(AnthropicProvider(client=client, timeout_s=60)).data == REPLY
        backend = AnthropicProvider(client=client, timeout_s=2.0)
        try:
            started = time.monotonic()
            with pytest.raises(ProviderTimeout) as caught:
                call(backend)
            took = time.monotonic() - started
        finally:
            stop.set()
        assert took < 2.0 + anthropic_sdk.WATCH_S + anthropic_sdk.CUT_GRACE_S + 1
        usage = caught.value.usage
        assert usage is not None and usage.partial
        prompt = {**USAGE, "output_tokens": 1}
        assert usage.cost_usd == pytest.approx(call_cost("claude-opus-5-5", prompt))

    def test_a_read_timeout_mid_stream_is_a_timeout_with_its_prompt(self) -> None:
        def body():
            yield self.started()
            raise self.httpx.ReadTimeout("recorded")

        def handler(request):
            return self.httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=body()
            )

        with pytest.raises(ProviderTimeout) as caught:
            call(AnthropicProvider(client=self.client(handler)))
        usage = caught.value.usage
        assert usage is not None and usage.partial
        assert usage.cache_write_tokens == USAGE["cache_creation_input_tokens"]
