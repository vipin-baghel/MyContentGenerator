"""A run's event file, read back. PRD 5.5, 12.4, 12.7 item 1.

The child's stderr goes straight to `events.jsonl`, and under `--log-json`
that is one JSON object per line: the `run.*` and `progress` events plus every
warning and error as a log record. It is written by the child, not by this
server, so it keeps filling while the server is down — which is what lets a
restarted server re-attach to a run it did not start.

"One object per line" is the CLI's promise, not the file's guarantee. A
Python crash prints a traceback, a grandchild may print anything, and a run
killed mid-write leaves half a line. None of that is dropped: a line that is
not a JSON object is wrapped as an `output` record when it is read, so what
the child said is always shown and the stream still parses.

Line numbers are the SSE event ids. The file is append-only, so line N is the
same line on every read, and a reconnect that says "I have seen N" resumes at
N+1 with nothing repeated.
"""

from __future__ import annotations

import functools
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path

import anyio
from mnp_core.infra.redaction import Redactor
from sse_starlette import ServerSentEvent

#: The events that end a run. Both carry `exit_code`; `run.finish` carries the
#: verdict for commands that have one.
TERMINAL_EVENTS = ("run.finish", "run.error")

#: How much of an unstructured tail is kept as a failure's explanation.
_TAIL_LINES = 20
_ERROR_CHARS = 4000


class EventTail:
    """Reads complete lines from an event file, remembering where it stopped.

    Only newline-terminated lines are returned until `final=True`: the child
    may be halfway through writing the next one. After the run has ended a
    trailing fragment is the last thing it wrote, and is returned too.
    """

    def __init__(self, path: Path, *, after: int = 0) -> None:
        self.path = path
        self.after = after
        self.number = 0
        self._offset = 0
        self._partial = b""

    def poll(self, *, final: bool = False) -> list[tuple[int, str]]:
        """New `(line number, text)` pairs past `after`. Blank lines are counted, not sent."""
        try:
            with self.path.open("rb") as fh:
                fh.seek(self._offset)
                chunk = fh.read()
        except FileNotFoundError:
            chunk = b""
        self._offset += len(chunk)
        data = self._partial + chunk
        *complete, self._partial = data.split(b"\n")
        if final and self._partial:
            complete.append(self._partial)
            self._partial = b""

        out = []
        for raw in complete:
            self.number += 1
            text = raw.decode("utf-8", errors="replace").rstrip("\r")
            if self.number > self.after and text.strip():
                out.append((self.number, text))
        return out


def parse_line(text: str) -> dict | None:
    """The JSON object on a line, or None if it is not one."""
    try:
        obj = json.loads(text)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def to_record(text: str, redactor: Redactor) -> dict:
    """One line as a record, redacted. Never raises, never drops the line."""
    clean = redactor.redact(text)
    record = parse_line(clean)
    if record is None:
        return {"event": "output", "message": clean}
    return record


def event_name(record: dict) -> str:
    """The SSE event name: the run event, `log` for a log record, else `output`."""
    name = record.get("event")
    if isinstance(name, str) and name:
        return name
    return "log"


@dataclass
class StreamSummary:
    """What a finished run's event file says about how it ended."""

    finish: dict | None = None
    error: dict | None = None
    #: The last ERROR-level log record — e.g. the exit-11 explanation, which
    #: is a log record rather than a `run.error` because the run did finish.
    last_error_log: str | None = None
    #: Lines after the last JSON record that are not JSON: a traceback, or
    #: whatever a crashing process managed to print. Empty when the stream
    #: ended on a record, which is how a process that was killed looks.
    unstructured_tail: list[str] = field(default_factory=list)

    @property
    def terminal(self) -> dict | None:
        return self.finish or self.error


def summarize(path: Path, redactor: Redactor) -> StreamSummary:
    """Read the whole file once and say how it ended."""
    summary = StreamSummary()
    tail: list[str] = []
    for _, text in EventTail(path).poll(final=True):
        record = parse_line(text)
        if record is None:
            # Half a JSON object is a write the kill interrupted, not a
            # message; everything else is the child speaking.
            if not text.lstrip().startswith("{"):
                tail.append(text)
            continue
        tail = []
        record = redactor.redact_obj(record)
        name = record.get("event")
        if name == "run.finish":
            summary.finish = record
        elif name == "run.error":
            summary.error = record
        elif record.get("level") in ("ERROR", "CRITICAL"):
            summary.last_error_log = str(record.get("message") or "")
    summary.unstructured_tail = [redactor.redact(t) for t in tail[-_TAIL_LINES:]]
    return summary


def error_text(summary: StreamSummary) -> str | None:
    """Why a run failed, in the child's own words."""
    if summary.error:
        kind = summary.error.get("error") or "error"
        detail = summary.error.get("detail") or summary.error.get("message") or ""
        text = f"{kind}: {detail}"
    elif summary.finish and summary.last_error_log:
        text = summary.last_error_log
    elif summary.unstructured_tail:
        text = "\n".join(summary.unstructured_tail)
    elif summary.last_error_log:
        text = summary.last_error_log
    else:
        return None
    return text[-_ERROR_CHARS:]


async def stream_events(
    path: Path,
    *,
    after: int,
    job_state: Callable[[], tuple[bool, dict]],
    redactor: Redactor,
    poll_s: float = 0.5,
) -> AsyncIterator[ServerSentEvent]:
    """Replay the file past line `after`, tail it while the job runs, then `end`.

    `job_state` returns `(finished, job)`. The file is drained once more after
    the job is seen to be finished — the monitor records the outcome only
    after the process has exited, so by then every line it wrote is on disk —
    and `end` carries the job as it ended. `end` has no id, so a client that
    reconnects anyway resumes after the last real line and is told `end`
    again rather than shown anything twice.
    """
    tail = EventTail(path, after=after)

    def send(number: int, text: str) -> ServerSentEvent:
        record = to_record(text, redactor)
        return ServerSentEvent(
            data=json.dumps(record, ensure_ascii=False),
            event=event_name(record),
            id=str(number),
        )

    while True:
        for number, text in await anyio.to_thread.run_sync(tail.poll):
            yield send(number, text)
        finished, job = await anyio.to_thread.run_sync(job_state)
        if finished:
            last = await anyio.to_thread.run_sync(functools.partial(tail.poll, final=True))
            for number, text in last:
                yield send(number, text)
            yield ServerSentEvent(
                data=json.dumps(redactor.redact_obj(job), ensure_ascii=False), event="end"
            )
            return
        await anyio.sleep(poll_s)


__all__ = [
    "TERMINAL_EVENTS",
    "EventTail",
    "StreamSummary",
    "error_text",
    "event_name",
    "parse_line",
    "stream_events",
    "summarize",
    "to_record",
]
