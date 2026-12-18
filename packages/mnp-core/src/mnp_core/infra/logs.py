"""Structured logging. PRD section 11.2, `--log-json`.

A seven-hour unattended run produces a lot of lines, and the ones that matter
— a contradiction, a refused tier, a regeneration — are scattered among them.
Rich formatting is right for a terminal somebody is watching and wrong for a
file something else has to read afterwards.

One line of JSON per record, no nesting, no multi-line messages. That is the
shape `jq` and every log shipper expect, and it is the shape that survives
being concatenated from a resumed run.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

#: Logger for machine-readable run events. Separate from the module loggers
#: so it can be turned on by `--log-json` alone: a supervising process wants
#: the progress stream without also being handed every DEBUG line the story
#: passes emit, and `--log-level INFO` is too blunt an instrument for that.
EVENT_LOGGER = "mnp.events"


def emit(event: str, message: str = "", **fields: object) -> None:
    """Record one run event for whatever is supervising this process.

    A no-op unless `enable_events` has raised the event logger's level, which
    `--log-json` does. Progress printed for a human goes to the console
    instead; this is the same information in the shape a parser wants, and
    the two deliberately do not share a formatting path — the last thing a
    supervisor should depend on is Rich markup.
    """
    logging.getLogger(EVENT_LOGGER).info(message or event, extra={"event": event, **fields})


def enable_events(on: bool = True) -> None:
    """Turn the event stream on or off.

    The level belongs to the event logger, not to the handler, so ordinary
    module logging keeps whatever verbosity the operator asked for.

    Takes a flag rather than only enabling, because the level outlives the
    call: one process that configures JSON logging and later reconfigures
    for a terminal would otherwise keep emitting events into the Rich
    handler, printing every progress line twice. One command per process
    never hits that; a test session running both does.
    """
    logging.getLogger(EVENT_LOGGER).setLevel(logging.INFO if on else logging.WARNING)


#: Attributes `logging` puts on every record. Anything else a caller attached
#: via `extra=` is ours and worth emitting.
_BUILTIN = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "thread",
        "threadName",
        "taskName",
    }
)


class JsonFormatter(logging.Formatter):
    """One JSON object per record, newline-delimited."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        # Kept on one line: a traceback spread over forty lines stops the file
        # being newline-delimited JSON, which is the whole point. `exc_text`
        # is what is left when the redaction filter has already rendered and
        # cleaned the traceback (mnp_core.infra.redaction).
        if record.exc_info:
            payload["error"] = self.formatException(record.exc_info).replace("\n", " | ")
        elif record.exc_text:
            payload["error"] = record.exc_text.replace("\n", " | ")

        for key, value in record.__dict__.items():
            if key not in _BUILTIN and not key.startswith("_"):
                payload[key] = _safe(value)

        return json.dumps(payload, ensure_ascii=False, default=str)


def _safe(value: object) -> object:
    """Anything JSON cannot hold becomes its repr rather than an exception.

    A logging call must never be the thing that fails a run.
    """
    if isinstance(value, (str, int, float, bool, type(None))):
        return value
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    return repr(value)


__all__ = ["EVENT_LOGGER", "JsonFormatter", "emit", "enable_events"]
