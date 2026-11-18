"""Secret redaction. PRD 3.1, 10.6, 12.6, NFR4.

"A redaction filter strips any resolved secret value from every log record
before emission." Resolved means the value, not the name: a key reaches a log
line by being interpolated into an error message or echoed back by a provider,
and neither mentions the variable it came from. So the filter learns every
secret's value from the environment once, and replaces each occurrence with a
fixed marker wherever it turns up.

Values are collected by name — the PRD 3.1 secrets, the credentials `claude`
reads under names no suffix catches, plus anything whose name says it is one
(`*_API_KEY`, `*_TOKEN`, `*_SECRET`, `*_PASSWORD`, `*_PASSPHRASE`, which covers
`MCG_WEB_AUTH_PASSWORD`). A key that never went through the environment is
caught by shape instead: an Anthropic- or OpenAI-style `sk-...` token, and the
password in a `scheme://user:password@host` URL.

Deliberately not collected: the non-secret PRD 3.1 settings (`LOG_LEVEL`,
`FFMPEG_BINARY`, `COMFYUI_BASE_URL`), and any value shorter than
`MIN_SECRET_LENGTH`. Redacting `INFO` or a four-letter word everywhere it
appears would destroy the log to protect nothing.

Used on both sides of the subprocess boundary: installed on the CLI's log
handlers, so a child never writes a known secret, and applied by mcg-web to
everything it streams or renders from a child, so one it did write anyway
never reaches a browser.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Iterable, Mapping

#: What a secret becomes. Fixed and plain ASCII, so it is safe inside a JSON
#: string and recognisable in a log a person is reading.
MARKER = "[REDACTED]"

#: PRD 3.1's secrets, and the credentials `claude` reads that no suffix
#: catches. The `*_API_KEY` names are also caught by suffix; the voice id is
#: listed because it names an account. Bedrock's key does not end in
#: `_TOKEN`, fal.ai's (`FAL_KEY`) in no suffix at all, and custom headers can
#: carry an `Authorization: Bearer` line.
SECRET_NAMES = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "ELEVENLABS_API_KEY",
        "ELEVENLABS_VOICE_ID",
        "IMAGE_API_KEY",
        "FAL_KEY",
        "MCG_WEB_AUTH_PASSWORD",
        "AWS_BEARER_TOKEN_BEDROCK",
        "ANTHROPIC_CUSTOM_HEADERS",
    }
)

#: A variable whose name ends in one of these holds a secret.
SECRET_SUFFIXES = (
    "_API_KEY",
    "_TOKEN",
    "_SECRET",
    "_PASSWORD",
    "_PASSPHRASE",
    "_SECRET_KEY",
    "_ACCESS_KEY",
    "_PRIVATE_KEY",
)

#: Shorter values are not redacted. Six keeps an ordinary operator password in
#: scope while leaving short words, levels and flags alone.
MIN_SECRET_LENGTH = 6

#: Secrets recognisable by shape, whether or not the environment holds them.
_SHAPES = (
    # Anthropic (`sk-ant-...`) and OpenAI (`sk-...`, `sk-proj-...`) keys.
    re.compile(r"\bsk-[A-Za-z0-9][A-Za-z0-9_\-]{19,}"),
)

#: The password in `scheme://user:password@host`. The user name is kept; it
#: is what tells a reader which credential leaked.
#:
#: Linear, and it has to be: every value a page prints goes through this, and
#: the first version — an unanchored, unbounded `[A-Za-z][A-Za-z0-9+.\-]*://`
#: — ran the star to the end of a run of letters from every position in it,
#: so one unbroken token cost the square of its length: 1 MB of typed text
#: echoed back by a refused save held a worker for about fourteen minutes. A
#: scheme now starts only where a run of scheme characters starts (the
#: lookbehind), and each part is bounded, so no position is tried twice over
#: a long run.
_URL_PASSWORD = re.compile(
    r"(?P<head>(?<![A-Za-z0-9+.\-])[A-Za-z][A-Za-z0-9+.\-]{0,63}://[^\s:/@]{1,1024}:)"
    r"[^\s@/]{1,1024}(?=@)"
)

#: What cmd.exe reads as syntax, and escapes with `^` in a pasteable line.
_CMD_SPECIAL = re.compile(r'([()%!^"<>&|])')


def escaped_forms(value: str) -> set[str]:
    """`value` as it reads once something has escaped it for somewhere else.

    A secret with a quote, a backslash or a shell character in it — a
    password a person chose, rarely a generated key — is no longer a
    substring of the text it was put into once that text is quoted, and it
    leaves in full, recoverable by anyone who reverses the escaping. Each of
    these is where text shown by this project is escaped:

    * inside a JSON string, as `ensure_ascii=False` writes it (the CLI's
      `--log-json`) and as the default does;
    * inside a Python `repr()` (an error that echoes a value it refused),
      in each quoting `repr` can choose for the text around it;
    * in a cmd.exe line (a command line offered for pasting on Windows):
      the C runtime's `\\"`, doubled backslashes before a quote (and at the
      end of a quoted argument), then `^` before every cmd.exe special;
    * in a POSIX shell line: `shlex.quote` closes, escapes and reopens the
      quotes around a `'`;
    * in HTML, as markupsafe and `html.escape` write it.

    Every form is derived from the secret and is at least as long as it, so
    none can match ordinary text that does not hold the secret.
    """
    forms = {value}
    forms.add(json.dumps(value, ensure_ascii=False)[1:-1])
    forms.add(json.dumps(value)[1:-1])
    # `repr` quotes with ' unless the text holds ' and no ", and escapes the
    # quote it chose: all three are possible for a value inside longer text.
    forms.add(repr(value)[1:-1])
    forms.add(repr("\"'" + value)[4:-1])
    if '"' not in value:
        forms.add(repr("'" + value)[2:-1])
    runtime = re.sub(r'(\\*)"', lambda m: m.group(1) * 2 + '\\"', value)
    for line in (runtime, re.sub(r"(\\+)$", lambda m: m.group(1) * 2, runtime)):
        forms.add(_CMD_SPECIAL.sub(r"^\1", line))
    forms.add(value.replace("'", "'\"'\"'"))
    html = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    forms.add(html.replace('"', "&#34;").replace("'", "&#39;"))
    forms.add(html.replace('"', "&quot;").replace("'", "&#x27;"))
    return forms


def is_secret_name(name: str) -> bool:
    """True for a variable that holds a secret, by name."""
    upper = name.upper()
    return upper in SECRET_NAMES or upper.endswith(SECRET_SUFFIXES)


def secret_values(environ: Mapping[str, str] | None = None) -> list[str]:
    """Every secret value in `environ`, longest first.

    Each line of a value is collected too, and a `Name: value` line by its
    value: custom headers are a block of `Authorization: Bearer ...` lines,
    and an error that echoes one header echoes neither the whole block nor
    the header's name.
    """
    env = os.environ if environ is None else environ
    found: set[str] = set()
    for name, value in env.items():
        if not is_secret_name(name):
            continue
        parts = [value]
        for line in value.splitlines():
            parts += [line, line.partition(":")[2]]
        found.update(p.strip() for p in parts if len(p.strip()) >= MIN_SECRET_LENGTH)
    return sorted(found, key=len, reverse=True)


class Redactor:
    """Replaces known secret values, and secret-shaped text, with `MARKER`."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        variants: set[str] = set()
        for value in secrets:
            if len(value) < MIN_SECRET_LENGTH:
                continue
            # The value, and the value as every escaping this project applies
            # writes it: a secret holding a quote, a backslash or a shell
            # character would otherwise survive every JSON line, error
            # message and pasteable command line it appears in.
            variants |= escaped_forms(value)
        ordered = sorted(variants, key=len, reverse=True)
        self._known = re.compile("|".join(map(re.escape, ordered))) if ordered else None

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Redactor:
        """A redactor for every secret the environment holds right now."""
        return cls(secret_values(environ))

    def redact(self, text: str) -> str:
        if not text:
            return text
        if self._known is not None:
            text = self._known.sub(MARKER, text)
        for shape in _SHAPES:
            text = shape.sub(MARKER, text)
        return _URL_PASSWORD.sub(lambda m: m.group("head") + MARKER, text)

    def redact_obj(self, value: object) -> object:
        """Every string inside a JSON-like value. Keys are names, not secrets."""
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, dict):
            return {k: self.redact_obj(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_obj(v) for v in value]
        if isinstance(value, tuple):
            return tuple(self.redact_obj(v) for v in value)
        return value


#: Attributes `logging` puts on every record. Everything else was attached by
#: a caller through `extra=` and is redacted like the message.
_RECORD_ATTRS = frozenset(logging.LogRecord("", logging.INFO, "", 0, "", (), None).__dict__) | {
    "message",
    "asctime",
}


class RedactingFilter(logging.Filter):
    """PRD 10.6: a secret redaction filter on every record.

    Install it on a *handler*, not a logger: a logger's filters see only what
    is logged to that logger by name, while a handler's see everything that
    propagates to it. The record is rewritten in place — message, `extra`
    fields and traceback — so every handler after this one gets the clean
    copy too.
    """

    def __init__(self, redactor: Redactor | None = None) -> None:
        super().__init__()
        self.redactor = redactor or Redactor.from_env()

    def filter(self, record: logging.LogRecord) -> bool:
        redact = self.redactor.redact
        message = record.getMessage()
        record.msg, record.args = redact(message), None

        for key, value in list(record.__dict__.items()):
            if key not in _RECORD_ATTRS and not key.startswith("_"):
                record.__dict__[key] = self.redactor.redact_obj(value)

        if record.exc_info:
            # Rendered here, while it can still be cleaned, and handed on as
            # text: every Formatter prints `exc_text` when `exc_info` is gone.
            text = logging.Formatter().formatException(record.exc_info)
            record.exc_info, record.exc_text = None, redact(text)
        elif record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True


__all__ = [
    "MARKER",
    "MIN_SECRET_LENGTH",
    "SECRET_NAMES",
    "SECRET_SUFFIXES",
    "RedactingFilter",
    "Redactor",
    "escaped_forms",
    "is_secret_name",
    "secret_values",
]
